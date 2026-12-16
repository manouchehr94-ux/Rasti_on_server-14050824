#!/usr/bin/env python3
"""Root-only SSH CLI for independent RastiSi Operations Center release approval.

Usage:
    sudo rastisi-ops approve <REQUEST_ID>
    sudo rastisi-ops reject  <REQUEST_ID> [--reason "..."]
    sudo rastisi-ops list
    sudo rastisi-ops status

Security model:
- Connects exclusively to the root-only Owner Signer admin Unix socket
  (/run/rastisi-owner-signer-admin/admin.sock).
- Fails closed if invoked by any non-root user (kernel SO_PEERCRED on the signer
  independently enforces uid == 0).
- Retrieves the exact immutable server-derived intent from the signer, displays all
  security-critical fields, and requires explicit interactive confirmation ('APPROVE')
  before instructing the signer to mint the cryptographically signed single-use grant.
- Never accepts unsigned bypass flags, never handles private signing keys, and never
  prints or logs secrets.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import stat
import sys
import time
from pathlib import Path
from typing import Any


DEFAULT_ADMIN_SOCKET = "/run/rastisi-owner-signer-admin/admin.sock"
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
MAX_MESSAGE_BYTES = 131072
DEFAULT_TIMEOUT_SECONDS = 10.0


class CliRefused(RuntimeError):
    """Raised when an approval CLI operation is refused or fails closed."""


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise CliRefused("signer response contained duplicate JSON keys")
        out[k] = v
    return out


def _get_admin_socket(override: str | None = None) -> Path:
    raw = override or os.environ.get("RASTISI_OWNER_SIGNER_ADMIN_SOCKET") or DEFAULT_ADMIN_SOCKET
    return Path(str(raw).strip() or DEFAULT_ADMIN_SOCKET)


def _send_admin_request(payload: dict[str, Any], *, socket_path: Path, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    try:
        st = socket_path.lstat()
    except OSError as exc:
        raise CliRefused(f"owner signer admin socket not available at {socket_path}: {exc.strerror or exc}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode):
        raise CliRefused(f"refusing unsafe non-socket path: {socket_path}")

    raw_req = (json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
    if len(raw_req) > MAX_MESSAGE_BYTES:
        raise CliRefused("request exceeds maximum size")

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect(str(socket_path))
        except OSError as exc:
            raise CliRefused(f"cannot connect to owner signer admin socket: {exc.strerror or exc}") from exc
        sock.sendall(raw_req)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_MESSAGE_BYTES:
                raise CliRefused("signer response exceeds maximum size")
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    except socket.timeout as exc:
        raise CliRefused("timed out waiting for owner signer admin response") from exc
    finally:
        sock.close()

    raw_resp = b"".join(chunks)
    if not raw_resp or not raw_resp.endswith(b"\n"):
        raise CliRefused("incomplete response from owner signer")
    parsed = json.loads(raw_resp.split(b"\n", 1)[0].decode("utf-8"), object_pairs_hook=_unique_json)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("ok"), bool):
        raise CliRefused("malformed response from owner signer")
    if not parsed["ok"]:
        raise CliRefused(str(parsed.get("error") or "request refused by owner signer"))
    data = parsed.get("data")
    if not isinstance(data, dict):
        raise CliRefused("malformed response payload from owner signer")
    return data


def _approver_identity() -> str:
    sudo_user = (os.environ.get("SUDO_USER") or "").strip()
    ssh_conn = (os.environ.get("SSH_CONNECTION") or "").strip().split()
    remote_ip = ssh_conn[0] if ssh_conn else ""
    parts = [f"root(uid={os.geteuid()})"]
    if sudo_user and sudo_user != "root":
        parts.append(f"sudo_user={sudo_user}")
    if remote_ip:
        parts.append(f"ssh_from={remote_ip}")
    return " ".join(parts)[:120]


def _format_intent(inspected: dict[str, Any]) -> str:
    intent = inspected["intent"]
    op = intent["operation"]
    remaining = max(0, int(inspected.get("remaining_seconds", 0)))
    lines = [
        "========================================================================",
        "  RASTISI OPERATIONS CENTER — INDEPENDENT SSH SERVER-ADMIN APPROVAL",
        "========================================================================",
        "  Trust model : Authenticated platform-owner web session + root SSH",
        "                server-administrator confirmation (independent signer).",
        "------------------------------------------------------------------------",
        f"  Request ID       : {inspected['request_id']}",
        f"  Status           : {inspected['status']}",
        f"  Expires In       : {remaining}s",
        f"  Requested By     : {inspected.get('actor') or '(unspecified)'}",
        f"  Note / Reason    : {inspected.get('note') or '(none)'}",
        "------------------------------------------------------------------------",
        f"  Operation        : {op.upper()}",
        f"  Repository       : {intent['repository']}",
        f"  Host ID          : {intent['host_id']}",
        f"  Run ID           : {intent['run_id']}",
        f"  Release ID       : {intent['release_id']}",
        f"  Current SHA      : {intent['source_sha']}",
        f"  Target SHA       : {intent['target_sha']}",
        f"  Artifact SHA-256 : {intent['artifact_sha256'] or '(none)'}",
    ]
    if op == "activate":
        lines.extend([
            f"  CI Run ID        : {intent['ci_run_id']}",
            f"  Migration Level  : {intent['migration_level']}",
            f"  Backup Set ID    : {intent['backup_set_id']}",
            f"  Backup Manifest  : {intent['manifest_sha256']}",
            f"  Backup Evidence  : {intent['evidence_sha256']}",
        ])
    lines.extend([
        f"  Intent Digest    : {inspected['payload_sha256']}",
        "========================================================================",
    ])
    return "\n".join(lines)


def _require_root(allow_non_root_for_tests: bool = False) -> None:
    if not allow_non_root_for_tests and os.geteuid() != 0:
        raise CliRefused("rastisi-ops must be executed as root (use: sudo rastisi-ops ...)")


def cmd_status(sock: Path, *, out=sys.stdout) -> int:
    data = _send_admin_request({"action": "admin_status"}, socket_path=sock)
    print(f"Owner Signer Ready : {data.get('ready')}", file=out)
    print(f"Enabled Methods    : {', '.join(data.get('enabled_methods') or [])}", file=out)
    print(f"Default Method     : {data.get('default_method')}", file=out)
    print(f"SSH Approval Ready : {data.get('ssh_ready')}", file=out)
    print(f"WebAuthn Ready     : {data.get('webauthn_ready')} (credentials={data.get('credential_count', 0)})", file=out)
    print(f"Pending SSH Reqs   : {data.get('pending_ssh_count', 0)}", file=out)
    return 0


def cmd_list(sock: Path, *, out=sys.stdout) -> int:
    data = _send_admin_request({"action": "ssh_list"}, socket_path=sock)
    pending = data.get("pending") or []
    if not pending:
        print("No pending SSH approval requests.", file=out)
        return 0
    for item in pending:
        print(
            f"{item['request_id']}  op={item['operation']}  release={item['release_id']}  "
            f"target={item['target_sha'][:12]}  actor={item.get('actor') or '-'}  "
            f"expires_in={item.get('remaining_seconds', 0)}s",
            file=out,
        )
    return 0


def cmd_issue_code(sock: Path, request_id: str, *, inp=sys.stdin, out=sys.stdout, allow_non_tty_for_tests: bool = False) -> int:
    if not REQUEST_ID_RE.fullmatch(request_id or ""):
        raise CliRefused("invalid request ID format")
    if not allow_non_tty_for_tests:
        in_tty_fn = getattr(inp, "isatty", None)
        if not callable(in_tty_fn) or not in_tty_fn():
            raise CliRefused("interactive TTY stdin required for 'issue-code'; piped or non-interactive input is refused")
        out_tty_fn = getattr(out, "isatty", None)
        if not callable(out_tty_fn) or not out_tty_fn():
            raise CliRefused("interactive TTY stdout required for 'issue-code'; redirected or non-interactive output is refused")
    inspected = _send_admin_request({"action": "ssh_inspect", "request_id": request_id}, socket_path=sock)
    print(_format_intent(inspected), file=out)
    if inspected.get("status") != "pending":
        raise CliRefused(f"request is not pending (status={inspected.get('status')})")

    print("Type 'ISSUE CODE' to issue a one-time 8-digit approval code (anything else cancels): ", end="", flush=True, file=out)
    answer = inp.readline()
    if answer is None or answer.strip() != "ISSUE CODE":
        print("Cancelled. No approval code or authorization grant was issued.", file=out)
        return 1

    issued = _send_admin_request(
        {
            "action": "ssh_issue_code",
            "request_id": request_id,
            "expected_digest": inspected["payload_sha256"],
            "issuer": _approver_identity(),
        },
        socket_path=sock,
    )
    expires_in = max(0, int(issued.get("ttl_seconds", 0)))
    print("", file=out)
    print(f"ONE-TIME APPROVAL CODE : {issued['code']}", file=out)
    print(f"Valid For              : {expires_in}s (single-use, max 5 attempts)", file=out)
    print("Return to Operations Center and enter this 8-digit code to authorize and continue execution.", file=out)
    return 0


def cmd_approve(sock: Path, request_id: str, *, inp=sys.stdin, out=sys.stdout, allow_non_tty_for_tests: bool = False) -> int:
    if not REQUEST_ID_RE.fullmatch(request_id or ""):
        raise CliRefused("invalid request ID format")
    if not allow_non_tty_for_tests:
        isatty_fn = getattr(inp, "isatty", None)
        if not callable(isatty_fn) or not isatty_fn():
            raise CliRefused("interactive TTY required for 'approve'; piped or non-interactive input is refused")
    inspected = _send_admin_request({"action": "ssh_inspect", "request_id": request_id}, socket_path=sock)
    print(_format_intent(inspected), file=out)
    if inspected.get("status") != "pending":
        raise CliRefused(f"request is not pending (status={inspected.get('status')})")

    print("Type 'APPROVE' to issue the single-use signed grant (anything else cancels): ", end="", flush=True, file=out)
    answer = inp.readline()
    if answer is None or answer.strip() != "APPROVE":
        print("Cancelled. No authorization grant was issued.", file=out)
        return 1

    approved = _send_admin_request(
        {
            "action": "ssh_approve",
            "request_id": request_id,
            "expected_digest": inspected["payload_sha256"],
            "approver": _approver_identity(),
        },
        socket_path=sock,
    )
    expires_in = max(0, int(approved.get("expires_at", 0)) - int(time.time()))
    print(
        f"APPROVED: signed single-use grant issued for {approved['operation']} "
        f"(release={approved['release_id']}, run_id={approved['run_id']}, valid_for={expires_in}s).",
        file=out,
    )
    print("Return to Operations Center; the panel will detect approval and queue execution automatically.", file=out)
    return 0


def cmd_reject(sock: Path, request_id: str, reason: str, *, out=sys.stdout) -> int:
    if not REQUEST_ID_RE.fullmatch(request_id or ""):
        raise CliRefused("invalid request ID format")
    _send_admin_request(
        {
            "action": "ssh_reject",
            "request_id": request_id,
            "reason": reason,
            "approver": _approver_identity(),
        },
        socket_path=sock,
    )
    print(f"REJECTED: request {request_id} has been rejected. No grant was issued.", file=out)
    return 0


def main(argv: list[str] | None = None, *, inp=None, out=None, err=None) -> int:
    inp_injected = inp is not None
    inp = sys.stdin if inp is None else inp
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    parser = argparse.ArgumentParser(prog="rastisi-ops", description="Root-only SSH owner approval CLI for RastiSi Operations Center")
    parser.add_argument("--socket", help="Override admin Unix socket path (testing only)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show independent owner signer status and policy")
    sub.add_parser("list", help="List pending SSH approval requests")
    p_issue = sub.add_parser("issue-code", help="Inspect a pending SSH request and issue a one-time 8-digit code")
    p_issue.add_argument("request_id", help="Exact request ID shown in Operations Center")
    p_app = sub.add_parser("approve", help="Inspect and interactively approve a pending SSH request")
    p_app.add_argument("request_id", help="Exact request ID shown in Operations Center")
    p_rej = sub.add_parser("reject", help="Reject a pending SSH request")
    p_rej.add_argument("request_id", help="Exact request ID shown in Operations Center")
    p_rej.add_argument("--reason", default="", help="Optional rejection reason")

    args = parser.parse_args(argv)
    test_non_root = os.environ.get("RASTISI_OWNER_GRANT_TEST") == "1" and os.environ.get("RASTISI_ALLOW_ROOT_FOR_TESTS") == "1"
    try:
        _require_root(allow_non_root_for_tests=test_non_root)
        sock = _get_admin_socket(args.socket if test_non_root else None)
        if args.command == "status":
            return cmd_status(sock, out=out)
        if args.command == "list":
            return cmd_list(sock, out=out)
        if args.command == "issue-code":
            return cmd_issue_code(
                sock,
                args.request_id,
                inp=inp,
                out=out,
                allow_non_tty_for_tests=(test_non_root and inp_injected),
            )
        if args.command == "approve":
            return cmd_approve(
                sock,
                args.request_id,
                inp=inp,
                out=out,
                allow_non_tty_for_tests=(test_non_root and inp_injected),
            )
        if args.command == "reject":
            return cmd_reject(sock, args.request_id, args.reason, out=out)
        raise CliRefused("unknown command")
    except (CliRefused, OSError, ValueError) as exc:
        print(f"REFUSED: {exc}", file=err)
        return 2


if __name__ == "__main__":
    sys.exit(main())
