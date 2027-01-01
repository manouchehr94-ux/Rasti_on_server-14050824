#!/usr/bin/env python3
"""RastiSi Portable Release Sync — Windows/Cross-Platform Laptop Transfer Tool.

Standard library only (Python 3.12+). Acts strictly as an authenticated transport bridge
between GitHub Actions (which builds, tests, and cryptographically signs the release
bundle) and the RastiSi Operations Center (which independently verifies the bundle
against root-controlled trust roots without ever contacting GitHub).

Security invariants:
- NEVER builds production release packages on the laptop.
- NEVER stores GitHub tokens, upload tokens, or SSH passwords in config, logs, or reports.
- ALWAYS pins numeric GitHub ``trusted_repo_id`` (survives repo rename; blocks repo swap).
- ALWAYS validates TLS certificates when communicating with GitHub and Ops Center.
- Resumable chunked upload with per-chunk SHA-256 and atomic local staging.
"""
from __future__ import annotations

import argparse
import hashlib
import getpass
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path(r"C:\RastiSi") if os.name == "nt" else Path.home() / "RastiSi"
CHUNK_SIZE = 2 * 1024 * 1024  # 2 MiB chunks for resumable upload
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SECRET_PATTERNS = (
    re.compile(r"(gh[pousr]_[A-Za-z0-9_]{16,})"),
    re.compile(r"(github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"(Bearer\s+[A-Za-z0-9._~+/=-]{12,})", re.IGNORECASE),
    re.compile(r"(-----BEGIN [A-Z ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+PRIVATE KEY-----)"),
)


class SyncError(RuntimeError):
    """Raised when portable sync encounters a policy, auth, or network error."""


def redact_secrets(text: str) -> str:
    cleaned = str(text or "")
    for pat in SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_layout(root: Path) -> dict[str, Path]:
    """Create the fixed portable release workspace layout under ``root``."""
    resolved = Path(root).expanduser().resolve()
    dirs = {
        "root": resolved,
        "launcher": resolved / "launcher",
        "config": resolved / "config",
        "source": resolved / "source" / "main",
        "source_main": resolved / "source" / "main",
        "releases": resolved / "releases",
        "incoming": resolved / "incoming",
        "downloads": resolved / "incoming",
        "bundles": resolved / "releases",
        "reports": resolved / "reports",
        "logs": resolved / "logs",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def append_log(logs_dir: Path, message: str) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    line = f"[{ts}] {redact_secrets(message)}\n"
    with (logs_dir / f"portable-sync-{day}.log").open("a", encoding="utf-8") as fh:
        fh.write(line)


def load_profile(root: Path) -> dict[str, Any]:
    cfg_path = ensure_layout(root)["config"] / "profile.json"
    if not cfg_path.is_file():
        raise SyncError(f"فایل پروفایل در {cfg_path} یافت نشد. ابتدا init-profile را اجرا کنید.")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    required = ("server_url", "trusted_repo_id", "repo_slug", "default_branch")
    for k in required:
        if not data.get(k):
            raise SyncError(f"فیلد الزامی {k} در profile.json ناقص است.")
    if not isinstance(data["trusted_repo_id"], int) or data["trusted_repo_id"] <= 0:
        raise SyncError("trusted_repo_id در profile.json باید عدد صحیح مثبت باشد.")
    # Guard against accidentally storing secrets in profile.json
    for forbidden in ("token", "github_token", "pat", "password", "upload_token", "secret", "ssh_key"):
        if forbidden in data:
            raise SyncError(f"کلید محرمانه {forbidden!r} نباید داخل profile.json ذخیره شود.")
    validate_server_url(data["server_url"])
    if data["default_branch"] != "main":
        raise SyncError("Only main is supported for portable release.")
    return data


def validate_server_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise SyncError("Ops Center must use an HTTPS origin without credentials or URL parameters.")
    return url.rstrip("/")


def save_profile(
    root: Path,
    *,
    server_url: str,
    trusted_repo_id: int,
    repo_slug: str,
    default_branch: str = "main",
    trust_dir: str = "",
) -> Path:
    dirs = ensure_layout(root)
    url = validate_server_url(server_url.strip())
    if default_branch != "main":
        raise SyncError("Only main is supported for portable release.")
    if trusted_repo_id <= 0:
        raise SyncError("trusted_repo_id باید عدد صحیح مثبت باشد.")
    profile = {
        "schema_version": 1,
        "server_url": url,
        "trusted_repo_id": int(trusted_repo_id),
        "repo_slug": repo_slug.strip(),
        "default_branch": default_branch.strip() or "main",
        "trust_dir": trust_dir.strip(),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    cfg_path = dirs["config"] / "profile.json"
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)
    return cfg_path


def resolve_github_token() -> str:
    """Resolve GitHub token ONLY from live gh auth / environment — never from config files."""
    env_tok = (os.environ.get("RASTISI_LAPTOP_GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    gh_bin = shutil.which("gh")
    if gh_bin:
        try:
            proc = subprocess.run(
                [gh_bin, "auth", "token"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except OSError:
            pass
    return ""


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        if new.scheme != "https" or old.netloc != new.netloc:
            raise SyncError("Cross-origin or insecure redirect refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _https_open(req, *, timeout, context):
    if urllib.parse.urlsplit(req.full_url).scheme != "https":
        raise SyncError("HTTPS required")
    opener = urllib.request.build_opener(SafeRedirect(), urllib.request.HTTPSHandler(context=context))
    return opener.open(req, timeout=timeout)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 30,
    ssl_context: ssl.SSLContext | None = None,
) -> tuple[int, dict[str, Any]]:
    ctx = ssl_context or ssl.create_default_context()
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with _https_open(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read((4 << 20) + 1)
            if len(raw) > (4 << 20):
                raise SyncError("JSON response exceeds size limit")
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read(4 << 20)
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            payload = {"error": raw.decode("utf-8", "replace")[:300]}
        return exc.code, payload
    except urllib.error.URLError as exc:
        raise SyncError(f"خطای شبکه در ارتباط با {urllib.parse.urlparse(url).netloc}: {redact_secrets(str(exc))}") from None


def github_api_json(
    path: str,
    *,
    token: str = "",
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    url = f"https://api.github.com{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "RastiSi-Portable-Sync/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    return _http_json(url, method=method, headers=headers, body=body, timeout=30)


def verify_github_repo_and_head(profile: dict[str, Any], token: str) -> dict[str, Any]:
    """Query GitHub API to verify numeric repo ID and resolve exact default branch HEAD."""
    slug = profile["repo_slug"]
    expected_id = int(profile["trusted_repo_id"])
    status, repo_data = github_api_json(f"/repositories/{expected_id}", token=token)
    if status != 200:
        raise SyncError(f"عدم دسترسی به مخزن گیت‌هاب {slug} (HTTP {status}). برای مخزن خصوصی ابتدا gh auth login انجام دهید.")
    actual_id = repo_data.get("id")
    if actual_id != expected_id:
        raise SyncError(
            f"تغییر غیرمجاز شناسه عددی مخزن! انتظار={expected_id} اما گیت‌هاب {actual_id} برگرداند. عملیات مسدود شد."
        )
    slug = str(repo_data.get("full_name") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug):
        raise SyncError("Invalid repository name returned for pinned numeric identity")
    branch = profile.get("default_branch") or repo_data.get("default_branch") or "main"
    b_status, b_data = github_api_json(f"/repos/{slug}/branches/{branch}", token=token)
    if b_status != 200:
        raise SyncError(f"خواندن شاخه {branch} ناموفق بود (HTTP {b_status}).")
    commit = b_data.get("commit") or {}
    head_sha = str(commit.get("sha") or "").strip().lower()
    if not SHA40_RE.fullmatch(head_sha):
        raise SyncError("شناسه HEAD شاخه main نامعتبر است.")
    return {
        "repo_id": actual_id,
        "repo_slug": str(repo_data.get("full_name") or slug),
        "private": bool(repo_data.get("private", False)),
        "default_branch": branch,
        "head_sha": head_sha,
    }


def fetch_server_status(server_url: str, upload_token: str) -> dict[str, Any]:
    url = f"{validate_server_url(server_url)}/ops/releases/portable/status/"
    headers = {"Accept": "application/json", "User-Agent": "RastiSi-Portable-Sync/1.0"}
    if upload_token:
        headers["Authorization"] = f"Bearer {upload_token}"
    status, data = _http_json(url, method="GET", headers=headers, timeout=20)
    if status != 200 or not data.get("ok"):
        raise SyncError(f"دریافت وضعیت سرور ناموفق بود (HTTP {status}): {data.get('error', '')}")
    return data


def resumable_upload_bundle(
    *,
    server_url: str,
    upload_token: str,
    bundle_path: Path,
    chunk_size: int = CHUNK_SIZE,
    on_progress=None,
) -> dict[str, Any]:
    """Upload a verified .rastirelease.zip via chunked resumable endpoints with per-chunk SHA-256."""
    if not bundle_path.is_file():
        raise SyncError(f"فایل بسته یافت نشد: {bundle_path}")
    total_size = bundle_path.stat().st_size
    if not 0 < total_size <= 512 * 1024 * 1024:
        raise SyncError("Bundle size out of bounds")
    bundle_sha256 = sha256_file(bundle_path)
    base = validate_server_url(server_url)
    auth_headers = {
        "Authorization": f"Bearer {upload_token}",
        "User-Agent": "RastiSi-Portable-Sync/1.0",
    }

    # 1. Init or resume upload session
    init_body = json.dumps({
        "filename": bundle_path.name,
        "bundle_sha256": bundle_sha256,
        "total_size": total_size,
    }).encode("utf-8")
    st, init_data = _http_json(
        f"{base}/ops/releases/portable/upload/init/",
        method="POST",
        headers={**auth_headers, "Content-Type": "application/json"},
        body=init_body,
    )
    if st not in (200, 201) or not init_data.get("ok"):
        raise SyncError(f"ایجاد نشست آپلود ناموفق بود (HTTP {st}): {init_data.get('error', '')}")

    session_id = str(uuid.UUID(str(init_data["session_id"])))
    offset = int(init_data.get("received_bytes") or 0)
    server_chunk_size = int(init_data.get("chunk_size") or chunk_size)
    if not 0 <= offset <= total_size or not 0 < server_chunk_size <= CHUNK_SIZE:
        raise SyncError("Invalid upload checkpoint")
    eff_chunk = min(chunk_size, server_chunk_size)

    # 2. Stream remaining chunks from exact server offset
    with bundle_path.open("rb") as fh:
        fh.seek(offset)
        while offset < total_size:
            data = fh.read(eff_chunk)
            if not data:
                break
            chunk_sha = hashlib.sha256(data).hexdigest()
            cst, cdata = _http_json(
                f"{base}/ops/releases/portable/upload/{session_id}/chunk/",
                method="POST",
                headers={
                    **auth_headers,
                    "Content-Type": "application/octet-stream",
                    "X-Upload-Offset": str(offset),
                    "X-Chunk-Sha256": chunk_sha,
                },
                body=data,
                timeout=60,
            )
            if cst != 200 or not cdata.get("ok"):
                raise SyncError(f"خطا در ارسال قطعه در offset={offset} (HTTP {cst}): {cdata.get('error', '')}")
            committed = int(cdata["received_bytes"])
            if committed != offset + len(data):
                raise SyncError("Invalid server upload acknowledgement")
            offset = committed
            if on_progress:
                on_progress(offset, total_size)

    # 3. Finalize and hand off to worker verification
    fst, fdata = _http_json(
        f"{base}/ops/releases/portable/upload/{session_id}/finalize/",
        method="POST",
        headers={**auth_headers, "Content-Type": "application/json"},
        body=b"{}",
        timeout=30,
    )
    if fst != 200 or not fdata.get("ok"):
        raise SyncError(f"نهایی‌سازی آپلود ناموفق بود (HTTP {fst}): {fdata.get('error', '')}")
    return fdata


def download_github_artifact_zip(
    *,
    repo_slug: str,
    artifact_id: int,
    token: str,
    incoming_dir: Path,
) -> Path:
    """Download a GitHub Actions artifact ZIP into incoming/ using a .partial file and atomic rename."""
    if not token:
        raise SyncError("برای دانلود artifact از گیت‌هاب احراز هویت محلی (gh auth login) الزامی است.")
    incoming_dir.mkdir(parents=True, exist_ok=True)
    partial = incoming_dir / f"artifact-{artifact_id}-{uuid.uuid4().hex[:8]}.zip.partial"
    final = incoming_dir / f"artifact-{artifact_id}.zip"
    url = f"https://api.github.com/repos/{repo_slug}/actions/artifacts/{artifact_id}/zip"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "RastiSi-Portable-Sync/1.0",
        },
    )
    ctx = ssl.create_default_context()
    class ArtifactRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            new = urllib.parse.urlsplit(newurl)
            if new.scheme != "https" or not new.hostname or new.username or new.password:
                raise SyncError("Unsafe artifact redirect")
            redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
            if redirected is not None and urllib.parse.urlsplit(req.full_url).netloc != new.netloc:
                redirected.remove_header("Authorization")
            return redirected
    opener = urllib.request.build_opener(ArtifactRedirect(), urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=120) as resp, partial.open("wb") as out:
            total = 0
            while True:
                buf = resp.read(1 << 20)
                if not buf:
                    break
                total += len(buf)
                if total > 520 * 1024 * 1024:
                    raise SyncError("Artifact exceeds size limit")
                out.write(buf)
        os.replace(partial, final)
        return final
    except Exception as exc:
        try:
            partial.unlink()
        except OSError:
            pass
        raise SyncError(f"دانلود artifact گیت‌هاب ناموفق بود: {redact_secrets(str(exc))}") from None



def sync_local_git_and_snapshot(
    *,
    layout: dict[str, Path],
    clone_url: str,
    target_sha: str,
    github_token: str,
    log_fn=None,
) -> Path:
    """Step 3 & 4: Fetch latest main into fixed git/repo and export tracked code into source/main."""
    import base64
    import io
    import shutil
    import tarfile
    import tempfile

    git_dir = layout["root"] / "git" / "repo"
    source_main = layout["source_main"]
    git_dir.parent.mkdir(parents=True, exist_ok=True)
    source_main.parent.mkdir(parents=True, exist_ok=True)

    # Pass token via GIT_CONFIG_* env vars so it NEVER appears in command-line args or .git/config
    basic = base64.b64encode(f"x-access-token:{github_token}".encode("utf-8")).decode("ascii")
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_COUNT"] = "1"
    env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
    env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {basic}"

    if not (git_dir / ".git").exists():
        subprocess.run(
            ["git", "clone", "--branch", "main", "--single-branch", clone_url, str(git_dir)],
            check=True,
            capture_output=True,
            env=env,
            timeout=300,
        )
    else:
        subprocess.run(
            ["git", "-C", str(git_dir), "remote", "set-url", "origin", clone_url],
            check=True,
            capture_output=True,
            env=env,
            timeout=30,
        )
        subprocess.run(
            ["git", "-C", str(git_dir), "fetch", "--prune", "origin", "main"],
            check=True,
            capture_output=True,
            env=env,
            timeout=300,
        )

    subprocess.run(
        ["git", "-C", str(git_dir), "checkout", "--detach", target_sha],
        check=True,
        capture_output=True,
        env=env,
        timeout=60,
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="rastisi-src-main-", dir=str(source_main.parent)))
    try:
        with tempfile.TemporaryFile() as archive:
            subprocess.run(
                ["git", "-C", str(git_dir), "archive", "--format=tar", target_sha],
                check=True, stdout=archive, stderr=subprocess.PIPE, env=env, timeout=180,
            )
            archive.seek(0)
            with tarfile.open(fileobj=archive, mode="r:") as tf:
                tf.extractall(path=str(tmp_dir), filter="data")
        previous = source_main.with_name("main-previous-" + uuid.uuid4().hex)
        if source_main.exists():
            os.replace(source_main, previous)
        try:
            os.replace(tmp_dir, source_main)
        except OSError:
            if previous.exists():
                os.replace(previous, source_main)
            raise
        if previous.exists():
            shutil.rmtree(previous)
    except Exception:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)
        raise
    if log_fn:
        log_fn(f"Tracked source snapshot updated at {source_main} for {target_sha[:12]}")
    return source_main


def find_or_dispatch_portable_run(
    *,
    full_name: str,
    target_sha: str,
    source_sha: str,
    github_token: str,
    poll_interval: float = 15.0,
    timeout_seconds: float = 3600.0,
    log_fn=None,
) -> dict[str, Any]:
    """Step 5 & 6: Find matching release-candidate run for target_sha or dispatch it, then monitor to completion."""
    if not SHA40_RE.fullmatch(source_sha) or not SHA40_RE.fullmatch(target_sha):
        raise SyncError("A valid active and target SHA are required")
    req_id = str(uuid.uuid4())
    exact_title = f"Release candidate {target_sha} request {req_id}"
    def api(path):
        status, data = github_api_json(path, token=github_token)
        if status != 200:
            raise SyncError(f"GitHub API refused request (HTTP {status})")
        return data

    path = f"/repos/{full_name}/actions/workflows/release-candidate.yml"
    status, _ = github_api_json(path + "/dispatches", token=github_token, method="POST",
        payload={"ref": "main", "inputs": {"sha": target_sha, "from_sha": source_sha,
                  "portable_mode": True, "request_id": req_id}})
    if status not in (200, 201, 204):
        raise SyncError(f"Release dispatch refused (HTTP {status})")
    deadline_find = time.monotonic() + 180
    run = None
    while time.monotonic() < deadline_find:
        runs = api(path + "/runs?branch=main&event=workflow_dispatch&per_page=100")
        matches = [r for r in runs.get("workflow_runs", [])
                   if r.get("head_sha") == target_sha and r.get("display_title") == exact_title
                   and r.get("head_branch") == "main" and r.get("event") == "workflow_dispatch"]
        if len(matches) > 1:
            raise SyncError("Ambiguous workflow run")
        if matches:
            run = matches[0]
            break
        time.sleep(min(5.0, poll_interval))
    if run is None:
        raise SyncError("Dispatched exact workflow but it was not located")

    run_id = int(run["id"])
    deadline = time.time() + timeout_seconds
    while True:
        cur = api(f"/repos/{full_name}/actions/runs/{run_id}")
        if cur.get("head_sha") != target_sha or cur.get("display_title") != exact_title:
            raise SyncError("Workflow run identity changed")
        status = cur.get("status")
        conclusion = cur.get("conclusion")
        attempt = int(cur.get("run_attempt") or 1)
        if log_fn:
            log_fn(f"CI run #{run_id} (attempt {attempt}): status={status} conclusion={conclusion or 'pending'}")
        if status == "completed":
            if conclusion != "success":
                raise RuntimeError(f"CI run #{run_id} failed with conclusion={conclusion!r}")
            return {"run_id": run_id, "run_attempt": attempt, "html_url": cur.get("html_url", ""), "raw": cur}
        if time.time() > deadline:
            raise RuntimeError(f"Timed out waiting for CI run #{run_id} to complete.")
        time.sleep(poll_interval)


def verify_downloaded_bundle_locally(
    *,
    bundle_path: Path,
    expected_repo_id: int,
    expected_target_sha: str,
    expected_run_id: int | None,
    expected_run_attempt: int | None,
    trust_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify cryptographic receipt locally; missing trust or verifier is fatal."""
    if trust_dir is None or not trust_dir.is_dir():
        raise SyncError("Local trusted public-key policy directory is required")
    import importlib.util
    candidates = (Path(__file__).resolve().with_name("portable_bundle.py"),
                  Path(__file__).resolve().parents[2] / "deploy" / "release" / "portable_bundle.py")
    pb_path = next((p for p in candidates if p.is_file()), None)
    if pb_path is None:
        raise SyncError("Trusted portable_bundle.py must be installed with the launcher")
    spec = importlib.util.spec_from_file_location("_local_portable_bundle", str(pb_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    try:
        result = mod.verify_portable_bundle(bundle_path, trust_dir=trust_dir,
            expected_target_sha=expected_target_sha)
    except mod.PortableBundleRefused as exc:
        raise SyncError(f"Local signature verification refused: {exc}") from None
    receipt = result["receipt"]
    if (receipt["repository_id"] != expected_repo_id
            or (expected_run_id is not None and receipt["run_id"] != expected_run_id)
            or (expected_run_attempt is not None and receipt["run_attempt"] != expected_run_attempt)):
        raise SyncError("Signed bundle repository or run identity mismatch")
    return result


def poll_server_upload_completion(
    *,
    server_url: str,
    upload_token: str,
    session_id: str,
    poll_interval: float = 3.0,
    timeout_seconds: float = 300.0,
    log_fn=None,
) -> dict[str, Any]:
    """Step 10: Poll Ops Center upload status until worker finishes offline verification and returns candidate URL."""
    base = validate_server_url(server_url)
    headers = {"Authorization": f"Bearer {upload_token}"}
    deadline = time.time() + timeout_seconds
    while True:
        code, st = _http_json(f"{base}/ops/releases/portable/upload/{session_id}/status/", headers=headers)
        if code != 200 or not st.get("ok"):
            raise SyncError(f"Upload status refused (HTTP {code})")
        status = st.get("status")
        if log_fn:
            log_fn(f"Server verification status: {status} (candidate_id={st.get('candidate_id') or '-'})")
        if status == "verified":
            return st
        if status == "rejected":
            raise RuntimeError(f"Server rejected portable bundle: {st.get('rejection_reason') or 'unknown error'}")
        if time.time() > deadline:
            raise RuntimeError("Timed out waiting for server worker verification.")
        time.sleep(poll_interval)


def sync_latest_release(
    *,
    root: Path,
    server_url_override: str = "",
    upload_token: str = "",
    github_token: str = "",
    trust_dir: Path | None = None,
    skip_git_snapshot: bool = False,
) -> dict[str, Any]:
    """Unified 10-step owner flow: Server Status -> Repo ID -> Git Fetch/Snapshot -> CI Run/Monitor -> Download -> Verify -> Upload -> Candidate Link."""
    import zipfile
    layout = ensure_layout(root)
    profile = load_profile(root)
    server_url = validate_server_url(server_url_override or profile["server_url"])
    gh_tok = github_token or resolve_github_token()
    up_tok = upload_token or os.environ.get("RASTISI_PORTABLE_UPLOAD_TOKEN", "").strip()
    if not up_tok:
        raise RuntimeError("RASTISI_PORTABLE_UPLOAD_TOKEN is required (never saved in profile.json).")

    def _log(msg: str) -> None:
        safe = redact_secrets(msg)
        append_log(layout["logs"], safe)
        print(f"[RastiSi] {safe}")

    # 1. Server active SHA
    srv = fetch_server_status(server_url, up_tok)
    active_sha = str(srv.get("active_sha") or "").strip().lower()
    _log(f"Step 1/10: Server active SHA = {active_sha[:12] or 'none'} (profile={srv.get('release_source_profile')})")

    # 2. Identify repo by numeric repository ID & fetch latest main SHA
    gh = verify_github_repo_and_head(profile, gh_tok)
    target_sha = str(gh["head_sha"]).strip().lower()
    full_name = str(gh["repo_slug"])
    _log(f"Step 2/10: Verified repo ID {gh['repo_id']} ({full_name}), main HEAD = {target_sha[:12]}")

    if not SHA40_RE.fullmatch(active_sha) or srv.get("release_source_profile") not in ("portable_bundle", "hybrid"):
        raise SyncError("Server must enable portable intake (hybrid or portable_bundle) with a valid active SHA")
    if srv.get("trusted_repo_id") != profile["trusted_repo_id"]:
        raise SyncError("Server trusted repository does not match local profile")
    if trust_dir is None or not trust_dir.is_dir():
        raise SyncError("Local trust directory required before dispatch")

    # 3 & 4. Fetch latest main & export tracked code into source/main
    if not skip_git_snapshot:
        clone_url = f"https://github.com/{full_name}.git"
        sync_local_git_and_snapshot(
            layout=layout,
            clone_url=clone_url,
            target_sha=target_sha,
            github_token=gh_tok,
            log_fn=_log,
        )

    if active_sha == target_sha:
        _log("Server is already running the latest main commit; snapshot synchronized.")
        return {"ok": True, "already_up_to_date": True, "active_sha": active_sha, "target_sha": target_sha}

    # Re-use only a cryptographically verified, unexpired local bundle for this exact
    # repository, active server SHA and current main. Never trust its filename alone.
    local_ver = None
    for cached in sorted(layout["bundles"].glob(f"rastisi-{target_sha[:12]}-*.rastirelease.zip")):
        try:
            checked = verify_downloaded_bundle_locally(
                bundle_path=cached, expected_repo_id=int(profile["trusted_repo_id"]),
                expected_target_sha=target_sha, expected_run_id=None,
                expected_run_attempt=None, trust_dir=trust_dir,
            )
            if checked["receipt"]["source_sha"] != active_sha:
                continue
            local_ver = checked
            bundle_path = cached
            run_id = checked["receipt"]["run_id"]
            run_attempt = checked["receipt"]["run_attempt"]
            _log(f"Reusing signed bundle for exact source and target (run #{run_id}).")
            break
        except (SyncError, OSError, ValueError):
            continue
    if local_ver is None:
        # 5 & 6. Find or dispatch release-candidate.yml and monitor until green
        run_info = find_or_dispatch_portable_run(
            full_name=full_name,
            target_sha=target_sha,
            source_sha=active_sha,
            github_token=gh_tok,
            log_fn=_log,
        )
        run_id = run_info["run_id"]
        run_attempt = run_info["run_attempt"]

        # 7. Download exact portable-bundle-<target_sha> artifact for this run_id
        code, arts = github_api_json(f"/repos/{full_name}/actions/runs/{run_id}/artifacts?per_page=100", token=gh_tok)
        if code != 200:
            raise SyncError(f"Artifact list refused (HTTP {code})")
        expected_art_name = f"portable-bundle-{target_sha}"
        matched = [a for a in (arts.get("artifacts") or []) if a.get("name") == expected_art_name and not a.get("expired")]
        if len(matched) != 1:
            raise SyncError(f"Expected exactly one artifact {expected_art_name!r} on run #{run_id}")
        _log(f"Step 7/10: Downloading artifact {expected_art_name} (id={matched[0]['id']})...")
        art_zip_out = download_github_artifact_zip(repo_slug=full_name, artifact_id=int(matched[0]["id"]), token=gh_tok, incoming_dir=layout["downloads"])

        bundle_path = layout["bundles"] / f"rastisi-{target_sha[:12]}-run{run_id}-a{run_attempt}.rastirelease.zip"
        with zipfile.ZipFile(art_zip_out, "r") as outer:
            inner_bundles = [n for n in outer.namelist() if n.endswith(".rastirelease.zip")]
            if len(inner_bundles) != 1:
                raise RuntimeError(f"Expected 1 .rastirelease.zip inside artifact, found {inner_bundles}")
            info = outer.getinfo(inner_bundles[0])
            if not 0 < info.file_size <= 512 * 1024 * 1024:
                raise SyncError("Inner bundle size out of bounds")
            temp_path = bundle_path.with_suffix(".partial")
            try:
                with outer.open(info) as inp, temp_path.open("wb") as out:
                    shutil.copyfileobj(inp, out, length=1 << 20)
                os.replace(temp_path, bundle_path)
            finally:
                temp_path.unlink(missing_ok=True)

        # 8. Local pre-upload verification
        _log("Step 8/10: Verifying downloaded bundle digest, receipt identity, and structure locally...")
        local_ver = verify_downloaded_bundle_locally(
            bundle_path=bundle_path,
            expected_repo_id=int(profile["trusted_repo_id"]),
            expected_target_sha=target_sha,
            expected_run_id=run_id,
            expected_run_attempt=run_attempt,
            trust_dir=trust_dir,
        )

    if local_ver["receipt"]["source_sha"] != active_sha:
        raise SyncError("Signed bundle source does not match active server SHA")

    # 9. Resumable upload to server quarantine
    _log(f"Step 9/10: Uploading {bundle_path.name} ({bundle_path.stat().st_size} bytes) with resume support...")
    up_res = resumable_upload_bundle(
        server_url=server_url,
        upload_token=up_tok,
        bundle_path=bundle_path,
        on_progress=lambda done, tot: print(f"  Upload progress: {done}/{tot} bytes ({int(done * 100 / max(tot, 1))}%)"),
    )

    # 10. Poll worker verification and print candidate URL
    final_st = poll_server_upload_completion(
        server_url=server_url,
        upload_token=up_tok,
        session_id=up_res["session_id"],
        log_fn=_log,
    )
    rel_url = final_st.get("candidate_url") or ""
    if not rel_url.startswith("/ops/releases/") or not final_st.get("candidate_id"):
        raise SyncError("Verified upload did not return a valid candidate link")
    cand_url = f"{server_url}{rel_url}"
    _log(f"Step 10/10: Verified! Candidate ready at: {cand_url}")
    return {
        "ok": True,
        "target_sha": target_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "bundle_sha256": local_ver["bundle_sha256"],
        "session_id": up_res["session_id"],
        "candidate_id": final_st.get("candidate_id"),
        "candidate_url": cand_url,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RastiSi Portable Release Sync (Laptop Tool)")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="Workspace root directory (default C:\\RastiSi)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init-profile", help="Initialize non-secret profile.json and folder structure")
    p_init.add_argument("--server-url", required=True)
    p_init.add_argument("--repo-id", type=int, required=True)
    p_init.add_argument("--repo-slug", required=True)
    p_init.add_argument("--branch", default="main")
    p_init.add_argument("--trust-dir", default="")

    p_sync = sub.add_parser("sync", help="Unified 10-step flow: status -> repo ID -> git/source -> CI -> download -> verify -> upload -> candidate")
    p_sync.add_argument("--server-url", default="")
    p_sync.add_argument("--trust-dir", default="")
    p_sync.add_argument("--upload-token-env", default="RASTISI_PORTABLE_UPLOAD_TOKEN")
    p_sync.add_argument("--skip-git-snapshot", action="store_true")

    sub.add_parser("download-main", help="Download tracked main only; no server or upload credentials")

    p_status = sub.add_parser("status", help="Show active server SHA vs latest verified GitHub main")
    p_status.add_argument("--upload-token-env", default="RASTISI_PORTABLE_UPLOAD_TOKEN")

    p_upload = sub.add_parser("upload-bundle", help="Resumably upload a verified .rastirelease.zip to Ops Center")
    p_upload.add_argument("--bundle", required=True)
    p_upload.add_argument("--upload-token-env", default="RASTISI_PORTABLE_UPLOAD_TOKEN")

    args = parser.parse_args(argv)
    root = Path(args.root)
    dirs = ensure_layout(root)

    try:
        if args.cmd == "init-profile":
            cfg_path = save_profile(
                root,
                server_url=args.server_url,
                trusted_repo_id=args.repo_id,
                repo_slug=args.repo_slug,
                default_branch=args.branch,
                trust_dir=args.trust_dir,
            )
            append_log(dirs["logs"], f"Profile initialized at {cfg_path} (repo_id={args.repo_id})")
            print(json.dumps({"ok": True, "profile": str(cfg_path)}, ensure_ascii=False))
            return 0

        profile = load_profile(root)
        if args.cmd == "download-main":
            gh_tok = resolve_github_token()
            gh = verify_github_repo_and_head(profile, gh_tok)
            snapshot = sync_local_git_and_snapshot(
                layout=dirs, clone_url=f"https://github.com/{gh['repo_slug']}.git",
                target_sha=gh["head_sha"], github_token=gh_tok,
            )
            print(json.dumps({"ok": True, "sha": gh["head_sha"], "snapshot": str(snapshot)}, ensure_ascii=False))
            return 0
        if args.cmd == "sync":
            up_tok = os.environ.get(args.upload_token_env, "").strip() or getpass.getpass("Scoped upload token: ")
            tdir = Path(args.trust_dir) if args.trust_dir else (Path(profile["trust_dir"]) if profile.get("trust_dir") else None)
            res = sync_latest_release(
                root=root,
                server_url_override=args.server_url,
                upload_token=up_tok,
                trust_dir=tdir,
                skip_git_snapshot=args.skip_git_snapshot,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "status":
            gh_tok = resolve_github_token()
            gh = verify_github_repo_and_head(profile, gh_tok)
            up_tok = os.environ.get(args.upload_token_env, "").strip() or getpass.getpass("Scoped upload token: ")
            srv = fetch_server_status(profile["server_url"], up_tok)
            out = {"ok": True, "github": gh, "server": srv}
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "upload-bundle":
            up_tok = os.environ.get(args.upload_token_env, "").strip()
            if not up_tok:
                up_tok = getpass.getpass("Scoped upload token: ")
            bundle_path = Path(args.bundle).resolve()

            def _progress(done: int, total: int) -> None:
                pct = int((done * 100) / total) if total else 100
                sys.stderr.write(f"\rUploading: {done}/{total} bytes ({pct}%)")
                sys.stderr.flush()

            res = resumable_upload_bundle(
                server_url=profile["server_url"],
                upload_token=up_tok,
                bundle_path=bundle_path,
                on_progress=_progress,
            )
            sys.stderr.write("\n")
            append_log(dirs["logs"], f"Uploaded bundle {bundle_path.name} -> session={res.get('session_id')}")
            report_path = dirs["reports"] / f"upload-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json"
            report_path.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            final = poll_server_upload_completion(
                server_url=profile["server_url"], upload_token=up_tok, session_id=res["session_id"],
            )
            link = final.get("candidate_url") or ""
            if not link.startswith("/ops/releases/") or not final.get("candidate_id"):
                raise SyncError("Verified upload did not return a valid candidate link")
            print(json.dumps({"ok": True, "candidate_url": profile["server_url"] + link}, ensure_ascii=False, indent=2))
            return 0
    except (SyncError, ValueError, OSError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        append_log(dirs["logs"], f"ERROR: {exc}")
        print(json.dumps({"ok": False, "error": redact_secrets(str(exc))}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
