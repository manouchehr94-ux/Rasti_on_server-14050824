#!/usr/bin/env python3
"""Build a cloud-candidate record, or download a completed exact offline candidate.

Standalone operator helper; never installs, stages, migrates, grants authorization
or deploys. Only a read-only Actions/Contents token is needed on the host.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

WORKFLOW = "Offline cloud candidate"
WORKFLOW_PATH = ".github/workflows/offline-cloud-candidate.yml"
BUILD_JOB = "Build and verify offline package"
REQUIRED_JOBS = (
    BUILD_JOB,
    "Tests for exactly this commit / CI Policy Gate",
    "Tests for exactly this commit / One production dependency lock for every job",
    "Tests for exactly this commit / Migrations (classification, upgrade path from production, N-1 code on N schema)",
    "Tests for exactly this commit / Release system rehearsal (real app, Gunicorn, PostgreSQL, Redis, restic)",
)
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
REPO = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
MAX_JSON = 8 * 1024**2
MAX_ARTIFACT = 450 * 1024**2
BLOCK = 1024**2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def object_json(raw):
    obj = json.loads(raw)
    require(isinstance(obj, dict), "expected a JSON object")
    return obj


def read_json(path):
    with path.open("rb") as f:
        raw = f.read(MAX_JSON + 1)
    require(len(raw) <= MAX_JSON, "JSON exceeds size limit")
    return object_json(raw)


def manifest_identity(archive):
    # No extraction of application files. The normal stage gate performs the
    # full archive/manifest safety checks again before any installation.
    with tarfile.open(archive, "r:gz") as tar:
        matches = [m for m in tar if m.name == "release-manifest.json"]
        require(len(matches) == 1 and matches[0].isfile()
                and matches[0].size <= MAX_JSON, "invalid manifest member")
        with tar.extractfile(matches[0]) as f:
            raw = f.read(MAX_JSON + 1)
    require(len(raw) <= MAX_JSON, "manifest exceeds size limit")
    m = object_json(raw)
    report = m["migration_report"]
    require(m["schema"] == 1 and m["platform"] == "linux_x86_64"
            and m["python"] == "3.12", "unexpected package runtime")
    require(report["level"] in ("REVIEW", "DESTRUCTIVE")
            and report["rollback_safe"] is False
            and report["from_sha"] == m["from_sha"]
            and report["to_sha"] == m["sha"], "not an exact offline migration report")
    return {
        "sha": m["sha"], "from_sha": m["from_sha"], "tree_sha": m["tree_sha"],
        "lock_sha256": m["lock_sha256"], "migration_level": report["level"],
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
    }


def create_record(archive, evidence, env):
    identity = manifest_identity(archive)
    require(all(identity[k] == evidence[k] for k in (
        "sha", "from_sha", "tree_sha", "lock_sha256", "migration_level")),
        "manifest differs from exact CI verification")
    require(identity["sha"] == env["GITHUB_SHA"] and env["GITHUB_REF"] == "refs/heads/main",
            "record must describe the dispatch commit on main")
    require(archive.name == f"rastisi-{identity['sha'][:12]}.tar.gz", "wrong archive name")
    digest = sha256(archive)
    require(digest == evidence["artifact_sha256"], "archive changed after exact verification")
    return {
        **identity, "artifact_sha256": digest, "artifact_name": archive.name,
        "schema": 1, "workflow": WORKFLOW,
        "repository": env["GITHUB_REPOSITORY"], "repository_id": int(env["REPOSITORY_ID"]),
        "run_id": int(env["GITHUB_RUN_ID"]), "run_attempt": int(env["GITHUB_RUN_ATTEMPT"]),
    }


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHub:
    """Fixed API origin; signed blob URL is fetched without authorization."""
    def __init__(self, token):
        require(bool(token), "RASTISI_GITHUB_TOKEN is not configured")
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path):
        require(path.startswith("/repos/"), "invalid API path")
        return urllib.request.Request("https://api.github.com" + path, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RastiSi-Offline-Cloud/1.0",
        })

    def get(self, path):
        try:
            with self.opener.open(self.request(path), timeout=30) as resp:
                raw = resp.read(MAX_JSON + 1)
        except urllib.error.HTTPError as e:
            raise ValueError(f"GitHub API HTTP {e.code}") from None
        except (OSError, urllib.error.URLError):
            raise ValueError("GitHub API unavailable") from None
        require(len(raw) <= MAX_JSON, "API response too large")
        return object_json(raw)

    def download(self, path, dest):
        try:
            with self.opener.open(self.request(path), timeout=30):
                raise ValueError("expected signed artifact redirect")
        except urllib.error.HTTPError as e:
            require(e.code in (301, 302, 303, 307, 308), f"artifact API HTTP {e.code}")
            location = e.headers.get("Location", "")
        except (OSError, urllib.error.URLError):
            raise ValueError("artifact API unavailable") from None
        try:
            parsed = urllib.parse.urlsplit(location)
            port = parsed.port
            host = parsed.hostname or ""
        except ValueError:
            raise ValueError("invalid artifact storage redirect") from None
        require(parsed.scheme == "https" and port in (None, 443)
                and not parsed.username and not parsed.password
                and any(host.endswith(s) for s in (
                    ".blob.core.windows.net", ".githubusercontent.com", ".github.com")),
                "untrusted artifact storage redirect")
        try:
            with self.opener.open(urllib.request.Request(location), timeout=120) as resp, dest.open("xb") as f:
                size = 0
                for chunk in iter(lambda: resp.read(BLOCK), b""):
                    size += len(chunk)
                    require(size <= MAX_ARTIFACT, "artifact exceeds size limit")
                    f.write(chunk)
        except (OSError, urllib.error.URLError):
            raise ValueError("artifact storage unavailable") from None


def check_main(api, base, target):
    require(api.get(base + "/branches/main")["commit"]["sha"] == target,
            "main moved; assess the new target before proceeding")


def fetch(api, repo, run_id, source, target, out, active_state):
    require(REPO.fullmatch(repo) and type(run_id) is int and run_id > 0
            and SHA.fullmatch(source) and SHA.fullmatch(target) and source != target,
            "invalid repository, run or commit identities")
    require(not out.exists() and not out.is_symlink(), "output directory already exists")
    require(read_json(active_state)["sha"] == source, "production source changed")
    base = "/repos/" + repo
    check_main(api, base, target)
    run_path = f"{base}/actions/runs/{run_id}"
    run = api.get(run_path)
    repository_id = run["repository"]["id"]
    attempt = run["run_attempt"]
    require(type(repository_id) is int and repository_id > 0
            and type(attempt) is int and attempt > 0
            and run["id"] == run_id and run["repository"]["full_name"].lower() == repo.lower()
            and run["head_repository"]["id"] == repository_id
            and run["path"] == WORKFLOW_PATH
            # The live API can report run-name in both name and display_title.
            # Accept only the two exact names bound to this same target.
            and run["name"] in (WORKFLOW, f"{WORKFLOW} {target}")
            and run["display_title"] == f"{WORKFLOW} {target}"
            and run["head_sha"] == target and run["head_branch"] == "main"
            and run["event"] == "workflow_dispatch"
            and run["status"] == "completed" and run["conclusion"] == "success",
            "not a successful exact main cloud-candidate run")
    jobs = api.get(f"{run_path}/attempts/{attempt}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]), "incomplete CI jobs response")
    for name in REQUIRED_JOBS:
        matched = [j for j in jobs["jobs"] if j["name"] == name]
        require(len(matched) == 1 and matched[0]["status"] == "completed"
                and matched[0]["conclusion"] == "success"
                and matched[0]["run_id"] == run_id and matched[0]["run_attempt"] == attempt,
                "required exact CI job missing or unsuccessful: " + name)
    artifacts = api.get(run_path + "/artifacts?per_page=100")
    require(artifacts["total_count"] == len(artifacts["artifacts"]), "incomplete artifacts response")
    name = f"offline-cloud-release-{target}-{attempt}"
    matches = [a for a in artifacts["artifacts"] if a["name"] == name]
    require(len(matches) == 1, "exact attempt's package not found")
    asset = matches[0]
    digest = asset["digest"]
    require(asset["expired"] is False and asset["workflow_run"]["id"] == run_id
            and asset["workflow_run"]["head_sha"] == target
            and type(asset["id"]) is int and asset["id"] > 0
            and 0 < asset["size_in_bytes"] <= MAX_ARTIFACT
            and digest.startswith("sha256:") and DIGEST.fullmatch(digest[7:]),
            "invalid artifact identity or digest")
    archive_name = f"rastisi-{target[:12]}.tar.gz"
    require(out.parent.is_dir(), "output parent directory must already exist")
    with tempfile.TemporaryDirectory(prefix=".offline-cloud-", dir=out.parent) as tmp:
        tmp = Path(tmp)
        zip_path = tmp / "package.zip"
        api.download(f"{base}/actions/artifacts/{asset['id']}/zip", zip_path)
        require(zip_path.stat().st_size == asset["size_in_bytes"]
                and sha256(zip_path) == digest[7:], "GitHub ZIP digest or size mismatch")
        with zipfile.ZipFile(zip_path) as z:
            require(sorted(z.namelist()) == sorted(["candidate.json", archive_name]),
                    "unexpected or duplicate members in artifact")
            require(z.getinfo("candidate.json").file_size <= MAX_JSON
                    and 0 < z.getinfo(archive_name).file_size <= MAX_ARTIFACT,
                    "invalid artifact member size")
            record = object_json(z.read("candidate.json"))
            for k, v in {
                "schema": 1, "workflow": WORKFLOW, "repository_id": repository_id,
                "repository": run["repository"]["full_name"], "run_id": run_id,
                "run_attempt": attempt, "sha": target, "from_sha": source,
                "artifact_name": archive_name,
            }.items():
                require(type(record.get(k)) is type(v) and record[k] == v, "record identity mismatch: " + k)
            require(DIGEST.fullmatch(record["artifact_sha256"]), "invalid package digest")
            package = tmp / archive_name
            with z.open(archive_name) as f, package.open("xb") as saved:
                shutil.copyfileobj(f, saved, BLOCK)
        require(sha256(package) == record["artifact_sha256"], "tarball digest mismatch")
        identity = manifest_identity(package)
        require(all(record.get(k) == v for k, v in identity.items()), "manifest differs from CI record")
        require(SHA.fullmatch(identity["tree_sha"]) and DIGEST.fullmatch(identity["lock_sha256"]),
                "invalid tree or lock digest")
        # No writes to the actual deployment layout. Recheck mutable identities
        # just before publishing the verified local download.
        check_main(api, base, target)
        require(read_json(active_state)["sha"] == source, "production source changed during download")
        latest = api.get(run_path)
        require(latest["run_attempt"] == attempt and latest["status"] == "completed"
                and latest["conclusion"] == "success", "CI attempt changed during download")
        receipt = {**record, "github_artifact_id": asset["id"], "github_zip_sha256": digest[7:],
                   "artifact_ci_ref": f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}"}
        ready = tmp / "verified"
        ready.mkdir(mode=0o700)
        package.rename(ready / archive_name)
        (ready / "candidate.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        # Only publish into a fresh user-selected destination.
        out.mkdir(mode=0o700)
        for path in ready.iterdir():
            path.rename(out / path.name)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    record = sub.add_parser("record")
    record.add_argument("--archive", required=True, type=Path)
    record.add_argument("--evidence", required=True, type=Path)
    record.add_argument("--output", required=True, type=Path)
    download = sub.add_parser("fetch")
    download.add_argument("--repo", required=True)
    download.add_argument("--run-id", required=True, type=int)
    download.add_argument("--from-sha", required=True)
    download.add_argument("--sha", required=True)
    download.add_argument("--output", required=True, type=Path)
    download.add_argument("--active-state", type=Path, default=Path("/srv/rastisi/state/active.json"))
    args = parser.parse_args()
    try:
        if args.command == "record":
            result = create_record(args.archive, read_json(args.evidence), os.environ)
            with args.output.open("x", encoding="utf-8") as f:
                json.dump(result, f, indent=2, sort_keys=True)
        else:
            result = fetch(GitHub(os.environ.get("RASTISI_GITHUB_TOKEN", "")), args.repo,
                           args.run_id, args.from_sha, args.sha, args.output, args.active_state)
        print(json.dumps(result, indent=2, sort_keys=True))
    except (ValueError, KeyError, TypeError, OSError, tarfile.TarError, zipfile.BadZipFile) as e:
        # Network exceptions have already been sanitized; avoid printing paths,
        # signed URLs or other raw exceptions at the CLI boundary.
        print("Offline cloud candidate refused: " + (str(e) if isinstance(e, ValueError) else type(e).__name__),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
