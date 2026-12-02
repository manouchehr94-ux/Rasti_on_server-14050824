"""Verify the exact package before passing its wheelhouse to reusable CI."""

import argparse
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

import build_release
import migration_guard
import rastisi_common as C


def file_hashes(root):
    return {p.relative_to(root).as_posix(): C.sha256_file(p) for p in root.rglob("*") if p.is_file()}


def verify(repo, archive, sha, source, expected, *, dependencies=None):
    if not C.SHA_RE.fullmatch(sha) or not C.SHA_RE.fullmatch(source) or not C.SHA256_RE.fullmatch(expected):
        raise ValueError("use full lowercase commit IDs and SHA256")
    if C.sha256_file(archive) != expected:
        raise ValueError("release archive checksum mismatch")
    subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", source, sha], check=True)
    tree = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", sha + "^{tree}"], text=True
    ).strip()
    with tempfile.TemporaryDirectory(prefix="rastisi-artifact-ci-") as tmp:
        root = Path(tmp)
        app, pkg = root / "app", root / "pkg"
        app.mkdir()
        pkg.mkdir()
        with tarfile.open(archive, "r:gz") as tar:
            paths = set()
            for item in tar:
                if item.name in paths or not (item.isfile() or item.isdir()):
                    raise ValueError("archive contains a duplicate path or nonregular entry")
                paths.add(item.name)
        C.safe_extract_tar(archive, pkg)
        manifest = json.loads((pkg / "release-manifest.json").read_text(encoding="utf-8"))
        if any(manifest.get(key) != value for key, value in {
            "schema": 1, "sha": sha, "from_sha": source, "tree_sha": tree,
            "platform": "linux_x86_64", "python": "3.12",
        }.items()):
            raise ValueError("manifest identity or runtime differs from CI inputs")
        hashes = file_hashes(pkg)
        hashes.pop("release-manifest.json")
        if any(not (p.startswith("app/") or p == "requirements.lock" or
                    (Path(p).parent.as_posix() == "wheelhouse" and build_release.WHEEL_RE.fullmatch(Path(p).name)))
               for p in hashes):
            raise ValueError("unexpected file outside the application or locked wheelhouse")
        lock = (pkg / "requirements.lock").read_text(encoding="utf-8")
        lock_digest = hashlib.sha256(lock.encode("utf-8")).hexdigest()
        if hashes != manifest["files"] or lock_digest != manifest["lock_sha256"]:
            raise ValueError("archive contents differ from the manifest or lock digest")
        build_release.export_tree(repo, sha, app)
        if file_hashes(app) != file_hashes(pkg / "app"):
            raise ValueError("packaged app does not match the Git production export")
        report = migration_guard.analyze_range(repo, source, sha)
        if report != manifest["migration_report"]:
            raise ValueError("packaged migration report differs from the official Guard")
        evidence = {"sha": sha, "from_sha": source, "tree_sha": tree, "artifact_sha256": expected,
                    "lock_sha256": lock_digest, "lock_file_sha256": hashes["requirements.lock"],
                    "migration_level": report["level"]}
        if dependencies is not None:
            wheels = {name: digest for name, digest in hashes.items() if name.startswith("wheelhouse/")}
            check_wheelhouse(lock, wheels)
            dependencies.mkdir()
            shutil.copyfile(pkg / "requirements.lock", dependencies / "requirements.lock")
            shutil.copytree(pkg / "wheelhouse", dependencies / "wheelhouse")
            (dependencies / "exact-artifact.json").write_text(json.dumps(evidence), encoding="utf-8")
        return evidence


def check_wheelhouse(lock, wheels):
    expected = []
    for path, digest in sorted(wheels.items()):
        match = build_release.WHEEL_RE.fullmatch(Path(path).name)
        name = re.sub(r"[-_.]+", "-", match["name"]).lower()
        expected.append("%s==%s --hash=sha256:%s" % (name, match["ver"], digest))
    if not expected or lock != "\n".join(expected) + "\n":
        raise ValueError("requirements.lock does not match the reviewed wheelhouse")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--from-sha", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--dependencies-out", type=Path)
    args = parser.parse_args()
    evidence = verify(Path.cwd(), args.archive, args.sha, args.from_sha, args.sha256,
                      dependencies=args.dependencies_out)
    print(json.dumps(evidence, sort_keys=True))


if __name__ == "__main__":
    main()
