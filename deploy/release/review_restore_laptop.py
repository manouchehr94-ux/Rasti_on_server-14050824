"""Restore a freshly signed laptop backup in a disposable, offline Docker DB."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
import uuid
from datetime import datetime, timezone


def call(*args, **kwargs):
    return subprocess.check_output(args, text=True, timeout=kwargs.pop("timeout", 30), **kwargs).strip()


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    args = parser.parse_args()
    base = args.backup.resolve(strict=True)
    ref = "7f67d087c88fd6a4c6b8062fcb0d60e533dee0d3:deploy/release/laptop_backup.py"
    source = call("git", "-C", str(args.checkout), "show", ref)
    import types
    module = types.ModuleType("reviewed_laptop_backup")
    exec(compile(source, ref, "exec"), module.__dict__)
    receipt_path = base / "receipt.json"
    initial_receipt = sha(receipt_path)
    receipt = json.loads(receipt_path.read_bytes())
    require(receipt["from_sha"] == "df0d550979b200f5d83e05917a4b7c68593835e9" and
            receipt["to_sha"] == "174fc61665cd441d15bead71a391a6da5e5cb0c5" and
            receipt["database"] == "rastisi_rc_20261111", "Backup receipt is outside Lelefi scope.")
    names = {"database.dump":"database_sha256","media.tar.gz":"media_archive_sha256",
             "media-sha256.json":"media_manifest_sha256"}
    initial = {name:sha(base/name) for name in names}
    require(all(initial[name] == receipt[key] for name,key in names.items()), "Receipt hashes do not match backup.")
    media = json.loads((base/"media-sha256.json").read_bytes())
    require(len(media) == receipt["media_files"] and module.checked_manifest(base/"media.tar.gz") == media,
            "Media archive differs from manifest.")
    image = call("docker","image","inspect","postgres:16","--format","{{.Id}}")
    name = "lelefi-restore-" + uuid.uuid4().hex[:12]
    started = False
    try:
        call("docker","run","-d","--pull","never","--network","none","--name",name,
             "-e","POSTGRES_HOST_AUTH_METHOD=trust",
             "--mount","type=bind,source="+str(base)+",target=/backup,readonly",image)
        started = True
        for _ in range(45):
            ready = subprocess.run(["docker","exec",name,"pg_isready","-h","127.0.0.1","-U","postgres"],
                                   capture_output=True,timeout=5)
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise SystemExit("Isolated PostgreSQL did not become ready.")
        call("docker","exec",name,"createdb","-U","postgres","lelefi_restore")
        call("docker","exec",name,"pg_restore","-U","postgres","--no-owner","--no-privileges",
             "--exit-on-error","-d","lelefi_restore","/backup/database.dump",timeout=600)
        raw = call("docker","exec",name,"psql","-XAt","-v","ON_ERROR_STOP=1","-U","postgres","-d",
                   "lelefi_restore","-c","select count(*) from django_migrations")
        require(raw == "267", "Unexpected restored migration baseline.")
        require(initial == {n:sha(base/n) for n in names} and initial_receipt == sha(receipt_path),
                "Backup or receipt changed during the drill.")
    finally:
        if started:
            call("docker","rm","-f","-v",name)
    report = {"completed_at_utc":datetime.now(timezone.utc).isoformat(),"postgres_image":image,
              "migrations":267,"media_files":len(media),"backup_hashes":initial,"local_receipt_sha256":initial_receipt}
    path = base/"lelefi-restore-evidence.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(report,file,indent=2)
    print(path)


if __name__ == "__main__":
    main()
