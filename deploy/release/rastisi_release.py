#!/usr/bin/env python3
"""RastiSi release orchestrator (standard library only, Python 3.8+). Runs as the unprivileged deploy user, never as root.

    stage     unpack a verified artifact into an immutable release directory and build/reuse its virtualenv
    activate  gate -> migrate (only when allowed) -> publish static -> atomic switch -> restart -> verify -> keep or roll back
    rollback  switch back to the previous (or a named) release and verify it
    status    what is running, what can be rolled back to, any incident
    list / prune / resolve / cutover / check-config

Design rules (the reasons are in docs/deployment/RELEASE_PIPELINE.md):
  * one deployment at a time: an exclusive flock; a second one exits 75 immediately;
  * the code is immutable and keyed by commit; configuration, media, database, Redis and secrets live outside the release;
  * the previous release is switched back to automatically ONLY when that is provably safe (no migration was applied, or only
    additive ones). Otherwise the tool stops, writes state/INCIDENT and exits 2 for a human;
  * an interrupted run (SSH loss does not matter, the run is detached; a killed process does) leaves an in_progress marker, which the
    next run turns into an INCIDENT instead of guessing;
  * nothing here prints a secret: the environment file is read only by the app-side helper, output is redacted.
"""

import argparse
import calendar
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rastisi_common as C  # noqa: E402

DESTRUCTIVE_PHRASE_PREFIX = "I-ACCEPT-DESTRUCTIVE-MIGRATION-"
UNSAFE_ROLLBACK_PHRASE = "I-UNDERSTAND-THE-DATABASE-MAY-NOT-MATCH-THE-OLD-CODE"


class Abort(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# =================================================================================================================== state
class State:
    def __init__(self, cfg):
        self.cfg = cfg
        self.dir = cfg.state
        self.status_file = self.dir / "status.json"
        self.active_file = self.dir / "active.json"
        self.history_file = self.dir / "history.jsonl"
        self.incident_file = self.dir / "INCIDENT"
        self.in_progress_file = self.dir / "in_progress.json"
        self.lock_file = self.dir / "deploy.lock"

    def ensure(self):
        for d in (self.cfg.base, self.cfg.releases, self.cfg.venvs, self.cfg.staging, self.dir, self.dir / "runs"):
            d.mkdir(parents=True, exist_ok=True)

    def statuses(self):
        return C.read_json(self.status_file, {})

    def set_status(self, release_id, status, **extra):
        data = self.statuses()
        prev = data.get(release_id) if isinstance(data.get(release_id), dict) else {}
        if prev.get("manifest_sha256") and "manifest_sha256" not in extra:
            extra["manifest_sha256"] = prev["manifest_sha256"]
        data[release_id] = dict(extra, status=status, updated=C.utc_stamp())
        C.atomic_write_json(self.status_file, data)

    def active(self):
        return C.read_json(self.active_file, {})

    def set_active(self, **data):
        C.atomic_write_json(self.active_file, data)

    def history(self, **event):
        event.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        line = json.dumps(event, sort_keys=True)
        with open(str(self.history_file), "a", encoding="utf-8") as fh:
            fh.write(C.redact(line) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def incident(self):
        return self.incident_file.read_text(encoding="utf-8") if self.incident_file.exists() else None

    def raise_incident(self, reason, **details):
        body = {"reason": reason, "at": C.utc_stamp(), "details": details}
        C.atomic_write_text(self.incident_file, C.redact(json.dumps(body, indent=2, sort_keys=True)) + "\n")
        self.history(event="incident", reason=reason)

    def mark_in_progress(self, run_id, release_id, phase):
        C.atomic_write_json(self.in_progress_file, {"run_id": run_id, "release": release_id, "phase": phase, "at": C.utc_stamp()})

    def clear_in_progress(self):
        try:
            self.in_progress_file.unlink()
        except FileNotFoundError:
            pass


class Lock:
    """Exclusive, non-blocking, released automatically when the process dies."""

    def __init__(self, path):
        self.path = path
        self.fh = None

    def acquire(self):
        self.fh = open(str(self.path), "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            self.fh = None
            return False
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write("pid=%d since=%s\n" % (os.getpid(), C.utc_stamp()))
        self.fh.flush()
        return True

    def release(self):
        if self.fh:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None


# =================================================================================================================== helpers
class Tool:
    """The three outside worlds the orchestrator talks to: the app-side helper (as the app user), systemctl, and the smoke runner."""

    def __init__(self, cfg, say):
        self.cfg = cfg
        self.say = say

    def _run(self, cmd, timeout, input_text=None):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input_text)
        except subprocess.TimeoutExpired:
            return 124, "", "timed out after %ss" % timeout
        return proc.returncode, proc.stdout, proc.stderr

    def app(self, *args, timeout=600):
        """Run the privileged-boundary helper. Returns (ok, json_result)."""
        cmd = self.cfg.command("app_runner", "") + list(args)
        rc, out, err = self._run(cmd, timeout)
        for line in (err or "").splitlines():
            self.say("    | " + line)
        result = {}
        for line in reversed((out or "").strip().splitlines()):
            try:
                result = json.loads(line)
                break
            except ValueError:
                continue
        ok = rc == 0 and bool(result.get("ok", False))
        if not ok and not result:
            result = {"ok": False, "error": "helper exited %s without a result" % rc}
        return ok, result

    def systemctl(self, verb):
        cmd = self.cfg.command("systemctl", "sudo -n /usr/bin/systemctl") + [verb, self.cfg.get("service")]
        rc, out, err = self._run(cmd, 120)
        return rc, (out or "").strip(), (err or "").strip()

    def service_active(self):
        rc, out, _ = self.systemctl("is-active")
        return rc == 0 and out == "active"


def release_dir(cfg, release_id):
    if not C.RELEASE_ID_RE.match(release_id or ""):
        raise Abort(C.EXIT_POLICY, "invalid release id: %r" % release_id)
    return cfg.releases / release_id


def read_release(cfg, release_id):
    meta = C.read_json(release_dir(cfg, release_id) / "release.json")
    if not meta:
        raise Abort(C.EXIT_POLICY, "release %s is not staged" % release_id)
    return meta


def current_release_id(cfg):
    link = cfg.current_link
    if not link.is_symlink():
        return None
    name = os.path.basename(os.readlink(str(link)).rstrip("/"))
    return name if C.RELEASE_ID_RE.match(name) else None


def previous_release_id(cfg):
    link = cfg.previous_link
    if not link.is_symlink():
        return None
    name = os.path.basename(os.readlink(str(link)).rstrip("/"))
    return name if C.RELEASE_ID_RE.match(name) else None


# ===================================================================================================================== stage
def check_offline_maintenance(cfg):
    import offline_maintenance_guard
    if offline_maintenance_guard.blocked(cfg.base):
        raise Abort(C.EXIT_BUSY, "Offline maintenance gate closed or unavailable")


def cmd_stage(cfg, args):
    st = State(cfg)
    st.ensure()
    lock = Lock(st.lock_file)
    if not lock.acquire():
        raise Abort(C.EXIT_BUSY, "another release operation holds the deployment lock")
    try:
        check_offline_maintenance(cfg)
        return stage_locked(cfg, st, args)
    finally:
        lock.release()


def finish_stage(cfg, args, release_id):
    result = {"ok": True, "release": release_id}
    if args.run_id:
        C.atomic_write_json(cfg.state / "runs" / args.run_id / "result.json", result)
    print(json.dumps(result))
    return C.EXIT_OK


def report_progress(phase):
    # Fixed observation only, not a result or authorization record.
    try:
        print("RASTISI_PROGRESS_V1 " + phase, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # Observation must never abort the privileged operation.
        pass


def stage_locked(cfg, st, args):
    if args.run_id and not C.RUN_ID_RE.fullmatch(args.run_id):
        raise Abort(C.EXIT_POLICY, "invalid staging run id")
    if not C.SHA256_RE.match(args.sha256 or ""):
        raise Abort(C.EXIT_POLICY, "--sha256 must be the 64-hex digest computed by the build job")
    if not C.SHA_RE.match(args.sha or ""):
        raise Abort(C.EXIT_POLICY, "--sha must be a full 40-hex commit id")
    try:
        release_source_profile = C.resolve_release_source(cfg)
    except C.ConfigError as exc:
        raise Abort(C.EXIT_POLICY, str(exc))
    portable_bundle_arg = (getattr(args, "portable_bundle", "") or "").strip()
    if release_source_profile == "portable_bundle" and not portable_bundle_arg:
        raise Abort(C.EXIT_POLICY, "portable_bundle mode requires --portable-bundle verified archive for staging")

    if release_source_profile == "github_live" and portable_bundle_arg:
        raise Abort(C.EXIT_POLICY, "portable staging is disabled by github_live host policy")
    artifact_arg = (getattr(args, "artifact", "") or "").strip()
    portable_verified = None
    portable_bundle_path = None
    temp_tar_dir = None
    if portable_bundle_arg:
        import portable_bundle as PB
        tdir = Path(cfg.get("portable_trust_dir")) if cfg.get("portable_trust_dir") else None
        bpath = Path(portable_bundle_arg)
        if bpath.is_symlink() or not bpath.is_file():
            raise Abort(C.EXIT_POLICY, "portable bundle must be a regular non-symlink file")
        extract_target = None
        if not artifact_arg:
            temp_tar_dir = Path(tempfile.mkdtemp(prefix="rastisi-portable-tar-", dir=str(cfg.staging)))
            extract_target = temp_tar_dir / "release.tar.gz"
        try:
            portable_verified = PB.verify_portable_bundle(
                bpath,
                trust_dir=tdir,
                expected_target_sha=args.sha,
                extract_tar_to=extract_target,
            )
        except PB.PortableBundleRefused as exc:
            if temp_tar_dir is not None:
                shutil.rmtree(str(temp_tar_dir), ignore_errors=True)
            raise Abort(C.EXIT_POLICY, "portable bundle verification failed during staging: %s" % exc)
        if portable_verified["receipt"]["artifact_sha256"] != args.sha256:
            if temp_tar_dir is not None:
                shutil.rmtree(str(temp_tar_dir), ignore_errors=True)
            raise Abort(C.EXIT_POLICY, "portable bundle receipt artifact_sha256 differs from --sha256")
        portable_bundle_path = bpath
        artifact = extract_target if extract_target is not None else Path(artifact_arg)
    else:
        if not artifact_arg:
            raise Abort(C.EXIT_POLICY, "--artifact is required when --portable-bundle is not provided")
        artifact = Path(artifact_arg)
    if not artifact.is_file():
        if temp_tar_dir is not None:
            shutil.rmtree(str(temp_tar_dir), ignore_errors=True)
        raise Abort(C.EXIT_POLICY, "artifact not found: %s" % artifact)

    report_progress("stage.digest")
    actual = C.sha256_file(artifact)
    if actual != args.sha256:
        raise Abort(C.EXIT_POLICY, "artifact checksum mismatch (expected %s, got %s)" % (args.sha256, actual))
    if args.run_id:
        for candidate in cfg.releases.iterdir():
            if not C.RELEASE_ID_RE.fullmatch(candidate.name):
                continue
            previous = C.read_json(candidate / "release.json", {})
            if previous.get("sha") == args.sha and previous.get("artifact_sha256") == actual:
                if portable_verified is None and previous.get("release_source") == "portable_bundle":
                    continue
                if portable_verified is not None:
                    if (
                        previous.get("release_source") != "portable_bundle"
                        or previous.get("receipt_sha256") != portable_verified["receipt_sha256"]
                        or previous.get("portable_bundle_sha256") != portable_verified["bundle_sha256"]
                        or not (candidate / "portable-bundle.zip").is_file()
                    ):
                        continue
                if candidate.name not in st.statuses():
                    st.set_status(candidate.name, "staged", sha=args.sha)
                if temp_tar_dir is not None:
                    shutil.rmtree(str(temp_tar_dir), ignore_errors=True)
                return finish_stage(cfg, args, candidate.name)

    release_id = "%s-%s" % (C.utc_stamp(), args.sha[:12])
    final = cfg.releases / release_id
    if final.exists():
        raise Abort(C.EXIT_BUSY, "release id already exists; retry staging")
    work = cfg.releases / (".staging-" + release_id)
    if work.exists():
        shutil.rmtree(str(work))
    work.mkdir(parents=True)
    try:
        try:
            report_progress("stage.unpack")
            C.safe_extract_tar(artifact, work)
        except (ValueError, tarfile.TarError, OSError) as exc:
            raise Abort(C.EXIT_POLICY, "artifact rejected: %s" % exc)
        manifest = C.read_json(work / "release-manifest.json")
        if not manifest or manifest.get("schema") != 1:
            raise Abort(C.EXIT_POLICY, "artifact has no valid release-manifest.json")
        if manifest.get("sha") != args.sha:
            raise Abort(C.EXIT_POLICY, "manifest commit %s does not match the requested commit" % manifest.get("sha"))
        from runtime_check import check_runtime
        try:
            check_runtime(cfg.get("python") or sys.executable, manifest)
        except ValueError as exc:
            raise Abort(C.EXIT_POLICY, str(exc))
        bad = []
        for rel, digest in sorted(manifest.get("files", {}).items()):
            p = work / rel
            if not p.is_file() or C.sha256_file(p) != digest:
                bad.append(rel)
                if len(bad) >= 5:
                    break
        if bad:
            raise Abort(C.EXIT_POLICY, "artifact content does not match its manifest: %s" % ", ".join(bad))
        required_files = ["app/manage.py"]
        if (work / "app/apps/storefront_builder/v4_workspace.py").is_file():
            required_files.append("app/docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html")
        manifest_files = manifest.get("files") or {}
        missing_required = [
            rel for rel in required_files
            if rel not in manifest_files or not (work / rel).is_file() or (work / rel).stat().st_size == 0
        ]
        if missing_required:
            raise Abort(C.EXIT_POLICY, "artifact is missing required runtime file(s): %s" % ", ".join(missing_required))
        lock_text = (work / "requirements.lock").read_text(encoding="utf-8")
        import hashlib
        lock_key = hashlib.sha256(lock_text.encode("utf-8")).hexdigest()[:16]
        if manifest.get("lock_sha256") and not manifest["lock_sha256"].startswith(lock_key):
            raise Abort(C.EXIT_POLICY, "requirements.lock does not match the manifest")
        report_progress("stage.venv")
        venv = ensure_venv(cfg, work, lock_key, manifest)
        # compile now so the app user never needs write access to the code
        subprocess.run([str(venv / "bin" / "python"), "-m", "compileall", "-q", str(work / "app")], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (work / "venv").symlink_to(os.path.relpath(str(venv), str(work)))
        report_progress("stage.finalize")
        manifest_sha256 = C.sha256_file(work / "release-manifest.json")
        meta = dict(manifest, id=release_id, staged_at=C.utc_stamp(), venv_key=lock_key, kind="release")
        meta["artifact_sha256"] = actual
        meta["manifest_sha256"] = manifest_sha256
        meta["release_source"] = "github_live"
        if portable_verified is not None:
            rec = portable_verified["receipt"]
            meta["release_source"] = "portable_bundle"
            meta["repository_id"] = int(rec["repository_id"])
            meta["repository_slug"] = rec["repository_slug"]
            meta["ci_run_id"] = str(rec["run_id"])
            meta["ci_run_attempt"] = int(rec["run_attempt"])
            meta["receipt_sha256"] = portable_verified["receipt_sha256"]
            meta["policy_id"] = rec["policy_id"]
            meta["policy_version"] = int(rec["policy_version"])
            meta["policy_epoch"] = int(rec["policy_epoch"])
            meta["policy_digest"] = rec["policy_digest"]
            meta["portable_bundle_sha256"] = portable_verified["bundle_sha256"]
            meta["signing_key_id"] = rec["key_id"]
            meta["tooling_version_required"] = rec["tooling_version_required"]
            bsize = portable_bundle_path.stat().st_size
            reserve = cfg.int("min_free_mb", 500) * 1024 * 1024
            if shutil.disk_usage(work).free < reserve + bsize:
                raise Abort(C.EXIT_POLICY, "insufficient disk space to store immutable portable-bundle.zip")
            copy_hasher = hashlib.sha256()
            copied = 0
            src_fd = os.open(str(portable_bundle_path), os.O_RDONLY | os.O_NOFOLLOW)
            try:
                with os.fdopen(src_fd, "rb") as src_fh, open(str(work / "portable-bundle.zip"), "wb") as dst_fh:
                    while True:
                        blk = src_fh.read(1 << 20)
                        if not blk:
                            break
                        copied += len(blk)
                        copy_hasher.update(blk)
                        dst_fh.write(blk)
                    dst_fh.flush()
                    os.fsync(dst_fh.fileno())
            except OSError as exc:
                raise Abort(C.EXIT_POLICY, "failed to copy immutable portable-bundle.zip: %s" % exc)
            if copied != bsize or copy_hasher.hexdigest() != portable_verified["bundle_sha256"]:
                raise Abort(C.EXIT_POLICY, "portable bundle changed on disk during staging (TOCTOU detected)")
            os.chmod(work / "portable-bundle.zip", 0o440)
            pr_dir = work / "portable-receipt"
            pr_dir.mkdir(mode=0o750, exist_ok=True)
            (pr_dir / "final-receipt.json").write_bytes(portable_verified["receipt_bytes"])
            os.chmod(pr_dir / "final-receipt.json", 0o440)
            (pr_dir / "final-receipt.sig").write_bytes(portable_verified["signature_bytes"])
            os.chmod(pr_dir / "final-receipt.sig", 0o440)
        meta.pop("files", None)
        C.atomic_write_json(work / "release.json", meta, mode=0o644)
        for sub in (work / "wheelhouse",):
            if sub.exists():
                shutil.rmtree(str(sub))                      # only needed to build the venv
        make_readonly(work)
        os.rename(str(work), str(final))
        C.fsync_directory(cfg.releases)
    except BaseException:
        shutil.rmtree(str(work), ignore_errors=True)
        raise
    finally:
        if temp_tar_dir is not None:
            shutil.rmtree(str(temp_tar_dir), ignore_errors=True)
    st.set_status(release_id, "staged", sha=args.sha, manifest_sha256=manifest_sha256)
    st.history(event="staged", release=release_id, sha=args.sha, actor=args.actor or "")
    C.log("staged release %s (commit %s, migrations: %s)" % (release_id, args.sha[:12], (manifest.get("migration_report") or {}).get("level", "?")))
    return finish_stage(cfg, args, release_id)


def make_readonly(path):
    """Code is read-only once staged: directories r-x for owner and group, files r-- (r-x when executable). Failure to chmod is not fatal."""
    for root, dirs, files in os.walk(str(path), followlinks=False):
        for name in files:
            p = os.path.join(root, name)
            if not os.path.islink(p):
                try:
                    os.chmod(p, 0o550 if os.stat(p).st_mode & 0o111 else 0o440)
                except OSError:
                    pass
        for name in dirs:
            p = os.path.join(root, name)
            if not os.path.islink(p):
                try:
                    os.chmod(p, 0o550)
                except OSError:
                    pass
    try:
        os.chmod(str(path), 0o550)
    except OSError:
        pass


def ensure_venv(cfg, work, lock_key, manifest):
    """The virtualenv is keyed by the hash of the lock file and shared by every release that uses the same dependencies.

    It is built IN PLACE (never built elsewhere and renamed: console scripts such as gunicorn hard-code the interpreter path in
    their shebang, so a renamed venv would fail at service start with 'bad interpreter'). A blocking flock serialises concurrent
    stages; the '.complete' marker is written last, so a half-built directory is never used."""
    venv = cfg.venvs / lock_key
    cfg.venvs.mkdir(parents=True, exist_ok=True)
    guard = open(str(cfg.state / "venv.lock"), "a+")
    try:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if (venv / ".complete").exists():
            report_progress("stage.venv_reuse")
            return venv
        if venv.exists():
            shutil.rmtree(str(venv))
        python = cfg.get("python") or sys.executable
        report_progress("stage.venv_build")
        C.log("building virtualenv %s from the hashed lock file (offline wheelhouse)" % lock_key)
        cmds = [
            [python, "-m", "venv", str(venv)],
            [str(venv / "bin" / "pip"), "install", "--no-index", "--find-links", str(work / "wheelhouse"), "--require-hashes", "--no-deps",
             "--disable-pip-version-check", "-q", "-r", str(work / "requirements.lock")],
            [str(venv / "bin" / "pip"), "check"],
        ]
        for cmd in cmds:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                shutil.rmtree(str(venv), ignore_errors=True)
                raise Abort(C.EXIT_POLICY, "virtualenv build failed at '%s': %s" % (" ".join(cmd[:3]), C.redact((proc.stderr or proc.stdout).strip()[-600:])))
        (venv / ".complete").write_text(C.utc_stamp() + "\n", encoding="utf-8")
        return venv
    finally:
        guard.close()


# ================================================================================================================== activate
def new_run_id():
    import binascii
    return "%s-%s" % (C.utc_stamp(), binascii.hexlify(os.urandom(4)).decode())


class Runner:
    """One activation or rollback. Keeps the log, the run record and the phase markers."""

    def __init__(self, cfg, st, run_id, action):
        self.cfg, self.st, self.run_id, self.action = cfg, st, run_id, action
        self.started = time.time()
        self.run_dir = st.dir / "runs" / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.tool = Tool(cfg, self.say)

    def say(self, msg):
        C.log(msg)

    def finish(self, code, result, **extra):
        data = dict(extra, run_id=self.run_id, action=self.action, exit_code=code, result=result,
                    seconds=int(time.time() - self.started), finished=C.utc_stamp())
        C.atomic_write_json(self.run_dir / "result.json", data, mode=0o644)
        (self.run_dir / "exit_code").write_text("%d\n" % code, encoding="utf-8")
        self.st.history(event=self.action, **{k: v for k, v in data.items() if k != "action"})
        return code


def write_exit_only(st, run_id, code):
    run_dir = st.dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "exit_code").write_text("%d\n" % code, encoding="utf-8")


def preflight(cfg, st, runner, rel_id, rel_meta, args, *, maintenance=False):
    inc = st.incident()
    if inc:
        raise Abort(C.EXIT_NEEDS_HUMAN, "an unresolved INCIDENT exists (state/INCIDENT). A person must verify the system and run 'resolve'. " + inc.strip()[:300])
    if st.in_progress_file.exists():
        marker = C.read_json(st.in_progress_file, {})
        st.raise_incident("a previous deployment was interrupted", marker=marker)
        raise Abort(C.EXIT_NEEDS_HUMAN, "a previous run died mid-way (%s). INCIDENT written; verify the system, then 'resolve'." % marker)
    min_free = cfg.int("min_free_mb", 500) * 1024 * 1024
    for path in (cfg.base, Path(cfg.get("static_root") or cfg.base)):
        if path.exists():
            usage = shutil.disk_usage(str(path))
            if usage.free < min_free:
                raise Abort(C.EXIT_POLICY, "less than %d MB free on %s" % (min_free // (1024 * 1024), path))
    if cfg.get("jobs_follow_current") != "true":
        raise Abort(C.EXIT_POLICY, "background jobs must use the release-aware wrapper; set jobs_follow_current=true only after configuring all job paths")
    if C.release_has_studio_v4(cfg.releases / rel_id):
        studio_err = C.validate_studio_smoke_host(cfg.get("studio_smoke_host") or "", cfg.get("smoke_host") or "")
        if studio_err:
            raise Abort(C.EXIT_POLICY, studio_err)
    ok, res = runner.tool.app("envcheck", timeout=60)
    if not ok:
        raise Abort(C.EXIT_POLICY, "environment check failed: %s" % res.get("error", res))
    ok, res = runner.tool.app("check", "--release", rel_id, timeout=300)
    if not ok:
        raise Abort(C.EXIT_POLICY, "the new release does not pass 'manage.py check' with the production environment: %s" % res.get("error", ""))
    ok, res = runner.tool.app("healthcheck", "--release", rel_id, "--pre", timeout=120)
    if not ok:
        raise Abort(C.EXIT_POLICY, "pre-flight health check failed (database/Redis/paths): %s" % res.get("failures", res))
    if C.release_has_studio_v4(cfg.releases / rel_id):
        studio_host = (cfg.get("studio_smoke_host") or "").strip()
        public_host = (cfg.get("smoke_host") or "").strip()
        ok, res = runner.tool.app(
            "studio-host-check", "--release", rel_id,
            "--host", public_host, "--studio-host", studio_host,
            timeout=120,
        )
        if not ok:
            raise Abort(
                C.EXIT_POLICY,
                "studio_smoke_host real tenant verification failed before migration/switch: %s"
                % (res.get("error") or res.get("failures") or res),
            )
        cur_id = current_release_id(cfg)
        if cur_id and C.release_has_studio_v4(cfg.releases / cur_id) and not maintenance and runner.tool.service_active():
            ok_live, res_live = runner.tool.app(
                "studio-host-check", "--release", cur_id,
                "--base-url", cfg.get("smoke_base_url") or "http://127.0.0.1:%s" % cfg.get("port"),
                "--host", public_host, "--studio-host", studio_host,
                timeout=120,
            )
            if not ok_live:
                raise Abort(
                    C.EXIT_POLICY,
                    "active Studio V4 read-only route verification failed for studio_smoke_host before migration/switch: %s"
                    % (res_live.get("failures") or res_live.get("error") or res_live),
                )
    if not maintenance and cfg.get('edge_probe_enabled', 'true') == 'true':
        ok, res = runner.tool.app('edge-health', '--release', rel_id, timeout=120)
        if not ok:
            raise Abort(C.EXIT_POLICY, 'existing local Nginx/TLS/static route is unhealthy; do not migrate: %s' % res)
    runner.say("pre-flight OK")


def backup_is_fresh(cfg, st, from_sha=None, to_sha=None, artifact_sha256=None):
    mode = cfg.get("backup_mode", "restic")
    if mode == "laptop":
        if not C.SHA_RE.fullmatch(from_sha or "") or not C.SHA_RE.fullmatch(to_sha or ""):
            return False, "backup receipt requires the actual source and target commits"
        import laptop_receipt
        return laptop_receipt.verify(cfg, C.read_json(st.dir / "laptop-backup.json", {}), from_sha, to_sha)
    if mode != "restic":
        return False, "unknown backup mode"

    record_path = Path(cfg.get("backup_record") or (st.dir / "last_backup.json"))
    backup_state_dir = record_path.parent
    info = C.read_json(record_path, {})
    limit = cfg.int("backup_max_age_minutes", 90)
    require_manifest = cfg.get("backup_require_manifest", "false").lower() in ("1", "true", "yes")
    require_restore = cfg.get("backup_require_restore", "true").lower() in ("1", "true", "yes")
    import backup_evidence
    has_pkgb = require_manifest or backup_evidence.has_package_b_state(backup_state_dir, info)
    if has_pkgb:
        # Once Package B state/policy is active, never fall back to legacy last_backup.json.
        ok, why, binding = backup_evidence.verify_release_evidence(
            backup_state_dir,
            from_sha=from_sha,
            target_sha=to_sha,
            artifact_sha256=artifact_sha256,
            max_age_minutes=limit,
            require_restore=require_restore,
        )
        if ok and binding:
            why = "%s [set=%s manifest=%s source=%s]" % (
                why,
                binding["backup_set_id"],
                binding["manifest_sha256"][:12],
                (binding.get("source_sha") or "none")[:12],
            )
        return ok, why

    if info.get("verified_newer_failed_at") or info.get("verification_failed_at") or record_path.with_name("BACKUP_FAILED").exists() or record_path.with_name("RETENTION_FAILED").exists():
        return False, "backup failure requires investigation"
    if not info.get("verified"):
        return False, "no verified backup recorded"
    try:
        finished = calendar.timegm(time.strptime(info["finished_at"], "%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, ValueError):
        return False, "backup record is unreadable"
    age = (time.time() - finished) / 60.0
    if age < -5:
        return False, "backup timestamp is in the future"
    if age > limit:
        return False, "last verified backup is %d min old (limit %d)" % (age, limit)
    return True, "verified backup %d min old" % age


def plan_migrations(cfg, st, runner, rel_id, rel_meta, args):
    ok, res = runner.tool.app("migrate-plan", "--release", rel_id, timeout=300)
    if not ok:
        raise Abort(C.EXIT_POLICY, "could not compute the migration plan: %s" % res.get("error", res))
    plan = res.get("plan", [])
    report = rel_meta.get("migration_report") or {}
    announced = set(report.get("new_migrations", []))
    # A database that is behind (for example after a skipped release) shows up as migrations the report did not announce.
    unexpected = sorted(set(plan) - announced)
    if unexpected:
        raise Abort(C.EXIT_POLICY, "Django would apply migrations that the reviewed release report does not list: %s" % ", ".join(unexpected[:8]))
    return plan, report


def migration_policy(cfg, st, runner, plan, report, rel_meta, args):
    level = report.get('level', 'REVIEW')
    if level not in ('NONE', 'ADDITIVE'):
        raise Abort(C.EXIT_POLICY, 'online migration level %s is unsafe: a separately reviewed offline migration procedure is required' % level)
    if not plan:
        runner.say("no pending migrations: the database schema is not touched")
        # Legacy installations keep their historical code-only behavior. Once the
        # verified-manifest policy is explicitly enabled, EVERY activation
        # (including code-only and dry-run) must pass the same backup gate.
        strict_manifest = cfg.get("backup_require_manifest", "false").lower() in ("1", "true", "yes")
        if not strict_manifest and (args.dry_run or cfg.get("backup_mode") != "laptop"):
            return
    else:
        runner.say("pending migrations (%d, level %s): %s" % (len(plan), level, ", ".join(plan[:10])))
    current_id = current_release_id(cfg)
    current_meta = C.read_json(cfg.releases / current_id / "release.json", {}) if current_id else {}
    fresh, why = backup_is_fresh(cfg, st, current_meta.get("sha"), rel_meta.get("sha"), artifact_sha256=rel_meta.get("artifact_sha256"))
    if not fresh:
        raise Abort(C.EXIT_POLICY, "a verified, recent backup is required before applying this release: %s" % why)
    runner.say("backup gate: %s" % why)


def verify_release(cfg, runner, rel_id, deadline_seconds):
    """Service active + deploy_healthcheck reports THIS release + version-specific HTTP smoke tests; retried until the deadline."""
    deadline = time.time() + deadline_seconds
    last = "not started"
    while True:
        if runner.tool.service_active():
            ok, res = runner.tool.app("healthcheck", "--release", rel_id, "--post", "--expect-release", rel_id, timeout=120)
            if ok:
                smoke_args = [
                    "smoke", "--release", rel_id, "--base-url", cfg.get("smoke_base_url") or "http://127.0.0.1:%s" % cfg.get("port"),
                    "--host", cfg.get("smoke_host") or "", "--expect-release", rel_id,
                ]
                studio_host = (cfg.get("studio_smoke_host") or "").strip()
                if studio_host:
                    smoke_args += ["--studio-host", studio_host]
                ok2, res2 = runner.tool.app(*smoke_args, timeout=240)
                if ok2:
                    if cfg.get('edge_probe_enabled', 'true') == 'true':
                        edge_ok, edge = runner.tool.app('edge-health', '--release', rel_id, timeout=120)
                        if not edge_ok:
                            last = "edge: %s" % edge
                        else:
                            return True, res2
                    else:
                        return True, res2
                if not ok2:
                    last = "smoke: %s" % (res2.get("failures") or res2.get("error") or res2)
            else:
                last = "healthcheck: %s" % (res.get("failures") or res.get("error") or res)
        else:
            last = "service %s is not active" % cfg.get("service")
        if time.time() >= deadline:
            return False, last
        time.sleep(3)


def switch_to(cfg, st, runner, target_id, previous_id):
    """Atomic symlink flip, static publish, restart. Raises on failure to restart."""
    ok, res = runner.tool.app("publish-static", "--release", target_id, timeout=600)
    if not ok:
        raise Abort(C.EXIT_FAILED_SAFE, "static publish failed: %s" % res.get("error", res))
    if previous_id:
        C.atomic_symlink(os.path.join("releases", previous_id), cfg.previous_link)
    C.atomic_symlink(os.path.join("releases", target_id), cfg.current_link)
    runner.say("current -> %s" % target_id)
    rc, out, err = runner.tool.systemctl("restart")
    if rc != 0:
        raise Abort(C.EXIT_FAILED_SAFE, "restart of %s failed: %s" % (cfg.get("service"), C.redact(err or out)))


def restore_link(cfg, st, runner, restore_id, previous_id):
    """Put ``current`` back on a known release (used by rollback and by failed activations)."""
    C.atomic_symlink(os.path.join("releases", restore_id), cfg.current_link)
    if previous_id:
        C.atomic_symlink(os.path.join("releases", previous_id), cfg.previous_link)
    ok, res = runner.tool.app("publish-static", "--release", restore_id, timeout=600)
    if not ok:
        runner.say("WARNING: could not republish static files of %s: %s" % (restore_id, res.get("error", res)))
    rc, out, err = runner.tool.systemctl("restart")
    return rc == 0


def require_independent_owner_grant(cfg, st, runner, args, operation, release_id):
    import owner_authorization
    try:
        if (getattr(args, "destructive_ack", "") or getattr(args, "skip_backup_check_ack", False)
                or getattr(args, "unsafe_ack", "") or getattr(args, "ignore_incident", False)):
            raise owner_authorization.GrantRefused("override flags are not available to the local worker")
        owner_authorization.verify_and_consume(
            cfg, st, runner.run_id, operation, release_id,
            source_sha=getattr(args, "from_sha", ""), target_sha=getattr(args, "expect_sha", ""),
            ci_run_id=getattr(args, "owner_ci_run", ""), allow_migrations=getattr(args, "allow_migrations", False),
        )
        runner.say("independent owner authorization verified and consumed")
    except (owner_authorization.GrantRefused, OSError, ValueError, TypeError, AttributeError, C.ConfigError) as exc:
        raise Abort(C.EXIT_POLICY, "owner authorization refused: %s" % C.redact(str(exc))) from None


def cmd_activate(cfg, args):
    st = State(cfg)
    st.ensure()
    run_id = args.run_id or new_run_id()
    lock = Lock(st.lock_file)
    if not lock.acquire():
        print(json.dumps({"ok": False, "busy": True, "message": "another deployment is running"}))
        C.log("another deployment holds the lock; nothing was changed")
        write_exit_only(st, run_id, C.EXIT_BUSY)
        return C.EXIT_BUSY
    runner = Runner(cfg, st, run_id, "activate")
    try:
        check_offline_maintenance(cfg)
        rel_meta = read_release(cfg, args.id)
        if (os.environ.get("RASTISI_OPS_LOCAL_OWNER") == "1"
                or rel_meta.get("release_source") == "portable_bundle"):
            require_independent_owner_grant(cfg, st, runner, args, "activate", args.id)
        return do_activate(cfg, st, runner, args)
    except Abort as exc:
        runner.say("STOPPED: %s" % exc.message)
        print(json.dumps({"ok": False, "message": exc.message, "exit": exc.code}))
        return runner.finish(exc.code, "stopped", message=C.redact(exc.message), release=args.id)
    except BaseException as exc:                                  # noqa: BLE001 — any crash must be recorded
        runner.say("INTERNAL ERROR: %s" % exc.__class__.__name__)
        runner.say(C.redact(traceback.format_exc()))
        st.raise_incident("internal error during activation", release=args.id, error=exc.__class__.__name__)
        print(json.dumps({"ok": False, "message": "internal error", "exit": C.EXIT_NEEDS_HUMAN}))
        return runner.finish(C.EXIT_NEEDS_HUMAN, "internal-error", release=args.id)
    finally:
        lock.release()


REVIEW_LELEFI_SCOPE_BASE = "/srv/rastisi"
REVIEW_LELEFI_POLICY = Path("/etc/rastisi/review-lelefi")
REVIEW_LELEFI_FENCE_CLOSED = Path("/etc/rastisi/lelefi-fence/closed.json")
REVIEW_LELEFI_JOURNAL = Path("/var/lib/rastisi-review-lelefi/result.json")
REVIEW_LELEFI_SYSTEMD_DIR = Path("/etc/systemd/system")
REVIEW_LELEFI_UNITS = ("rastisi-rc-20261111.service", "rastisi-inbox-delivery.service")


def _read_regular_json(path):
    try:
        st = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _is_regular_file(path):
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def check_review_campaign(cfg):
    if str(cfg.base) != REVIEW_LELEFI_SCOPE_BASE:
        return
    policy = REVIEW_LELEFI_POLICY
    armed = policy / "armed"
    started = policy / "started"
    cancel_record = policy / "cancelled.json"
    journal = REVIEW_LELEFI_JOURNAL

    # 1. Active campaign arm or live maintenance fence always blocks.
    if armed.exists() or armed.is_symlink():
        raise Abort(C.EXIT_BUSY, "Staged REVIEW maintenance is active; use the approved recovery path")
    if REVIEW_LELEFI_FENCE_CLOSED.exists() or REVIEW_LELEFI_FENCE_CLOSED.is_symlink():
        raise Abort(C.EXIT_BUSY, "Lelefi maintenance fence closed.json is still present")

    # 2. Clean host (no campaign started and no cancellation record) -> allow.
    if not (started.exists() or started.is_symlink() or cancel_record.exists() or cancel_record.is_symlink()):
        return

    # 3. Campaign was started: verify started exists via lstat() ONLY (never open/read it,
    #    because rastisi-review-lelefi.service runs with UMask=0077 and creates started 0600 root:root).
    if not _is_regular_file(started):
        raise Abort(C.EXIT_BUSY, "Inconsistent REVIEW campaign state (missing or invalid started marker)")

    journal_data = _read_regular_json(journal) if (journal.exists() or journal.is_symlink()) else None
    if not isinstance(journal_data, dict):
        raise Abort(C.EXIT_BUSY, "REVIEW campaign journal missing or unreadable; complete approved recovery")

    phase = journal_data.get("phase")

    # 4. Terminal state A: normal reopened campaign (review_campaign.sequence() + reopen()
    #    intentionally retain 98-lelefi-fence.conf drop-ins while removing closed.json & armed).
    if phase == "reopened" and not (cancel_record.exists() or cancel_record.is_symlink()):
        return

    # 5. Terminal state B: explicit durable cancellation commit point.
    #    Requires drop-ins removed, armed/closed absent, committed cancelled.json (0644),
    #    and matching cancelled result.json (0644).
    if cancel_record.exists() or cancel_record.is_symlink():
        for unit in REVIEW_LELEFI_UNITS:
            dropin = REVIEW_LELEFI_SYSTEMD_DIR / ("%s.d" % unit) / "98-lelefi-fence.conf"
            if dropin.exists() or dropin.is_symlink():
                raise Abort(C.EXIT_BUSY, "Lelefi fence drop-in still present; complete approved cancellation")
        cancel_data = _read_regular_json(cancel_record)
        run_id = cancel_data.get("run_id") if isinstance(cancel_data, dict) else None
        release = cancel_data.get("release") if isinstance(cancel_data, dict) else None
        if (
            isinstance(cancel_data, dict)
            and cancel_data.get("commit_state") == "committed"
            and isinstance(run_id, str) and bool(run_id.strip())
            and isinstance(release, str) and bool(release.strip())
            and phase == "cancelled"
            and journal_data.get("run_id") == run_id
            and journal_data.get("release") == release
        ):
            return

    raise Abort(
        C.EXIT_BUSY,
        "Incomplete or inconsistent REVIEW campaign cancellation state (phase=%s); complete approved cancellation before deploying"
        % (phase or "unknown"),
    )

def _safe_manifest_member(base_dir: Path, rel: str):
    """Return a Path strictly inside base_dir, rejecting absolute paths, traversal, and symlinks on ANY component."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        return None
    parts = Path(rel).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None
    probe = base_dir
    try:
        for part in parts:
            probe = probe / part
            if probe.is_symlink():
                return None
        resolved_base = base_dir.resolve()
        resolved_cand = probe.resolve()
        resolved_cand.relative_to(resolved_base)
    except (OSError, ValueError):
        return None
    return probe


def verify_active_release_manifest(
    cur_dir: Path,
    cur_meta: dict,
    *,
    rel_dir: Path | None = None,
    rel_meta: dict | None = None,
    expected_manifest_sha256: str = "",
) -> list[str]:
    """Verify active release integrity against its real release-manifest.json (v12 & v13 compatible).

    - Pins release-manifest.json against expected_manifest_sha256 (from state/active.json or state/status.json)
      and cur_meta['manifest_sha256'] when recorded, preventing simultaneous file + manifest tampering.
    - Rejects symlinks on any parent directory or leaf file under app/ and any manifest member.
    - Walks app/ (excluding legitimate compileall __pycache__ caches) to detect extra files outside the manifest
      or files whose manifest entries were deleted.
    - Skips wheelhouse/* entries intentionally removed during staging after venv creation.
    - When a second staged release with the same SHA is provided (rel_dir != cur_dir), compares deployed
      non-wheelhouse file hashes rather than failing solely on outer tarball artifact_sha256 differences.
    """
    issues: list[str] = [rel for rel in ("release.json", "app/manage.py") if not (cur_dir / rel).is_file()]
    if (cur_dir / "app/apps/storefront_builder/v4_workspace.py").is_file():
        v4_path = cur_dir / "app/docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html"
        if not v4_path.is_file() or v4_path.stat().st_size == 0:
            issues.append("app/docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html")

    manifest_path = cur_dir / "release-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        issues.append("release-manifest.json")
        return issues

    actual_manifest_sha = C.sha256_file(manifest_path)
    pinned_digests = [
        str(d).strip().lower()
        for d in (expected_manifest_sha256, (cur_meta or {}).get("manifest_sha256"))
        if isinstance(d, str) and d.strip()
    ]
    for pinned in pinned_digests:
        if not C.SHA256_RE.fullmatch(pinned) or actual_manifest_sha != pinned:
            issues.append("manifest_digest_mismatch")
            return issues

    cur_manifest = C.read_json(manifest_path, None)
    expected_sha = str((cur_meta or {}).get("sha") or "")
    if (
        not isinstance(cur_manifest, dict)
        or cur_manifest.get("schema") != 1
        or (expected_sha and cur_manifest.get("sha") != expected_sha)
        or not isinstance(cur_manifest.get("files"), dict)
        or not cur_manifest.get("files")
    ):
        issues.append("release-manifest.json")
        return issues

    cur_deployed: dict[str, str] = {}
    for mrel, expected_hash in sorted((cur_manifest.get("files") or {}).items()):
        if isinstance(mrel, str) and (mrel == "wheelhouse" or mrel.startswith("wheelhouse/")):
            continue
        fp = _safe_manifest_member(cur_dir, mrel)
        if fp is None:
            issues.append(f"manifest_invalid_path:{mrel}")
            if len(issues) >= 5:
                return issues
            continue
        if not isinstance(expected_hash, str) or not C.SHA256_RE.fullmatch(expected_hash):
            issues.append(f"manifest_invalid_hash:{mrel}")
            if len(issues) >= 5:
                return issues
            continue
        if not fp.is_file() or C.sha256_file(fp) != expected_hash:
            issues.append(f"manifest_corrupt:{mrel}")
            if len(issues) >= 5:
                return issues
            continue
        cur_deployed[mrel] = expected_hash

    if not cur_deployed:
        issues.append("release-manifest.json:empty_deployed_files")
        return issues

    # Walk app/ to reject symlinks and any unexpected files outside release-manifest.json
    # (allowing only legitimate Python bytecode caches under __pycache__ created by compileall).
    app_dir = cur_dir / "app"
    if app_dir.is_symlink() or not app_dir.is_dir():
        issues.append("app_dir_invalid")
        return issues
    for root, dirs, files in os.walk(str(app_dir), followlinks=False):
        root_p = Path(root)
        keep_dirs: list[str] = []
        for d in sorted(dirs):
            dp = root_p / d
            rel_d = dp.relative_to(cur_dir).as_posix()
            if dp.is_symlink():
                issues.append(f"unexpected_app_symlink:{rel_d}")
                if len(issues) >= 5:
                    return issues
                continue
            if d == "__pycache__":
                for entry in sorted(dp.iterdir(), key=lambda p: p.name):
                    rel_e = entry.relative_to(cur_dir).as_posix()
                    if entry.is_symlink():
                        issues.append(f"unexpected_app_symlink:{rel_e}")
                    elif not entry.is_file() or not entry.name.endswith(".pyc"):
                        issues.append(f"unexpected_app_file:{rel_e}")
                    if len(issues) >= 5:
                        return issues
                continue
            keep_dirs.append(d)
        dirs[:] = keep_dirs
        for fname in sorted(files):
            fp = root_p / fname
            rel_f = fp.relative_to(cur_dir).as_posix()
            if fp.is_symlink():
                issues.append(f"unexpected_app_symlink:{rel_f}")
                if len(issues) >= 5:
                    return issues
                continue
            if rel_f not in cur_deployed:
                issues.append(f"unexpected_app_file:{rel_f}")
                if len(issues) >= 5:
                    return issues

    if rel_dir is not None and rel_dir.resolve() != cur_dir.resolve():
        rel_manifest_path = rel_dir / "release-manifest.json"
        rel_manifest = C.read_json(rel_manifest_path, None) if (rel_manifest_path.is_file() and not rel_manifest_path.is_symlink()) else None
        rel_sha = str((rel_meta or {}).get("sha") or expected_sha)
        if (
            not isinstance(rel_manifest, dict)
            or rel_manifest.get("schema") != 1
            or (rel_sha and rel_manifest.get("sha") != rel_sha)
            or not isinstance(rel_manifest.get("files"), dict)
            or not rel_manifest.get("files")
        ):
            issues.append("staged_release-manifest.json")
            return issues
        rel_deployed = {
            k: v
            for k, v in (rel_manifest.get("files") or {}).items()
            if isinstance(k, str) and not (k == "wheelhouse" or k.startswith("wheelhouse/"))
        }
        if rel_deployed != cur_deployed:
            all_keys = sorted(set(cur_deployed) | set(rel_deployed))
            for k in all_keys:
                if cur_deployed.get(k) != rel_deployed.get(k):
                    issues.append(f"manifest_content_mismatch:{k}")
                    if len(issues) >= 5:
                        break
    return issues


def do_activate(cfg, st, runner, args):
    check_review_campaign(cfg)
    try:
        release_source_cfg = C.resolve_release_source(cfg)
    except C.ConfigError as exc:
        raise Abort(C.EXIT_POLICY, str(exc))
    rel_id = args.id
    rel_meta = read_release(cfg, rel_id)
    if release_source_cfg == "github_live" and rel_meta.get("release_source") == "portable_bundle":
        raise Abort(C.EXIT_POLICY, "portable activation is disabled by github_live host policy")
    if release_source_cfg == "portable_bundle" or rel_meta.get("release_source") == "portable_bundle":
        rel_dir_chk = cfg.releases / rel_id
        if (
            rel_meta.get("release_source") != "portable_bundle"
            or (rel_dir_chk / "portable-bundle.zip").is_symlink()
            or not (rel_dir_chk / "portable-bundle.zip").is_file()
            or (rel_dir_chk / "portable-receipt" / "final-receipt.json").is_symlink()
            or not (rel_dir_chk / "portable-receipt" / "final-receipt.json").is_file()
            or (rel_dir_chk / "portable-receipt" / "final-receipt.sig").is_symlink()
            or not (rel_dir_chk / "portable-receipt" / "final-receipt.sig").is_file()
        ):
            raise Abort(
                C.EXIT_POLICY,
                "portable_bundle mode refuses activating non-portable or unverified release %s" % rel_id,
            )
    if args.expect_sha and rel_meta.get("sha") != args.expect_sha:
        raise Abort(C.EXIT_POLICY, "release %s is commit %s, not the approved %s" % (rel_id, rel_meta.get("sha", "")[:12], args.expect_sha[:12]))
    cur_id = current_release_id(cfg)
    cur_meta = C.read_json(cfg.releases / cur_id / "release.json", {}) if cur_id else {}
    runner.say("activate %s (commit %s); running now: %s" % (rel_id, rel_meta["sha"][:12], cur_id or "nothing"))
    if args.from_sha and cur_meta.get("sha") != args.from_sha:
        raise Abort(C.EXIT_POLICY, "the plan was made against commit %s but %s is running; re-plan" % (args.from_sha[:12], (cur_meta.get("sha") or "none")[:12]))
    if st.in_progress_file.exists() and not st.incident():
        st.raise_incident("interrupted deployment; database state unknown", marker=C.read_json(st.in_progress_file, {}))
    if st.incident() or st.in_progress_file.exists():
        raise Abort(C.EXIT_NEEDS_HUMAN, "unresolved incident or interrupted deployment; verify database before continuing")
    if cur_id == rel_id or (cur_id and cur_meta.get("sha") and cur_meta.get("sha") == rel_meta.get("sha")):
        cur_dir = cfg.releases / cur_id
        rel_dir = cfg.releases / rel_id
        active_state = st.active() if hasattr(st, "active") else {}
        status_entry = (st.statuses() if hasattr(st, "statuses") else {}).get(cur_id, {})
        pinned_manifest_sha = str(
            (active_state.get("manifest_sha256") if active_state.get("current") == cur_id else "")
            or status_entry.get("manifest_sha256")
            or ""
        )
        missing_active = verify_active_release_manifest(
            cur_dir,
            cur_meta,
            rel_dir=(rel_dir if cur_id != rel_id else None),
            rel_meta=(rel_meta if cur_id != rel_id else None),
            expected_manifest_sha256=pinned_manifest_sha,
        )
        if missing_active:
            raise Abort(
                C.EXIT_NEEDS_HUMAN,
                "active release %s has identical SHA (%s) but release/manifest integrity failed (%s); explicit owner-approved repair is required"
                % (cur_id, rel_meta["sha"][:12], ", ".join(missing_active)),
            )
        # Run read-only preflight (disk, envcheck, manage.py check, DB/Redis pre-healthcheck, edge-health)
        # before treating same-SHA activation as a verified no-op.
        report_progress("activate.preflight")
        preflight(cfg, st, runner, rel_id, rel_meta, args)
        report_progress("activate.verify")
        runner.say("active release already serves commit %s; verifying without restart" % rel_meta["sha"][:12])
        ok, why = verify_release(cfg, runner, cur_id, cfg.int("health_timeout", 90))
        if not ok:
            raise Abort(
                C.EXIT_NEEDS_HUMAN,
                "active release %s has identical SHA (%s) but failed health verification (%s); explicit owner-approved repair is required"
                % (cur_id, rel_meta["sha"][:12], why),
            )
        result_label = "already-active" if cur_id == rel_id else "already-active-same-sha"
        print(json.dumps({"ok": True, "release": cur_id, "restarted": False, "result": result_label}))
        return runner.finish(C.EXIT_OK, result_label, release=cur_id, sha=rel_meta["sha"], restarted=False)

    timings = {}
    t0 = time.time()
    report_progress("activate.preflight")
    preflight(cfg, st, runner, rel_id, rel_meta, args)
    timings["preflight_seconds"] = round(time.time() - t0, 2)
    t1 = time.time()
    report_progress("activate.policy")
    plan, report = plan_migrations(cfg, st, runner, rel_id, rel_meta, args)
    migration_policy(cfg, st, runner, plan, report, rel_meta, args)
    timings["backup_and_policy_seconds"] = round(time.time() - t1, 2)

    if args.dry_run:
        runner.say("dry run: stopping before any change")
        print(json.dumps({"ok": True, "dry_run": True, "plan": plan, "level": report.get("level", "NONE")}))
        return runner.finish(C.EXIT_OK, "dry-run", release=rel_id, plan=plan)

    st.mark_in_progress(runner.run_id, rel_id, "migrate" if plan else "switch")
    applied = []
    if plan:
        report_progress("activate.migrate")
        runner.say("applying %d migration(s)" % len(plan))
        ok, res = runner.tool.app("migrate", "--release", rel_id, timeout=cfg.int("migrate_timeout", 1800) + 60)
        if not ok:
            ok2, after = runner.tool.app("migrate-plan", "--release", rel_id, timeout=300)
            remaining = after.get("plan", plan) if ok2 else plan
            applied = [m for m in plan if m not in remaining]
            runner.say("migration FAILED: %s" % res.get("error", res))
            # A recorder row is not evidence of transaction rollback: non-atomic
            # SQL and a timed-out descendant can have changed data already.
            st.raise_incident("migration failed; database state is unknown", applied=applied, release=rel_id)
            st.set_status(rel_id, "failed", why="migration failed; operator verification required")
            raise Abort(C.EXIT_NEEDS_HUMAN, "migration failed; in_progress retained. Verify database and terminate surviving migration processes before resolve")
        applied = list(plan)
    rollback_safe = report.get("level") in ("NONE", "ADDITIVE")

    report_progress("activate.switch")
    st.mark_in_progress(runner.run_id, rel_id, "switch")
    t_switch = time.time()
    try:
        switch_to(cfg, st, runner, rel_id, cur_id)
    except Abort as exc:
        return handle_failure(cfg, st, runner, rel_id, cur_id, rollback_safe, applied, exc.message)
    timings["switch_restart_seconds"] = round(time.time() - t_switch, 2)
    report_progress("activate.verify")
    st.mark_in_progress(runner.run_id, rel_id, "verify")
    t_verify = time.time()
    ok, why = verify_release(cfg, runner, rel_id, cfg.int("health_timeout", 90))
    timings["verify_seconds"] = round(time.time() - t_verify, 2)
    timings["switch_and_verify_seconds"] = round(timings["switch_restart_seconds"] + timings["verify_seconds"], 2)
    if not ok:
        return handle_failure(cfg, st, runner, rel_id, cur_id, rollback_safe, applied, why)

    st.set_status(rel_id, "active", sha=rel_meta["sha"])
    if cur_id:
        st.set_status(cur_id, "superseded", sha=cur_meta.get("sha", ""))
    st.set_active(current=rel_id, previous=cur_id, sha=rel_meta["sha"], activated_at=C.utc_stamp(), migrations_applied=applied,
                  rollback_safe_to_previous=bool(cur_id) and rollback_safe, run_id=runner.run_id,
                  manifest_sha256=rel_meta.get("manifest_sha256", ""))
    st.clear_in_progress()
    prune_releases(cfg, st, runner)
    runner.say("DONE: %s is serving and verified" % rel_id)
    print(json.dumps({"ok": True, "release": rel_id, "migrations_applied": applied}))
    return runner.finish(C.EXIT_OK, "activated", release=rel_id, sha=rel_meta["sha"], previous=cur_id, migrations_applied=applied, timings=timings)


def handle_failure(cfg, st, runner, rel_id, cur_id, rollback_safe, applied, why):
    runner.say("FAILED after switching: %s" % why)
    st.set_status(rel_id, "failed", why=C.redact(str(why))[:300])
    if not cur_id:
        st.raise_incident("first release failed verification and there is nothing to roll back to", release=rel_id, why=str(why))
        st.clear_in_progress()
        print(json.dumps({"ok": False, "message": "failed; no previous release"}))
        return runner.finish(C.EXIT_NEEDS_HUMAN, "failed-no-previous", release=rel_id, why=C.redact(str(why)))
    if not rollback_safe:
        st.raise_incident("verification failed and an automatic rollback is NOT safe", release=rel_id, migrations_applied=applied,
                          previous=cur_id, why=str(why))
        st.clear_in_progress()
        runner.say("automatic rollback is NOT safe (migrations %s were applied). Nothing further was changed. See state/INCIDENT." % applied)
        print(json.dumps({"ok": False, "message": "failed; rollback unsafe; manual intervention", "exit": C.EXIT_NEEDS_HUMAN}))
        return runner.finish(C.EXIT_NEEDS_HUMAN, "failed-rollback-unsafe", release=rel_id, previous=cur_id,
                             migrations_applied=applied, why=C.redact(str(why)))
    if C.release_has_live_hero_content_set(cfg.releases / rel_id) and not C.release_has_live_hero_content_set(cfg.releases / cur_id):
        st.raise_incident(
            "verification failed and automatic rollback is blocked by irreversible live-hero HeroSlideContentSet barrier",
            release=rel_id, previous=cur_id, why=str(why),
        )
        st.clear_in_progress()
        runner.say("automatic rollback to pre-live-hero release %s is blocked by irreversible HeroSlideContentSet schema. See state/INCIDENT." % cur_id)
        print(json.dumps({"ok": False, "message": "failed; automatic rollback blocked by irreversible live-hero schema", "exit": C.EXIT_NEEDS_HUMAN}))
        return runner.finish(C.EXIT_NEEDS_HUMAN, "failed-rollback-live-hero-blocked", release=rel_id, previous=cur_id, why=C.redact(str(why)))
    if C.release_has_responsive_media(cfg.releases / rel_id) and not C.release_has_responsive_media(cfg.releases / cur_id):
        ok_rm, res_rm = runner.tool.app("responsive-media-rollback-check", "--release", rel_id, timeout=120)
        if not ok_rm:
            st.raise_incident(
                "verification failed and automatic rollback is blocked by mobile_only responsive media records",
                release=rel_id, previous=cur_id, why=str(why),
                detail=str(res_rm.get("error") or res_rm),
            )
            st.clear_in_progress()
            runner.say("automatic rollback to pre-unification release %s is blocked by mobile_only responsive media records. See state/INCIDENT." % cur_id)
            print(json.dumps({"ok": False, "message": "failed; automatic rollback blocked by mobile_only responsive media", "exit": C.EXIT_NEEDS_HUMAN}))
            return runner.finish(C.EXIT_NEEDS_HUMAN, "failed-rollback-rm-blocked", release=rel_id, previous=cur_id, why=C.redact(str(why)))
    report_progress("activate.recover")
    runner.say("rolling back to %s (no migration or only additive ones were applied)" % cur_id)
    restored = restore_link(cfg, st, runner, cur_id, st.active().get("previous"))
    ok, why2 = verify_release(cfg, runner, cur_id, cfg.int("health_timeout", 90)) if restored else (False, "restart failed")
    if ok:
        st.set_status(cur_id, "active")
        st.clear_in_progress()
        print(json.dumps({"ok": False, "rolled_back": True, "release": cur_id}))
        return runner.finish(C.EXIT_FAILED_SAFE, "rolled-back", release=rel_id, restored=cur_id, why=C.redact(str(why)))
    st.raise_incident("rollback target failed verification", release=rel_id, restored=cur_id, why=str(why2))
    st.clear_in_progress()
    print(json.dumps({"ok": False, "message": "rollback target unhealthy"}))
    return runner.finish(C.EXIT_NEEDS_HUMAN, "rollback-failed", release=rel_id, restored=cur_id, why=C.redact(str(why2)))


# ================================================================================================================== rollback
def cmd_rollback(cfg, args):
    st = State(cfg)
    st.ensure()
    run_id = args.run_id or new_run_id()
    lock = Lock(st.lock_file)
    if not lock.acquire():
        print(json.dumps({"ok": False, "busy": True}))
        write_exit_only(st, run_id, C.EXIT_BUSY)
        return C.EXIT_BUSY
    runner = Runner(cfg, st, run_id, "rollback")
    try:
        check_offline_maintenance(cfg)
        check_review_campaign(cfg)
        if st.in_progress_file.exists():
            st.raise_incident("rollback refused: interrupted deployment; database state unknown",
                              marker=C.read_json(st.in_progress_file, {}))
            raise Abort(C.EXIT_NEEDS_HUMAN, "in_progress exists: verify database and running processes, then resolve before rollback")
        cur_id = current_release_id(cfg)
        active = st.active()
        if active.get("current") != cur_id:
            st.raise_incident("rollback refused: current link and active record disagree")
            raise Abort(C.EXIT_NEEDS_HUMAN, "database compatibility is unknown: current link and active record disagree")
        target = args.to if args.to and args.to != "previous" else (st.active().get("previous") or previous_release_id(cfg))
        if os.environ.get("RASTISI_OPS_LOCAL_OWNER") == "1":
            if args.to != target:
                raise Abort(C.EXIT_POLICY, "local rollback requires an explicit target release id")
            require_independent_owner_grant(cfg, st, runner, args, "rollback", target)
        if not target:
            raise Abort(C.EXIT_POLICY, "there is no previous release to roll back to")
        read_release(cfg, target)
        if target == cur_id:
            raise Abort(C.EXIT_POLICY, "%s is already the active release" % target)
        inc = st.incident()
        if inc and not args.ignore_incident:
            raise Abort(C.EXIT_NEEDS_HUMAN, "an INCIDENT is open; a person must decide (use --ignore-incident only after checking the database)")
        active = st.active()
        if cur_id:
            migration_level = (read_release(cfg, cur_id).get("migration_report") or {}).get("level")
            if migration_level in ("REVIEW", "DESTRUCTIVE"):
                raise Abort(C.EXIT_POLICY, "code-only rollback from a %s release requires separately verified recovery" % migration_level)
        safe = bool(active.get("rollback_safe_to_previous")) if target == active.get("previous") else False
        if not safe and args.unsafe_ack != UNSAFE_ROLLBACK_PHRASE:
            raise Abort(C.EXIT_POLICY, "rolling back to %s is not known to be database-compatible (migrations applied by the current release: %s). "
                        "Verify, then pass --unsafe-ack %s" % (target, active.get("migrations_applied"), UNSAFE_ROLLBACK_PHRASE))
        if C.release_has_studio_v4(cfg.releases / target):
            studio_host = (cfg.get("studio_smoke_host") or "").strip()
            public_host = (cfg.get("smoke_host") or "").strip()
            studio_err = C.validate_studio_smoke_host(studio_host, public_host)
            if studio_err:
                raise Abort(C.EXIT_POLICY, studio_err)
            ok_sh, res_sh = runner.tool.app(
                "studio-host-check", "--release", target,
                "--host", public_host, "--studio-host", studio_host,
                timeout=120,
            )
            if not ok_sh:
                raise Abort(
                    C.EXIT_POLICY,
                    "studio_smoke_host real tenant verification failed before rollback switch: %s"
                    % (res_sh.get("error") or res_sh.get("failures") or res_sh),
                )
        live_hero_downgrade = bool(
            cur_id
            and C.release_has_live_hero_content_set(cfg.releases / cur_id)
            and not C.release_has_live_hero_content_set(cfg.releases / target)
        )
        if live_hero_downgrade:
            raise Abort(
                C.EXIT_POLICY,
                "live-hero rollback barrier blocked code-only rollback from %s to pre-live-hero release %s "
                "(irreversible HeroSlideContentSet schema requires verified DB backup recovery)" % (cur_id, target),
            )
        rm_downgrade = bool(
            cur_id
            and C.release_has_responsive_media(cfg.releases / cur_id)
            and not C.release_has_responsive_media(cfg.releases / target)
        )
        if rm_downgrade:
            ok_rm, res_rm = runner.tool.app(
                "responsive-media-rollback-check", "--release", cur_id, timeout=120,
            )
            if not ok_rm:
                raise Abort(
                    C.EXIT_POLICY,
                    "responsive media rollback guard blocked rollback from %s to pre-unification release %s: %s"
                    % (cur_id, target, res_rm.get("error") or res_rm),
                )
        runner.say("rollback %s -> %s" % (cur_id, target))
        report_progress("rollback.switch")
        st.mark_in_progress(run_id, target, "rollback")
        ok = restore_link(cfg, st, runner, target, cur_id)
        if ok:
            report_progress("rollback.verify")
            ok, why = verify_release(cfg, runner, target, cfg.int("health_timeout", 90))
        else:
            why = "restart failed"
        if not ok:
            st.raise_incident("rollback target failed verification", target=target, why=str(why))
            st.clear_in_progress()
            print(json.dumps({"ok": False, "message": "rollback target unhealthy"}))
            return runner.finish(C.EXIT_NEEDS_HUMAN, "rollback-failed", target=target, why=C.redact(str(why)))
        if rm_downgrade:
            # Post-switch TOCTOU guard: verify no concurrent mobile_only write occurred before restart cutover
            ok_rm_post, res_rm_post = runner.tool.app(
                "responsive-media-rollback-check", "--release", cur_id, timeout=120,
            )
            if not ok_rm_post:
                # CLOSE-01 conservative fail-closed recovery: immediately restore compatible cur_id release
                runner.say("post-switch responsive media check failed; restoring compatible release %s" % cur_id)
                orig_prev = active.get("previous") or target
                reverted = restore_link(cfg, st, runner, cur_id, orig_prev)
                ok_rev, why_rev = (
                    verify_release(cfg, runner, cur_id, cfg.int("health_timeout", 90))
                    if reverted else (False, "restart failed")
                )
                if ok_rev:
                    st.set_status(cur_id, "active")
                    st.raise_incident(
                        "concurrent mobile_only responsive media write detected during rollback window; restored compatible release",
                        target=target, from_release=cur_id, restored=cur_id,
                        detail=str(res_rm_post.get("error") or res_rm_post),
                    )
                    st.clear_in_progress()
                    print(json.dumps({
                        "ok": False,
                        "restored": cur_id,
                        "message": "concurrent mobile_only media write detected during rollback; compatible release restored",
                    }))
                    return runner.finish(
                        C.EXIT_NEEDS_HUMAN, "rollback-rm-concurrent-write-restored",
                        target=target, restored=cur_id,
                    )
                st.raise_incident(
                    "concurrent mobile_only responsive media write detected during rollback AND failed to restore compatible release",
                    target=target, from_release=cur_id, restore_error=str(why_rev),
                    detail=str(res_rm_post.get("error") or res_rm_post),
                )
                st.clear_in_progress()
                print(json.dumps({
                    "ok": False,
                    "restored": None,
                    "message": "concurrent mobile_only media write detected during rollback; restore of compatible release failed",
                }))
                return runner.finish(
                    C.EXIT_NEEDS_HUMAN, "rollback-rm-concurrent-write-restore-failed",
                    target=target, from_release=cur_id, why=C.redact(str(why_rev)),
                )
        st.set_status(target, "active")
        if cur_id:
            st.set_status(cur_id, "rolled-back")
        target_meta = read_release(cfg, target)
        st.set_active(current=target, previous=cur_id, sha=target_meta.get("sha", ""), activated_at=C.utc_stamp(),
                      migrations_applied=[], rollback_safe_to_previous=False, run_id=run_id, via="rollback",
                      manifest_sha256=target_meta.get("manifest_sha256", ""))
        st.clear_in_progress()
        print(json.dumps({"ok": True, "release": target}))
        return runner.finish(C.EXIT_OK, "rolled-back", target=target, from_release=cur_id)
    except Abort as exc:
        runner.say("STOPPED: %s" % exc.message)
        print(json.dumps({"ok": False, "message": exc.message}))
        return runner.finish(exc.code, "stopped", message=C.redact(exc.message))
    finally:
        lock.release()


# ================================================================================================= status / list / prune / misc
def collect_status(cfg):
    st = State(cfg)
    statuses = st.statuses()
    cur, prev = current_release_id(cfg), previous_release_id(cfg)
    releases = []
    if cfg.releases.is_dir():
        for p in sorted(cfg.releases.iterdir()):
            if p.name.startswith(".") or not C.RELEASE_ID_RE.match(p.name):
                continue
            meta = C.read_json(p / "release.json", {})
            releases.append({"id": p.name, "sha": meta.get("sha", ""), "status": statuses.get(p.name, {}).get("status", "unknown"),
                             "migration_level": (meta.get("migration_report") or {}).get("level", "?")})
    lock = Lock(st.lock_file)
    busy = not lock.acquire() if st.dir.exists() else False
    if not busy:
        lock.release()
    return {
        "current": cur, "previous": prev, "current_sha": (C.read_json(cfg.releases / cur / "release.json", {}) if cur else {}).get("sha", ""),
        "active": st.active(), "incident": st.incident(), "busy": busy, "in_progress": C.read_json(st.in_progress_file, None),
        "releases": releases,
    }


def cmd_status(cfg, args):
    print(json.dumps(collect_status(cfg), indent=2, sort_keys=True))
    return C.EXIT_OK


def prune_releases(cfg, st, runner):
    keep = cfg.int("keep_releases", 5)
    cur, prev = current_release_id(cfg), previous_release_id(cfg)
    protected = {cur, prev, st.active().get("current"), st.active().get("previous")}
    dirs = sorted([p for p in cfg.releases.iterdir() if C.RELEASE_ID_RE.match(p.name)], key=lambda p: p.name, reverse=True)
    kept = 0
    for p in dirs:
        if p.name in protected or p.name.startswith("legacy-"):
            kept += 1
            continue
        kept += 1
        if kept > keep:
            runner.say("pruning old release %s" % p.name)
            for root, dd, ff in os.walk(str(p)):
                try:
                    os.chmod(root, 0o750)
                except OSError:
                    pass
            shutil.rmtree(str(p), ignore_errors=True)
    used = set()
    for p in cfg.releases.iterdir():
        v = p / "venv"
        if v.is_symlink():
            used.add(os.path.basename(os.readlink(str(v))))
    if cfg.venvs.is_dir():
        for v in cfg.venvs.iterdir():
            if v.name not in used and not v.name.startswith("."):
                runner.say("removing unused virtualenv %s" % v.name)
                shutil.rmtree(str(v), ignore_errors=True)


def cmd_prune(cfg, args):
    st = State(cfg)
    st.ensure()
    lock = Lock(st.lock_file)
    if not lock.acquire():
        return C.EXIT_BUSY
    try:
        check_offline_maintenance(cfg)
        prune_releases(cfg, st, Runner(cfg, st, new_run_id(), "prune"))
    finally:
        lock.release()
    return C.EXIT_OK


def cmd_resolve(cfg, args):
    st = State(cfg)
    if not args.note or len(args.note) < 10:
        raise Abort(C.EXIT_POLICY, "--note must describe what was checked (at least 10 characters)")
    lock = Lock(st.lock_file)
    if not lock.acquire():
        return C.EXIT_BUSY
    try:
        check_offline_maintenance(cfg)
        inc = st.incident()
        st.history(event="incident-resolved", note=args.note, incident=(inc or "")[:300])
        for f in (st.incident_file, st.in_progress_file):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
    finally:
        lock.release()
    C.log("incident cleared")
    return C.EXIT_OK


def cmd_list(cfg, args):
    for r in collect_status(cfg)["releases"]:
        print("%s  %s  %-10s migrations=%s" % (r["id"], r["sha"][:12], r["status"], r["migration_level"]))
    return C.EXIT_OK


def cmd_check_config(cfg, args):
    problems = []
    for key in ("base_dir", "app_user", "service", "env_file", "port", "app_runner", "systemctl"):
        if not cfg.get(key):
            problems.append("missing %s" % key)
    if cfg.get("app_runner") and "sudo" in cfg.get("app_runner") and "root" in (cfg.get("app_runner") or "").split():
        problems.append("app_runner must not run as root")
    if os.geteuid() == 0 and not os.environ.get("RASTISI_ALLOW_ROOT_FOR_TESTS"):
        problems.append("the release tool must not run as root")
    cur_id = current_release_id(cfg)
    if cfg.get("studio_smoke_host") or (cur_id and C.release_has_studio_v4(cfg.releases / cur_id)):
        studio_err = C.validate_studio_smoke_host(cfg.get("studio_smoke_host") or "", cfg.get("smoke_host") or "")
        if studio_err:
            problems.append(studio_err)
    if problems:
        for p in problems:
            print("PROBLEM:", p)
        return C.EXIT_POLICY
    print("configuration OK")
    return C.EXIT_OK


def cmd_cutover(cfg, args):
    """One-time registration of the CURRENT, already running deployment as release 'legacy-<sha12>' (nothing is moved or restarted)."""
    st = State(cfg)
    legacy_app, legacy_venv = Path(args.legacy_app), Path(args.legacy_venv)
    rid = "legacy-%s" % args.sha[:12]
    plan = [
        "create %s/{releases,venvs,staging,state}" % cfg.base,
        "register %s as %s/%s/app (symlink, the directory is NOT moved or modified)" % (legacy_app, cfg.releases, rid),
        "link its virtualenv %s as %s/%s/venv" % (legacy_venv, cfg.releases, rid),
        "point %s -> releases/%s" % (cfg.current_link, rid),
        "write state/active.json (rollback target for the first new release = this legacy release)",
        "NOT done here: switch the systemd unit to %s/current/venv/bin/gunicorn and WorkingDirectory=%s/current/app (owner step)" % (cfg.base, cfg.base),
    ]
    if not C.SHA_RE.match(args.sha):
        raise Abort(C.EXIT_POLICY, "--sha must be the 40-hex commit currently running")
    if not legacy_app.is_dir() or not (legacy_app / "manage.py").is_file():
        raise Abort(C.EXIT_POLICY, "%s has no manage.py" % legacy_app)
    if not (legacy_venv / "bin" / "python").exists():
        raise Abort(C.EXIT_POLICY, "%s is not a virtualenv" % legacy_venv)
    if cfg.current_link.exists() or cfg.current_link.is_symlink():
        raise Abort(C.EXIT_POLICY, "%s already exists: cutover was already done" % cfg.current_link)
    for line in plan:
        print(("PLAN  " if not args.apply else "DO    ") + line)
    if not args.apply:
        print("dry run: pass --apply to execute")
        return C.EXIT_OK
    st.ensure()
    rdir = cfg.releases / rid
    rdir.mkdir()
    (rdir / "app").symlink_to(str(legacy_app))
    (rdir / "venv").symlink_to(str(legacy_venv))
    C.atomic_write_json(rdir / "release.json", {"id": rid, "sha": args.sha, "kind": "legacy", "staged_at": C.utc_stamp(),
                                                "migration_report": {"level": "NONE", "new_migrations": []}}, mode=0o644)
    C.atomic_symlink(os.path.join("releases", rid), cfg.current_link)
    st.set_status(rid, "active", sha=args.sha)
    st.set_active(current=rid, previous=None, sha=args.sha, activated_at=C.utc_stamp(), migrations_applied=[], rollback_safe_to_previous=False, via="cutover")
    st.history(event="cutover", release=rid, sha=args.sha)
    print("registered %s" % rid)
    return C.EXIT_OK


# ====================================================================================================================== CLI
def build_parser():
    ap = argparse.ArgumentParser(prog="rastisi_release", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("stage")
    p.add_argument("--artifact", default="")
    p.add_argument("--sha", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--portable-bundle", default="")
    p.add_argument("--actor", default="")
    p.add_argument("--run-id", default="")
    p = sub.add_parser("activate")
    p.add_argument("--id", required=True)
    p.add_argument("--expect-sha", default="")
    p.add_argument("--from-sha", default="")
    p.add_argument("--allow-migrations", action="store_true")
    p.add_argument("--destructive-ack", default="")
    p.add_argument("--skip-backup-check-ack", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--owner-ci-run", default="", help=argparse.SUPPRESS)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--run-id", default="")
    p = sub.add_parser("offline-activate", help="local operator only: activate an approved REVIEW release under maintenance")
    p.add_argument("--run-id", required=True)
    p = sub.add_parser("rollback")
    p.add_argument("--to", default="previous")
    p.add_argument("--unsafe-ack", default="")
    p.add_argument("--ignore-incident", action="store_true")
    p.add_argument("--run-id", default="")
    for name in ("status", "list", "prune", "check-config"):
        sub.add_parser(name)
    p = sub.add_parser("resolve")
    p.add_argument("--note", required=True)
    p = sub.add_parser("cutover")
    p.add_argument("--legacy-app", required=True)
    p.add_argument("--legacy-venv", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--apply", action="store_true")
    return ap


def cmd_offline_activate(cfg, args):
    import offline_release
    return offline_release.activate(cfg, args.run_id, sys.modules[__name__])


HANDLERS = {
    "offline-activate": cmd_offline_activate,
    "stage": cmd_stage, "activate": cmd_activate, "rollback": cmd_rollback, "status": cmd_status, "list": cmd_list,
    "prune": cmd_prune, "resolve": cmd_resolve, "cutover": cmd_cutover, "check-config": cmd_check_config,
}


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        cfg = C.Config()
        return HANDLERS[args.cmd](cfg, args)
    except C.ConfigError as exc:
        sys.stderr.write("configuration error: %s\n" % exc)
        return C.EXIT_POLICY
    except Abort as exc:
        sys.stderr.write("%s\n" % C.redact(exc.message))
        print(json.dumps({"ok": False, "message": C.redact(exc.message)}))
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
