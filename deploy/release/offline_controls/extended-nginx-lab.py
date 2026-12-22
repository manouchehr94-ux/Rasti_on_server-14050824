import os
from pathlib import Path
import subprocess as s
import sys
import time

sys.path.insert(0, os.environ["LAB_ROOT"])
import nginx_generation as g
from verify_host_fence import fenced_response

d = Path(sys.argv[1])
g.master_pid = lambda: int((d / "nginx.pid").read_text())
run = "20261220T000000Z-12345678"
hosts = ("rastisi.ir", "www.rastisi.ir", "demo.rastisi.ir", "thermco.ir")

def request(host, path="/", method="GET", source="127.0.0.2"):
    return s.check_output(["curl", "--noproxy", "*", "--silent", "--show-error",
                           "--max-time", "3", "--interface", source,
                           "--resolve", f"{host}:18443:127.0.0.1",
                           "--cacert", str(d / "cert.pem"), "-D", "-", "-o", "/dev/null",
                           "-X", method, f"https://{host}:18443{path}"])

def ok(raw):
    assert raw.splitlines()[0].split()[1] == b"200", raw

def capture():
    for _ in range(50):
        try:
            return g.capture()
        except (OSError, ValueError):
            time.sleep(.1)
    raise RuntimeError("Nginx did not stabilize")

def reload(content):
    before = capture()
    (d / "gate.conf").write_text(content)
    args = ["nginx", "-p", str(d) + "/", "-c", "nginx.conf", "-e", str(d / "error.log")]
    s.run(args + ["-t"], check=True)
    s.run(args + ["-s", "reload"], check=True)
    g.wait_drained(before, timeout=30)

capture()
for host in (*hosts, "rastiservice.ir"):
    ok(request(host))
reload(f'if ($blocked) {{ add_header X-RastiSi-Fence {run} always; return 503; }}\n')
for host in hosts:
    assert fenced_response(request(host), run)
    assert fenced_response(request(host, "/payment/callback/", "POST"), run)
assert fenced_response(request("rastisi.ir", "/payment/callback/", "POST", "127.0.0.1"), run)
ok(request("rastisi.ir", source="127.0.0.1"))
ok(request("rastiservice.ir"))
reload("")
for host in (*hosts, "rastiservice.ir"):
    ok(request(host))
print("NGINX_FENCE_DRAIN_REOPEN_OK")
