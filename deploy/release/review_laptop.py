"""Private Windows participant for the one-shot Lelefi REVIEW campaign."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

RUN="20261203T044511Z-bc5ebc7d"
RELEASE="20261202T200658Z-174fc61665cd"
SOURCE="df0d550979b200f5d83e05917a4b7c68593835e9"
TARGET="174fc61665cd441d15bead71a391a6da5e5cb0c5"
SSH=["ssh","-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=10","root@87.107.9.4"]
HERE=Path(__file__).resolve().parent


def stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ssh(remote, payload=None):
    print("SSH: فیلترشکن باید خاموش باشد.",flush=True)
    return subprocess.run(SSH+[remote],input=payload,capture_output=True,timeout=20)


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signing-key",required=True,type=Path)
    parser.add_argument("--backup",required=True,type=Path)
    parser.add_argument("--checkout",required=True,type=Path)
    args=parser.parse_args()
    key=args.signing_key.resolve(strict=True)
    backup=args.backup.resolve()
    require(not backup.exists(),"Choose a new private backup directory.")
    if not backup.parent.is_dir():
        sys.exit("Backup parent directory does not exist.")
    import tempfile
    with tempfile.TemporaryFile(dir=backup.parent):
        pass
    subprocess.run(["docker","run","--rm","--network","none","--pull","never","postgres:16",
                    "pg_restore","--version"],capture_output=True,check=True,timeout=30)
    observed=ssh("sha256sum /etc/rastisi/lelefi-fence/inventory.json")
    require(observed.returncode==0,"Host inventory digest unavailable.")
    inventory=observed.stdout.decode().split()[0]
    with tempfile.TemporaryDirectory() as tmp:
        proof=Path(tmp)/"ready.json"
        proof.write_text(json.dumps(dict(kind="lelefi-laptop-ready-v1",run_id=RUN,release=RELEASE,
           inventory_sha256=inventory,observed_at=stamp(),docker_restore_tool=True)),encoding="utf-8")
        subprocess.run(["ssh-keygen","-Y","sign","-f",str(key),"-n","rastisi-backup",str(proof)],check=True)
        signed=json.dumps({"payload":base64.b64encode(proof.read_bytes()).decode(),
            "signature":Path(str(proof)+".sig").read_text(encoding="ascii")}).encode()
        submitted=ssh("umask 077; set -C; cat > /etc/rastisi/review-lelefi/.laptop-ready-incoming && "
                      "ln /etc/rastisi/review-lelefi/.laptop-ready-incoming /etc/rastisi/review-lelefi/laptop-ready.json",signed)
        require(submitted.returncode==0,"Signed laptop readiness not confirmed.")
    end=time.monotonic()+1200
    while time.monotonic()<end:
        result=ssh("cat /etc/rastisi/review-lelefi/fenced.json")
        if result.returncode==0:
            fence=json.loads(result.stdout)
            break
        time.sleep(8)
    else:
        sys.exit("Host did not publish verified fencing.")
    start=stamp()
    require(start>=fence["fenced_at"],"Laptop clock is earlier than the host fencing time.")
    print("SSH backup: فیلترشکن را تا پایان جریان بکاپ خاموش نگه دارید.",flush=True)
    subprocess.run([sys.executable,str(HERE/"laptop_backup.py"),"--ssh"," ".join(SSH),
                    "--destination",str(backup),"--from-sha",SOURCE,"--to-sha",TARGET,
                    "--signing-key",str(key),"--database","rastisi_rc_20261111",
                    "--pg-restore-image","postgres:16"],check=True)
    subprocess.run([sys.executable,str(HERE/"review_restore_laptop.py"),str(backup),
                    "--checkout",str(args.checkout)],check=True)
    restored=json.loads((backup/"lelefi-restore-evidence.json").read_bytes())
    raw=(backup/"receipt.json").read_bytes()
    require(restored["local_receipt_sha256"]==hashlib.sha256(raw).hexdigest(),
            "Restore evidence differs from the signed backup.")
    doc=dict(kind="lelefi-isolated-restore-v1",run_id=RUN,inventory_sha256=fence["inventory_sha256"],
             receipt_payload_sha256=hashlib.sha256(raw).hexdigest(),backup_started_at=start,
             restore_finished_at=stamp(),restored_migrations=restored["migrations"],media_files=restored["media_files"])
    proof=backup/"review-restore-proof.json"
    with proof.open("x",encoding="utf-8") as file:
        json.dump(doc,file,sort_keys=True)
    subprocess.run(["ssh-keygen","-Y","sign","-f",str(key),"-n","rastisi-backup",str(proof)],check=True)
    bundle=json.dumps({"payload":base64.b64encode(proof.read_bytes()).decode(),
                      "signature":Path(str(proof)+".sig").read_text(encoding="ascii")}).encode()
    result=ssh("umask 077; set -C; cat > /etc/rastisi/review-lelefi/.laptop-restore-incoming && "
               "ln /etc/rastisi/review-lelefi/.laptop-restore-incoming /etc/rastisi/review-lelefi/laptop-restore.json",bundle)
    require(result.returncode==0,"Signed restore witness submission could not be confirmed.")
    print("Signed metadata delivered; the dump, media and private key remain on the laptop.")


if __name__=="__main__":
    main()
