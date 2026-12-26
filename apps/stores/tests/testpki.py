"""Synthetic test PKI built with the ``openssl`` CLI. Test-only; never used at runtime.

Returns ``None`` from ``make_pki`` when ``openssl`` is not installed so callers
can ``skipTest`` with an explicit reason instead of silently passing.
"""

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass


@dataclass
class TestPki:
    directory: str
    ca_cert: str
    ca_key: str

    def issue(self, hostname: str, *, days: int = 30, name: str | None = None) -> tuple[str, str]:
        """Issue a leaf for ``hostname`` signed by the synthetic CA. Returns (cert_path, key_path)."""
        stem = os.path.join(self.directory, name or hostname.replace("*", "wild"))
        key, csr, crt, ext = stem + ".key", stem + ".csr", stem + ".crt", stem + ".ext"
        with open(ext, "w") as handle:
            handle.write(f"subjectAltName=DNS:{hostname}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n")
        _run("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr, "-subj", f"/CN={hostname}")
        _run("openssl", "x509", "-req", "-in", csr, "-CA", self.ca_cert, "-CAkey", self.ca_key, "-CAcreateserial",
             "-out", crt, "-days", str(days), "-extfile", ext)
        return crt, key

    def cleanup(self):
        shutil.rmtree(self.directory, ignore_errors=True)


def _run(*argv):
    subprocess.run(argv, check=True, capture_output=True, timeout=60)


def make_pki() -> TestPki | None:
    if shutil.which("openssl") is None:
        return None
    directory = tempfile.mkdtemp(prefix="rastisi-testpki-")
    ca_key, ca_cert = os.path.join(directory, "ca.key"), os.path.join(directory, "ca.crt")
    ext = os.path.join(directory, "ca.ext")
    with open(ext, "w") as handle:
        handle.write("basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n")
    _run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", ca_key, "-out", ca_cert,
         "-days", "30", "-subj", "/CN=RastiSi Synthetic Test CA", "-addext", "basicConstraints=critical,CA:TRUE",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    return TestPki(directory, ca_cert, ca_key)
