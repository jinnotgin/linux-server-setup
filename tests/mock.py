import contextlib
import io
import json
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import setup as v

v.run(
    "openssl",
    "req",
    "-new",
    "-newkey",
    "ec",
    "-pkeyopt",
    "ec_paramgen_curve:P-256",
    "-nodes",
    "-x509",
    "-days",
    "1",
    "-subj",
    "/CN=test.example",
    "-addext",
    "subjectAltName=DNS:test.example",
    "-keyout",
    "/tmp/key",
    "-out",
    "/tmp/cert",
)
s = {
    "host": "test.example",
    "cert": "/tmp/cert",
    "key": "/tmp/key",
    "path": "/example",
    "psk": v.psk(),
    "protocols": list(v.PORTS),
    "warp": True,
}
v.add(s, 3)
del s["users"]["user2"]
v.add(s, 1)
s["target"] = "test.example"
v.BIN = Path("/x")
v.prepare(s)
assert list(s["users"]) == ["user1", "user3", "user4"]
assert len(v.published(s)) == 15
assert len(list(v.links(s, "user1"))) == 12
for link in v.links(s, "user1"):
    assert v.run("qrencode", "-t", "ANSIUTF8", capture=True, data=link)
v.BIN = Path("/x")
v.prepare(s)
cfg = v.config(s)
assert len(cfg["routing"]["rules"]) == 12
v.write(Path("/tmp/server.json"), json.dumps(cfg))
v.run("/x", "run", "-test", "-config", "/tmp/server.json")
s.update(warp_port=40001, warp_udp=True)
cfg = v.config(s)
assert len(cfg["routing"]["rules"]) == 6
# Permit only the test endpoint on loopback in the isolated container.
cfg["outbounds"][0]["settings"] = {"firewall": [{"action": "allow", "ip": ["127.0.0.1/32"]}]}
v.write(Path("/tmp/server.json"), json.dumps(cfg))
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("/tmp/cert", "/tmp/key")
ctx.set_alpn_protocols(["h2", "http/1.1"])


class Target(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        try:
            with ctx.wrap_socket(self.request, server_side=True) as conn:
                conn.recv(1024)
        except OSError:
            pass


target = socketserver.ThreadingTCPServer(("127.0.0.1", 9443), Target)
threading.Thread(target=target.serve_forever, daemon=True).start()
for inbound in cfg["inbounds"]:
    if "realitySettings" in inbound.get("streamSettings", {}):
        inbound["streamSettings"]["realitySettings"]["target"] = "127.0.0.1:9443"
v.write(Path("/tmp/server.json"), json.dumps(cfg))
server = subprocess.Popen(["/x", "run", "-config", "/tmp/server.json"])
try:
    time.sleep(1)
    assert server.poll() is None
    import traffic

    traffic.exercise(s)
    print(
        "Server RSS",
        next(x for x in Path(f"/proc/{server.pid}/status").read_text().splitlines() if "VmRSS" in x),
    )
finally:
    target.shutdown()
    server.terminate()
    server.wait()
v.run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "/tmp/test")
v.admin({"admin": "demo", "public_key": Path("/tmp/test.pub").read_text(), "password": "mockpass"})
assert "sudo" in v.out("id", "demo")
v.active = lambda unit: False
real_run = v.run


def fake(*args, **kwargs):
    if args[0] == "systemctl":
        return
    if args[0] == "ss":
        return ":2222 sshd"
    return real_run(*args, **kwargs)


v.run = fake
s["ssh"] = 2222
v.ssh(s)
assert "port 22\n" in v.out("sshd", "-T")
v.ssh(s, True)
assert "22/tcp" not in v.published(s)
assert "port 22\n" not in v.out("sshd", "-T")
# Real key authentication against the finalized sshd in this network namespace.
v.run("/usr/sbin/sshd")
assert (
    v.out(
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-p",
        "2222",
        "-i",
        "/tmp/test",
        "demo@127.0.0.1",
        "id",
        "-un",
    )
    == "demo"
)

# Emulate UFW inventory and check selective cleanup on revocation.
commands = []


def inventory(*args, **kwargs):
    commands.append(args)
    if args[:3] == ("ufw", "show", "added"):
        return "ufw allow 22/tcp comment 'vps-kit'\nufw allow 8080/tcp\nufw allow 2222/tcp"


v.run = inventory
s["firewall"] = True
v.firewall(s)
assert ("ufw", "--force", "delete", "allow", "22/tcp") in commands
assert all("8080/tcp" not in cmd and "2222/tcp" not in cmd for cmd in commands[1:])
v.ROOT = Path("/tmp")
v.STATE = v.ROOT / "state.json"
v.UNITS = v.ROOT
v.BIN = Path("/tmp/mock-xray")
v.active = lambda unit: True
v.proxy(s)
assert v.STATE.stat().st_mode & 0o777 == 0o600


def fleet_call(action, **fields):
    sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(dict(action=action, **fields)).encode()))
    with contextlib.redirect_stdout(io.StringIO()) as output:
        v.fleet(s)
    return output.getvalue()


report = json.loads(fleet_call("status"))
assert report["users"] == list(s["users"]) and "private" not in report and "key" not in report
assert "DONE" in fleet_call("add")
assert "user5" in s["users"]
assert "DONE" in fleet_call("revoke", user="user5")
assert "user5" not in s["users"]
v.remove(s, "ss")
assert "ss" not in s["protocols"]
v.remove(s, "proxy")
assert "users" not in json.loads(v.STATE.read_text())
assert not (v.ROOT / "xray.json").exists()
v.SWAPS = Path("/tmp/swaps")
v.SWAP = Path("/tmp/swapfile")
v.FSTAB = Path("/tmp/fstab")
v.FSTAB.write_text("# keep me\n")
v.SWAPS.write_text("Filename Type Size Used Priority\n/dev/x partition 1 0 -1\n")
v.swap()
assert not v.SWAP.exists()
v.SWAPS.write_text("Filename Type Size Used Priority\n")
v.swap()
assert ("swapon", v.SWAP) in commands
assert v.SWAP.stat().st_mode & 0o777 == 0o600
v.remove(s, "swap")
assert not v.SWAP.exists() and v.FSTAB.read_text().strip() == "# keep me"
v.monitor()
assert "OnCalendar=*:0/20" in (v.UNITS / "vps-health.timer").read_text()
s["monitor"] = True
v.remove(s, "monitor")
assert not (v.UNITS / "vps-health.timer").exists()
print("PASS")
