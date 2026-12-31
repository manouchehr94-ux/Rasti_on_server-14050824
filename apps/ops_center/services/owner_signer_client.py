"""Strict Unix-domain socket client for the independent RastiSi owner signer.

Security boundaries:
- Connects ONLY to the configured Unix-domain socket (default ``/run/rastisi-owner-signer/control.sock``).
- Never runs shell commands, never reads private signing keys or credential stores, and never logs
  WebAuthn assertions or one-time enrollment codes.
- Enforces strict request/response schemas, duplicate-key rejection, short socket timeouts, and
  bounded message sizes.
- Fails closed whenever the signer is unavailable, unreachable, or returns a malformed response.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import stat
from datetime import timezone as dt_timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils import timezone

DEFAULT_SIGNER_SOCKET = "/run/rastisi-owner-signer/control.sock"
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_MESSAGE_BYTES = 131072

RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})$")
RELEASE_ID_RE = re.compile(r"^(?:\d{8}T\d{6}Z-[0-9a-f]{12}|legacy-[0-9a-f]{12})$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ENROLL_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
CHALLENGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
SSH_CODE_RE = re.compile(r"^[0-9]{8}$")

INTENT_KEYS = frozenset({
    "operation",
    "run_id",
    "release_id",
    "source_sha",
    "target_sha",
    "artifact_sha256",
    "ci_run_id",
    "migration_level",
    "backup_set_id",
    "manifest_sha256",
    "evidence_sha256",
})
INTENT_KEYS_V2 = INTENT_KEYS | frozenset({
    "repository_id",
    "ci_run_attempt",
    "receipt_sha256",
    "policy_epoch",
    "release_source",
})


class OwnerSignerError(RuntimeError):
    """Base error raised when the independent owner signer refuses or cannot be reached."""


class OwnerSignerUnavailable(OwnerSignerError):
    """Raised when the independent owner signer socket is missing, unreachable, or timed out."""


class OwnerSignerRefused(OwnerSignerError):
    """Raised when the independent owner signer explicitly refuses a request."""


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise OwnerSignerRefused("پاسخ سرویس امضای مالک شامل کلید تکراری است.")
        result[key] = value
    return result


def get_signer_socket_path() -> Path:
    raw = (
        getattr(settings, "RASTISI_OWNER_SIGNER_SOCKET", None)
        or os.environ.get("RASTISI_OWNER_SIGNER_SOCKET")
        or DEFAULT_SIGNER_SOCKET
    )
    return Path(str(raw).strip() or DEFAULT_SIGNER_SOCKET)


def get_signer_timeout_seconds() -> float:
    raw = getattr(settings, "RASTISI_OWNER_SIGNER_TIMEOUT", None) or os.environ.get("RASTISI_OWNER_SIGNER_TIMEOUT")
    try:
        val = float(raw) if raw is not None else DEFAULT_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        val = DEFAULT_TIMEOUT_SECONDS
    return max(1.0, min(15.0, val))


def generate_owner_run_id() -> str:
    """Generate a fresh, cryptographically random, gate-compatible run ID server-side."""
    stamp = timezone.now().astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(16)}"


def validate_intent(intent: dict[str, Any]) -> dict[str, str]:
    """Validate an exact 11-field (v1) or 16-field (v2) owner authorization intent."""
    if not isinstance(intent, dict) or set(intent) not in (INTENT_KEYS, INTENT_KEYS_V2):
        raise OwnerSignerRefused("ساختار درخواست مجوز مالک معتبر نیست.")
    is_v2 = set(intent) == INTENT_KEYS_V2
    allowed_keys = INTENT_KEYS_V2 if is_v2 else INTENT_KEYS
    clean: dict[str, str] = {}
    for key in allowed_keys:
        val = intent.get(key)
        if not isinstance(val, str):
            raise OwnerSignerRefused(f"مقدار فیلد {key} در درخواست مجوز نامعتبر است.")
        clean[key] = val

    op = clean["operation"]
    if op not in ("activate", "rollback"):
        raise OwnerSignerRefused("نوع عملیات مجوز مالک باید activate یا rollback باشد.")
    if not RUN_ID_RE.fullmatch(clean["run_id"]):
        raise OwnerSignerRefused("شناسه اجرای مجوز (run_id) معتبر نیست.")
    if not RELEASE_ID_RE.fullmatch(clean["release_id"]):
        raise OwnerSignerRefused("شناسه بسته انتشار (release_id) معتبر نیست.")
    if not SHA40_RE.fullmatch(clean["source_sha"]) or not SHA40_RE.fullmatch(clean["target_sha"]):
        raise OwnerSignerRefused("شناسه‌های SHA مبدأ یا مقصد معتبر نیستند.")
    if clean["source_sha"] == clean["target_sha"]:
        raise OwnerSignerRefused("نسخه مبدأ و مقصد نمی‌توانند یکسان باشند.")

    if op == "activate":
        if not SHA256_RE.fullmatch(clean["artifact_sha256"]):
            raise OwnerSignerRefused("اثرانگشت SHA-256 بسته برای فعال‌سازی الزامی و باید معتبر باشد.")
        if not re.fullmatch(r"[1-9][0-9]{0,19}", clean["ci_run_id"]):
            raise OwnerSignerRefused("شناسه اجرای معتبر CI برای فعال‌سازی الزامی است.")
        if clean["migration_level"] not in ("NONE", "ADDITIVE"):
            raise OwnerSignerRefused("سطح مهاجرت پایگاه‌داده برای فعال‌سازی خودکار مجاز نیست.")
        if not (1 <= len(clean["backup_set_id"]) <= 48):
            raise OwnerSignerRefused("شناسه بسته پشتیبان تأییدشده الزامی است.")
        if not SHA256_RE.fullmatch(clean["manifest_sha256"]) or not SHA256_RE.fullmatch(clean["evidence_sha256"]):
            raise OwnerSignerRefused("اثرانگشت‌های مانیفست و شواهد پشتیبان معتبر نیستند.")
    else:
        if clean["artifact_sha256"] and not SHA256_RE.fullmatch(clean["artifact_sha256"]):
            raise OwnerSignerRefused("اثرانگشت بسته بازگشت معتبر نیست.")
        for act_key in ("ci_run_id", "migration_level", "backup_set_id", "manifest_sha256", "evidence_sha256"):
            if clean[act_key] != "":
                raise OwnerSignerRefused("فیلدهای اختصاصی فعال‌سازی در مجوز بازگشت مجاز نیستند.")

    if is_v2:
        if not re.fullmatch(r"[1-9][0-9]{0,19}", clean["repository_id"]):
            raise OwnerSignerRefused("شناسه عددی مخزن (repository_id) در مجوز v2 معتبر نیست.")
        if clean["release_source"] not in ("portable_bundle", "github_live"):
            raise OwnerSignerRefused("منبع انتشار (release_source) در مجوز v2 معتبر نیست.")
        if op == "activate":
            if not re.fullmatch(r"[1-9][0-9]{0,9}", clean["ci_run_attempt"]):
                raise OwnerSignerRefused("شماره تلاش CI (ci_run_attempt) در مجوز v2 معتبر نیست.")
            if clean["release_source"] == "portable_bundle":
                if not SHA256_RE.fullmatch(clean["receipt_sha256"]):
                    raise OwnerSignerRefused("اثرانگشت رسید امضاشده (receipt_sha256) معتبر نیست.")
                if not re.fullmatch(r"[1-9][0-9]{0,9}", clean["policy_epoch"]):
                    raise OwnerSignerRefused("شماره دوره سیاست اعتماد (policy_epoch) معتبر نیست.")
            else:
                if clean["receipt_sha256"] != "" or not re.fullmatch(r"[0-9]{1,9}", clean["policy_epoch"]):
                    raise OwnerSignerRefused("فیلدهای رسید یا policy_epoch در حالت github_live معتبر نیستند.")
        else:
            if clean["ci_run_attempt"] != "0" or clean["receipt_sha256"] != "" or clean["policy_epoch"] != "0":
                raise OwnerSignerRefused("فیلدهای اختصاصی فعال‌سازی v2 در مجوز بازگشت باید خالی/صفر باشند.")

    return clean


def _wire_intent(clean_intent: dict[str, str]) -> dict[str, Any]:
    """Convert validated intent into exact JSON wire types expected by owner_signer_service."""
    wire: dict[str, Any] = dict(clean_intent)
    if set(clean_intent) == INTENT_KEYS_V2:
        wire["repository_id"] = int(clean_intent["repository_id"])
        wire["ci_run_attempt"] = int(clean_intent["ci_run_attempt"])
        wire["policy_epoch"] = int(clean_intent["policy_epoch"])
    return wire


def _send_request(payload: dict[str, Any], *, socket_path: Path | None = None, timeout: float | None = None) -> dict[str, Any]:
    """Send one bounded JSON line over the Unix socket and parse one bounded JSON line response."""
    sock_path = Path(socket_path) if socket_path is not None else get_signer_socket_path()
    eff_timeout = get_signer_timeout_seconds() if timeout is None else max(1.0, min(15.0, float(timeout)))

    try:
        raw_req = (json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OwnerSignerRefused("درخواست مجوز قابل سریال‌سازی نیست.") from exc

    if len(raw_req) > MAX_MESSAGE_BYTES:
        raise OwnerSignerRefused("اندازه درخواست ارسالی به سرویس امضای مالک بیش از حد مجاز است.")

    try:
        st = sock_path.lstat()
    except OSError as exc:
        raise OwnerSignerUnavailable("سرویس مستقل امضای مالک در دسترس نیست (سوکت یافت نشد).") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode):
        raise OwnerSignerUnavailable("مسیر سوکت سرویس امضای مالک معتبر یا امن نیست.")

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(eff_timeout)
    try:
        try:
            sock.connect(str(sock_path))
        except (OSError, socket.timeout) as exc:
            raise OwnerSignerUnavailable("اتصال به سرویس مستقل امضای مالک برقرار نشد.") from exc

        try:
            sock.sendall(raw_req)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_MESSAGE_BYTES:
                    raise OwnerSignerRefused("پاسخ سرویس امضای مالک بیش از حد مجاز است.")
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        except socket.timeout as exc:
            raise OwnerSignerUnavailable("پاسخ سرویس مستقل امضای مالک با وقفه زمانی (timeout) مواجه شد.") from exc
        except OSError as exc:
            raise OwnerSignerUnavailable("خطای ارتباطی با سرویس مستقل امضای مالک رخ داد.") from exc
    finally:
        try:
            sock.close()
        except OSError:
            pass

    raw_resp = b"".join(chunks)
    if not raw_resp or not raw_resp.endswith(b"\n"):
        raise OwnerSignerUnavailable("پاسخ سرویس مستقل امضای مالک ناقص است.")
    line = raw_resp.split(b"\n", 1)[0]
    try:
        parsed = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_json)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OwnerSignerRefused("پاسخ سرویس امضای مالک قالب JSON معتبر ندارد.") from exc

    if not isinstance(parsed, dict) or not isinstance(parsed.get("ok"), bool):
        raise OwnerSignerRefused("ساختار پاسخ سرویس امضای مالک نامعتبر است.")

    if not parsed["ok"]:
        err_msg = str(parsed.get("error") or "سرویس امضای مالک درخواست را رد کرد.")[:240]
        raise OwnerSignerRefused(err_msg)

    data = parsed.get("data")
    if not isinstance(data, dict):
        raise OwnerSignerRefused("بدنه داده پاسخ سرویس امضای مالک نامعتبر است.")
    return data


def get_signer_status(*, socket_path: Path | None = None) -> dict[str, Any]:
    """Query signer readiness without exposing any private key or credential material."""
    data = _send_request({"action": "status"}, socket_path=socket_path)
    required = {"ready", "credential_count", "rp_id", "origin", "signer_principal"}
    if not required.issubset(set(data)):
        raise OwnerSignerRefused("پاسخ وضعیت سرویس امضای مالک ناقص است.")
    if not isinstance(data["ready"], bool) or type(data["credential_count"]) is not int:
        raise OwnerSignerRefused("فیلدهای وضعیت سرویس امضای مالک نامعتبر است.")
    enabled_methods = data.get("enabled_methods")
    if not isinstance(enabled_methods, list) or not enabled_methods:
        enabled_methods = ["webauthn"]
    enabled_clean = [str(m) for m in enabled_methods if str(m) in ("ssh", "webauthn")] or ["webauthn"]
    ssh_enabled = bool(data.get("ssh_enabled", "ssh" in enabled_clean))
    ssh_ready = bool(data.get("ssh_ready", False))
    webauthn_enabled = bool(data.get("webauthn_enabled", "webauthn" in enabled_clean))
    webauthn_ready = bool(data.get("webauthn_ready", data["credential_count"] > 0 and webauthn_enabled))
    default_method = str(data.get("default_method") or ("ssh" if ssh_enabled else "webauthn"))
    if default_method not in enabled_clean:
        default_method = enabled_clean[0]
    return {
        "available": True,
        "ready": bool(data["ready"]),
        "any_method_ready": bool(data["ready"] or ssh_ready or webauthn_ready),
        "enrolled": webauthn_ready,
        "credential_count": data["credential_count"],
        "rp_id": str(data["rp_id"]),
        "origin": str(data["origin"]),
        "signer_principal": str(data["signer_principal"]),
        "enabled_methods": enabled_clean,
        "default_method": default_method,
        "ssh_enabled": ssh_enabled,
        "ssh_ready": ssh_ready,
        "webauthn_enabled": webauthn_enabled,
        "webauthn_ready": webauthn_ready,
    }


def get_signer_status_safe(*, socket_path: Path | None = None) -> dict[str, Any]:
    """Non-raising status helper for UI rendering (fails closed with available=False, ready=False)."""
    try:
        return get_signer_status(socket_path=socket_path)
    except OwnerSignerError as exc:
        return {
            "available": False,
            "ready": False,
            "any_method_ready": False,
            "enrolled": False,
            "credential_count": 0,
            "rp_id": "",
            "origin": "",
            "signer_principal": "",
            "enabled_methods": [],
            "default_method": "",
            "ssh_enabled": False,
            "ssh_ready": False,
            "webauthn_enabled": False,
            "webauthn_ready": False,
            "error": str(exc),
        }


def enroll_begin(code: str, *, socket_path: Path | None = None) -> dict[str, Any]:
    """Start one-time owner WebAuthn enrollment using a root-provisioned enrollment code."""
    if not isinstance(code, str) or not ENROLL_CODE_RE.fullmatch(code.strip()):
        raise OwnerSignerRefused("کد یک‌بارمصرف ثبت احراز هویت مالک معتبر نیست.")
    data = _send_request({"action": "enroll_begin", "code": code.strip()}, socket_path=socket_path)
    required = {"challenge_id", "challenge", "rp_id", "timeout_ms", "user", "pubKeyCredParams", "authenticatorSelection", "attestation"}
    if not required.issubset(set(data)) or not isinstance(data.get("challenge_id"), str):
        raise OwnerSignerRefused("پاسخ شروع ثبت احراز هویت مالک نامعتبر است.")
    return data


def enroll_complete(challenge_id: str, credential: dict[str, Any], *, socket_path: Path | None = None) -> dict[str, Any]:
    """Complete owner WebAuthn enrollment; credential public key is stored only by the signer."""
    if not isinstance(challenge_id, str) or not CHALLENGE_ID_RE.fullmatch(challenge_id):
        raise OwnerSignerRefused("شناسه چالش ثبت احراز هویت نامعتبر است.")
    if not isinstance(credential, dict) or credential.get("type") != "public-key":
        raise OwnerSignerRefused("پاسخ کلید احراز هویت مرورگر معتبر نیست.")
    data = _send_request(
        {"action": "enroll_complete", "challenge_id": challenge_id, "credential": credential},
        socket_path=socket_path,
    )
    if data.get("enrolled") is not True or type(data.get("credential_count")) is not int:
        raise OwnerSignerRefused("پاسخ تکمیل ثبت احراز هویت مالک نامعتبر است.")
    return data


def authorize_begin(intent: dict[str, Any], *, socket_path: Path | None = None) -> dict[str, Any]:
    """Request a WebAuthn challenge bound to an exact server-derived release or rollback intent."""
    clean_intent = validate_intent(intent)
    data = _send_request({"action": "begin", "intent": _wire_intent(clean_intent)}, socket_path=socket_path)
    required = {"challenge_id", "challenge", "rp_id", "timeout_ms", "allowCredentials", "userVerification"}
    if not required.issubset(set(data)) or not isinstance(data.get("challenge_id"), str):
        raise OwnerSignerRefused("پاسخ شروع احراز هویت مالک نامعتبر است.")
    if data.get("userVerification") != "required" or not isinstance(data.get("allowCredentials"), list) or not data["allowCredentials"]:
        raise OwnerSignerRefused("سیاست تأیید هویت کاربر (userVerification=required) در پاسخ امضاکننده برقرار نیست.")
    return data


def authorize_complete(challenge_id: str, assertion: dict[str, Any], *, socket_path: Path | None = None) -> dict[str, Any]:
    """Submit the browser WebAuthn assertion to the independent signer to mint the signed grant file."""
    if not isinstance(challenge_id, str) or not CHALLENGE_ID_RE.fullmatch(challenge_id):
        raise OwnerSignerRefused("شناسه چالش احراز هویت نامعتبر است.")
    if not isinstance(assertion, dict) or assertion.get("type") != "public-key":
        raise OwnerSignerRefused("ساختار امضای WebAuthn ارسال‌شده معتبر نیست.")
    data = _send_request(
        {"action": "complete", "challenge_id": challenge_id, "assertion": assertion},
        socket_path=socket_path,
    )
    required = {"authorized", "operation", "run_id", "target_sha", "expires_at"}
    if not required.issubset(set(data)) or data.get("authorized") is not True:
        raise OwnerSignerRefused("تأیید نهایی سرویس امضای مالک نامعتبر است.")
    return data


def ssh_authorize_begin(
    intent: dict[str, Any],
    *,
    actor: str = "",
    note: str = "",
    socket_path: Path | None = None,
) -> dict[str, Any]:
    """Create an immutable, short-lived pending SSH approval request on the independent signer."""
    clean_intent = validate_intent(intent)
    data = _send_request(
        {
            "action": "ssh_begin",
            "intent": _wire_intent(clean_intent),
            "actor": str(actor or "")[:120],
            "note": str(note or "")[:240],
        },
        socket_path=socket_path,
    )
    required = {"request_id", "status", "operation", "run_id", "release_id", "target_sha", "expires_at", "command"}
    if not required.issubset(set(data)) or not REQUEST_ID_RE.fullmatch(str(data.get("request_id") or "")):
        raise OwnerSignerRefused("پاسخ ایجاد درخواست تأیید SSH از سرویس امضا نامعتبر است.")
    if data.get("status") != "pending":
        raise OwnerSignerRefused("وضعیت اولیه درخواست تأیید SSH معتبر نیست.")
    return data


def ssh_authorize_status(request_id: str, *, socket_path: Path | None = None) -> dict[str, Any]:
    """Query safe status of a pending/finalized SSH approval request."""
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise OwnerSignerRefused("شناسه درخواست تأیید SSH نامعتبر است.")
    data = _send_request({"action": "ssh_status", "request_id": request_id}, socket_path=socket_path)
    required = {"request_id", "status", "operation", "run_id", "target_sha", "expires_at"}
    if not required.issubset(set(data)):
        raise OwnerSignerRefused("پاسخ وضعیت درخواست تأیید SSH ناقص است.")
    return data


def ssh_authorize_cancel(request_id: str, *, socket_path: Path | None = None) -> dict[str, Any]:
    """Cancel a still-pending SSH approval request on the independent signer."""
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise OwnerSignerRefused("شناسه درخواست تأیید SSH نامعتبر است.")
    data = _send_request({"action": "ssh_cancel", "request_id": request_id}, socket_path=socket_path)
    if data.get("status") != "cancelled":
        raise OwnerSignerRefused("لغو درخواست تأیید SSH توسط سرویس امضا تأیید نشد.")
    return data


def ssh_authorize_consume(request_id: str, *, socket_path: Path | None = None) -> dict[str, Any]:
    """Atomically consume an approved SSH request on the signer before queueing execution."""
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise OwnerSignerRefused("شناسه درخواست تأیید SSH نامعتبر است.")
    data = _send_request({"action": "ssh_consume", "request_id": request_id}, socket_path=socket_path)
    required = {"authorized", "approval_method", "operation", "run_id", "target_sha", "expires_at"}
    if not required.issubset(set(data)) or data.get("authorized") is not True or data.get("approval_method") != "ssh":
        raise OwnerSignerRefused("پاسخ مصرف مجوز تأییدشده SSH معتبر نیست.")
    return data
def ssh_authorize_submit_code(
    request_id: str,
    code: str,
    *,
    socket_path: Path | None = None,
) -> dict[str, Any]:
    """Submit an 8-digit one-time approval code to the independent signer for verification."""
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        raise OwnerSignerRefused("شناسه درخواست تأیید SSH نامعتبر است.")
    clean_code = str(code or "").strip()
    if not SSH_CODE_RE.fullmatch(clean_code):
        raise OwnerSignerRefused("کد تأیید باید دقیقاً ۸ رقم عددی باشد.")
    data = _send_request(
        {"action": "ssh_submit_code", "request_id": request_id, "code": clean_code},
        socket_path=socket_path,
    )
    required = {"approved", "approval_method", "request_id", "operation", "run_id", "target_sha"}
    if (
        not required.issubset(set(data))
        or data.get("approved") is not True
        or data.get("approval_method") != "ssh"
        or data.get("request_id") != request_id
    ):
        raise OwnerSignerRefused("پاسخ تأیید کد یک‌بارمصرف از سرویس امضا معتبر نیست.")
    return data
