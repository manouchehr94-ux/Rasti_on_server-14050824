"""Compare every tracked Premium V3 SVG blob with the approved ZIP."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

APPROVED_SHA = "5ddf340e0d9b5fd22371508a8ff750cc903b60faafd70608754762d3d3ab5613"
ASSET_ROOT = "static/rastisi/icons/v3/"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--ref", default="HEAD", help="Git revision to audit")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    archive_hash = sha256(args.archive.read_bytes())
    if archive_hash != APPROVED_SHA:
        parser.error(f"unexpected archive SHA-256 {archive_hash}")
    tracked = set(git("ls-tree", "-r", "--name-only", args.ref, ASSET_ROOT).decode().splitlines())
    with ZipFile(args.archive) as archive:
        names = sorted(name for name in archive.namelist() if name.startswith("icons/") and name.endswith(".svg"))
        if len(names) != 335 or len(set(names)) != 335:
            parser.error("expected 335 unique SVG archive entries")
        rows = []
        for name in names:
            path = ASSET_ROOT + name.removeprefix("icons/")
            expected = sha256(archive.read(name))
            version = git("show", f"{args.ref}:{path}") if path in tracked else None
            actual = sha256(version) if version is not None else None
            rows.append({"path": path, "archive_sha256": expected, "git_sha256": actual, "match": expected == actual})
    extra = sorted(tracked - {row["path"] for row in rows})
    result = {"archive_sha256": archive_hash, "verified": sum(row["match"] for row in rows), "extra_paths": extra, "files": rows}
    payload = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0 if result["verified"] == len(rows) and not extra else 1


if __name__ == "__main__":
    raise SystemExit(main())
