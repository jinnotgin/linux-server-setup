import json
import subprocess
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
assert list(s["users"]) == ["user1", "user3", "user4"]
assert len(v.published(s)) == 9
assert len(list(v.links(s, "user1"))) == 6
for link in v.links(s, "user1"):
    assert v.run("qrencode", "-t", "ANSIUTF8", capture=True, data=link)
cfg = v.config(s)
assert len(cfg["routing"]["rules"]) == 6
v.write(Path("/tmp/server.json"), json.dumps(cfg))
v.run("/x", "run", "-test", "-config", "/tmp/server.json")
# Permit only the test endpoint on loopback in the isolated container.
cfg["outbounds"][0]["settings"] = {"firewall": [{"action": "allow", "ip": ["127.0.0.1/32"]}]}
v.write(Path("/tmp/server.json"), json.dumps(cfg))
server = subprocess.Popen(["/x", "run", "-config", "/tmp/server.json"])
try:
    time.sleep(1)
    assert server.poll() is None
    for proto, port, route in v.profiles(s):
        import socket

        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
    import traffic

    traffic.exercise(s)
    print(
        "Server RSS",
        next(x for x in Path(f"/proc/{server.pid}/status").read_text().splitlines() if "VmRSS" in x),
    )
finally:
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
