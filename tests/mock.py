import contextlib
import io
import json
import socketserver
import ssl
import subprocess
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
s.update(
    warp_port=40001,
    warp_udp=True,
    shared=True,
    network=dict(
        mode="nat",
        public_ip="203.0.113.8",
        ssh_external=35022,
        tcp="35023-35027:21000",
        udp="35023-35024:21000",
    ),
)
s["mapping"] = v.allocate(s)
v.prepare(s)
assert len(v.published(s)) == 8
assert len(v.config(s)["inbounds"]) == 6
from urllib.parse import urlsplit

for link, (proto, local, route) in zip(v.links(s, "user1"), v.profiles(s)):
    uri = urlsplit(link)
    assert uri.port == s["mapping"][proto][0] and uri.port != local
    assert uri.hostname == s["host"]
    assert uri.username and uri.fragment.endswith(route)
    assert v.run("qrencode", "-t", "ANSIUTF8", capture=True, data=link)
tiny = {
    **s,
    "mapping": {},
    "protocols": ["vision", "hy2"],
    "network": {**s["network"], "tcp": "35023:2200", "udp": "35023:2200"},
}
tiny["mapping"] = v.allocate(tiny)
assert tiny["mapping"] == {"vision": [35023, 2200], "hy2": [35023, 2200]}
assert v.published(tiny) == {"22/tcp", "2200/tcp", "2200/udp"}
for override in (
    {"udp": ""},
    {"tcp": "35022:2222"},
    {"tcp": "35023:22"},
    {"tcp": "35023:2200,35024:2200"},
):
    try:
        v.allocate({**tiny, "network": {**tiny["network"], **override}})
    except ValueError:
        pass
    else:
        raise AssertionError(override)
bigger = {
    **tiny,
    "protocols": ["vision", "hy2", "ss"],
    "network": {**tiny["network"], "tcp": "35023-35024:2200", "udp": "35023-35024:2200"},
}
assert v.allocate(bigger)["ss"] == [35024, 2201]
assert v.network_report(bigger)["free"]["tcp"] == ["35024→2201"]
assert all(
    r.get("network") != "udp" or r["outboundTag"] == "reject"
    for r in v.config({**s, "warp_udp": False})["routing"]["rules"]
)
s.update(ipv6="::1", ipv6_port=8443)
cfg = v.config(s)
assert len(cfg["routing"]["rules"]) == 3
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


target = socketserver.ThreadingTCPServer(("127.0.0.1", 19443), Target)
threading.Thread(target=target.serve_forever, daemon=True).start()
for inbound in cfg["inbounds"]:
    if "realitySettings" in inbound.get("streamSettings", {}):
        inbound["streamSettings"]["realitySettings"]["target"] = "127.0.0.1:19443"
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
state = {"protocols": []}
v.STATE = Path("/tmp/admin.json")
account = {"admin": "demo", "public_key": Path("/tmp/test.pub").read_text(), "password": "mockpass"}
v.admin(account, state)
v.admin(account, state)  # A rerun after a later failure resumes the same account.
assert "sudo" in v.out("id", "demo")
v.active = lambda unit: False
real_run = v.run


def fake(*args, **kwargs):
    if args[0] == "systemctl":
        return
    if args[0] == "ss":
        return f":{s['ssh']} sshd"
    return real_run(*args, **kwargs)


v.run = fake
s["ssh"] = 22
v.ssh(s)
v.ssh(s, True)
assert "22/tcp" in v.published(s) and "port 22" in v.out("sshd", "-T").splitlines()
assert "passwordauthentication no" in v.out("sshd", "-T")


def await_listener(port):
    for _ in range(100):
        if any(
            line.split()[1].endswith(f":{port:04X}") and line.split()[3] == "0A"
            for line in Path("/proc/net/tcp").read_text().splitlines()[1:]
        ):
            return
        time.sleep(0.05)
    raise AssertionError(f"sshd unavailable on {port}")


nat_sshd = subprocess.Popen(["/usr/sbin/sshd", "-D"])
try:
    traffic.forward("tcp", 35022, 22)
    await_listener(22)
    assert (
        v.out(
            "ssh",
            "-p",
            "35022",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-i",
            "/tmp/test",
            "demo@127.0.0.1",
            "id",
            "-un",
        )
        == "demo"
    )
finally:
    nat_sshd.terminate()
    nat_sshd.wait()
s.pop("network")
s["mapping"] = {}
s["ssh"] = 2222
v.ssh(s)
assert "port 22\n" in v.out("sshd", "-T")
v.ssh(s, True)
assert "22/tcp" not in v.published(s)
assert "port 22\n" not in v.out("sshd", "-T")
# Real key authentication against the finalized sshd in this network namespace.
v.run("/usr/sbin/sshd")
await_listener(2222)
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
        return "ufw allow 22/tcp comment 'outpost'\nufw allow 8080/tcp\nufw allow 2222/tcp"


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
    with contextlib.redirect_stdout(io.StringIO()) as output:
        v.fleet(s, dict(action=action, **fields))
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
