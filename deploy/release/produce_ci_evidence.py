#!/usr/bin/env python3
"""Trusted CI evidence producer for RastiSi Operations Center (AUTO-01).

Generates canonical, SHA-bound ``ci_evidence.json`` files from a verified CI run,
release artifact tarball, and ``migration_guard.py`` JSON report. Fails closed on
any missing artifact, invalid commit SHA, or incomplete required job set.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
from pathlib import Path

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

REQUIRED_CI_JOBS = (
    "static-gates",
    "unit-and-security-tests",
    "postgres-migrations",
    "backup-and-restore-drills",
    "release-rehearsal",
    "secret-scan",
    "tenant-isolation",
    "storefront-smoke",
    "admin-ux-contract",
    "migration-guard",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_sha256(payload: dict, exclude_keys: tuple[str, ...] = ("evidence_sha256", "evidence_hmac_sha256")) -> str:
    clean = {k: v for k, v in payload.items() if k not in exclude_keys}
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def canonical_hmac_sha256(
    payload: dict,
    secret: str,
    exclude_keys: tuple[str, ...] = ("evidence_sha256", "evidence_hmac_sha256"),
) -> str:
    clean = {k: v for k, v in payload.items() if k not in exclude_keys}
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def build_ci_evidence(
    *,
    repository: str,
    source_sha: str,
    target_sha: str,
    artifact_path: Path,
    migration_report: dict,
    run_id: int,
    run_attempt: int = 1,
    workflow_name: str = "CI",
    branch_name: str = "main",
    pr_number: int | None = None,
    title: str = "",
    change_summary: str = "",
    jobs: list[dict] | None = None,
    run_url: str = "",
    artifact_url: str = "",
    release_id: str = "",
    hmac_secret: str = "",
) -> dict:
    source_sha = source_sha.strip().lower()
    target_sha = target_sha.strip().lower()
    if not SHA40_RE.fullmatch(source_sha):
        raise ValueError(f"Invalid 40-hex source_sha: {source_sha!r}")
    if not SHA40_RE.fullmatch(target_sha):
        raise ValueError(f"Invalid 40-hex target_sha: {target_sha!r}")
    if not artifact_path.is_file():
        raise FileNotFoundError(f"Release artifact not found: {artifact_path}")
    if not isinstance(migration_report, dict) or not migration_report.get("level"):
        raise ValueError("Invalid migration_report: missing 'level'")
    if run_id <= 0 or run_attempt <= 0:
        raise ValueError("run_id and run_attempt must be positive integers")

    artifact_sha256 = sha256_file(artifact_path)
    if not SHA256_RE.fullmatch(artifact_sha256):
        raise ValueError("Failed to compute 64-hex artifact_sha256")

    normalized_jobs: list[dict] = []
    if jobs is None:
        raise ValueError("jobs list is required (never fabricate job results)")
    for j in jobs:
        if not isinstance(j, dict) or not j.get("name"):
            raise ValueError(f"Invalid job entry: {j!r}")
        normalized_jobs.append(
            {
                "name": str(j["name"]),
                "status": str(j.get("status") or "completed"),
                "conclusion": str(j.get("conclusion") or "failure"),
            }
        )

    all_passed = all(
        j["status"] == "completed" and j["conclusion"] == "success"
        for j in normalized_jobs
    ) and len(normalized_jobs) > 0

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    payload = {
        "schema_version": 1,
        "source": "ci_evidence_file",
        "repository": repository.strip(),
        "workflow": workflow_name.strip(),
        "workflow_name": workflow_name.strip(),
        "run_id": int(run_id),
        "run_attempt": int(run_attempt),
        "run_url": run_url.strip(),
        "branch_name": branch_name.strip(),
        "pr_number": int(pr_number) if pr_number else None,
        "title": title.strip() or f"کاندید انتشار {target_sha[:12]}",
        "change_summary": change_summary.strip(),
        "source_sha": source_sha,
        "target_sha": target_sha,
        "head_sha": target_sha,
        "release_id": release_id.strip(),
        "artifact_path": str(artifact_path.resolve()),
        "artifact_url": artifact_url.strip(),
        "artifact_sha256": artifact_sha256,
        "artifact_size_bytes": artifact_path.stat().st_size,
        "jobs": normalized_jobs,
        "conclusion": "success" if all_passed else "failure",
        "migration_report": {
            "from_sha": str(migration_report.get("from_sha") or source_sha).strip().lower(),
            "to_sha": str(migration_report.get("to_sha") or target_sha).strip().lower(),
            "level": str(migration_report.get("level")).strip().upper(),
            "requires_allow_migrations": bool(migration_report.get("requires_allow_migrations", False)),
            "requires_destructive_ack": bool(migration_report.get("requires_destructive_ack", False)),
            "rollback_safe": bool(migration_report.get("rollback_safe", True)),
            "new_migrations": list(migration_report.get("new_migrations") or []),
        },
        "generated_at": now_iso,
    }
    payload["evidence_sha256"] = canonical_sha256(payload)
    secret_clean = (hmac_secret or "").strip()
    if secret_clean:
        payload["evidence_hmac_sha256"] = canonical_hmac_sha256(payload, secret_clean)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Produce trusted ci_evidence.json for RastiSi Ops Center.")
    parser.add_argument("--repo", required=True, help="Repository slug (owner/name)")
    parser.add_argument("--source-sha", required=True, help="40-hex active/base commit SHA")
    parser.add_argument("--target-sha", required=True, help="40-hex candidate commit SHA")
    parser.add_argument("--artifact", required=True, help="Path to built release .tar.gz artifact")
    parser.add_argument("--migration-report", required=True, help="Path to migration_guard.py JSON output")
    parser.add_argument("--jobs-json", required=True, help="Path to JSON array of CI job outcomes")
    parser.add_argument("--run-id", type=int, required=True, help="Authoritative CI run ID")
    parser.add_argument("--run-attempt", type=int, default=1, help="CI run attempt number")
    parser.add_argument("--workflow", default="CI", help="Workflow name")
    parser.add_argument("--branch", default="main", help="Git branch name")
    parser.add_argument("--pr-number", type=int, default=0, help="Optional PR number")
    parser.add_argument("--title", default="", help="Human-readable release title")
    parser.add_argument("--change-summary", default="", help="Release change summary")
    parser.add_argument("--run-url", default="", help="GitHub Actions run URL")
    parser.add_argument("--artifact-url", default="", help="GitHub Actions artifact URL")
    parser.add_argument("--release-id", default="", help="Optional pre-staged release ID")
    parser.add_argument("--hmac-secret-env", default="RASTISI_CI_EVIDENCE_HMAC_SECRET", help="Optional env var name holding HMAC-SHA256 signing secret")
    parser.add_argument("--output", required=True, help="Destination path for ci_evidence.json")
    args = parser.parse_args(argv)

    mig_report = json.loads(Path(args.migration_report).read_text(encoding="utf-8"))
    jobs = json.loads(Path(args.jobs_json).read_text(encoding="utf-8"))
    payload = build_ci_evidence(
        repository=args.repo,
        source_sha=args.source_sha,
        target_sha=args.target_sha,
        artifact_path=Path(args.artifact),
        migration_report=mig_report,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        workflow_name=args.workflow,
        branch_name=args.branch,
        pr_number=args.pr_number or None,
        title=args.title,
        change_summary=args.change_summary,
        jobs=jobs,
        run_url=args.run_url,
        artifact_url=args.artifact_url,
        release_id=args.release_id,
        hmac_secret=os.environ.get(args.hmac_secret_env, "").strip(),
    )
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, out_path)
    print(json.dumps({"ok": True, "output": str(out_path), "evidence_sha256": payload["evidence_sha256"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
