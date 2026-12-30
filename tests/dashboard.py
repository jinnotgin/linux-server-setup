"""Exercise the live HTTP boundary with an isolated fake SSH executable."""

import base64
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

server = Path(__file__).resolve().parents[1] / "dashboard/server.py"
with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    for filename in ("fleet-key", "dashboard.pass"):
        f = root / filename
        f.write_text("temporary-test-string-only")
        f.chmod(0o600)
    (root / "fleet.json").write_text(
        json.dumps(
            {
                name: {"ip": f"100.65.1.{port}", "port": port, "region": "Singapore"}
                for name, port in dict(sg1=1, null=2, markup=3, infinite=4, huge=5, slow=6).items()
            }
            | {"here": {"region": "Home", "local": True}}
        )
    )
    fake = root / "ssh"
    good_reply = dict(
        used=1, total=2, disk=3, load=0.1, uptime=4, services={}, users=["user1"], protocols=[], warp="Off"
    )
    markup = {**good_reply, "users": {"length": "<b>injected</b>"}}
    fake.write_text(f"""#!/bin/sh
read -r request
case "$*" in
*fleet@100.65.1.2*) echo null; exit ;;
*fleet@100.65.1.3*) echo '{json.dumps(markup)}'; exit ;;
*fleet@100.65.1.4*) echo '{json.dumps({**good_reply, "load": float("inf")})}'; exit ;;
*fleet@100.65.1.5*) exec yes ;;
*fleet@100.65.1.6*) exec sleep 30 ;;
esac
echo "$request" >>requests
case "$request" in
*status*) echo '{json.dumps(good_reply)}' ;;
*) echo DONE ;;
esac
""")
    fake.chmod(0o700)
    sudo = root / "sudo"
    sudo.write_text(f"""#!/bin/sh
read -r request
[ "$*" = "-n /usr/local/sbin/outpost fleet" ] && echo '{json.dumps(good_reply)}'
""")
    sudo.chmod(0o700)
    app = subprocess.Popen(
        [sys.executable, str(server), "--port", str(port)],
        cwd=root,
        env={**os.environ, "PATH": td + ":" + os.environ["PATH"]},
    )
    try:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), 0.1):
                    break
            except OSError:
                time.sleep(0.025)
        auth = {"Authorization": "Basic " + base64.b64encode(b"admin:temporary-test-string-only").decode()}

        def call(headers, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
            conn.request("POST" if body else "GET", "/api/manage" if body else "/api/nodes", body, headers)
            r = conn.getresponse()
            result = r.status, json.loads(r.read())
            conn.close()
            return result

        assert call({})[0] == 401
        fleet = {n["name"]: n for n in call(auth)[1]["nodes"]}
        # Bad or slow servers stay isolated from the healthy one.
        assert [name for name, n in fleet.items() if n["online"]] == ["sg1", "here"], fleet
        assert [name for name, n in fleet.items() if n.get("checking")] == ["slow"]
        assert fleet["sg1"]["users"] == ["user1"]
        cmd = json.dumps({"action": "add", "name": "sg1"})
        assert call(auth, cmd)[0] == 403
        good = {**auth, "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        assert call(good, cmd.replace("add", "shell"))[0] == 409
        assert call(good, cmd)[0] == 200
        assert [json.loads(x)["action"] for x in (root / "requests").read_text().splitlines()] == [
            "status",
            "add",
        ]
        print("PASS")
    finally:
        app.terminate()
        app.wait()

# Port claims are compared across reachable nodes by public IP and transport.
import importlib.util

spec = importlib.util.spec_from_file_location("console", server)
console = importlib.util.module_from_spec(spec)
spec.loader.exec_module(console)
console.nodes = ["first", "second", "udp", "old", "broken"]


def report(name):
    result = {"name": name}
    if name != "old":
        result["network"] = {
            "mode": "nat",
            "public": "203.0.113.1",
            "free": {},
            "ipv6_address": "2001:db8::" + str(console.nodes.index(name) + 1),
            "rows": [
                ["proxy", "udp" if name == "udp" else "tcp", 35023, 443],
                ["vless IPv6", "tcp", 8443, 8443],
                ["vless CDN", "tcp", 8443, 8443],
            ],
        }
    if name == "broken":
        del result["network"]["rows"]
    return result


console.status = report
a, b, c, d, e = console.inventory()
assert "second" in a["conflicts"][0] and "first" in b["conflicts"][0]
assert not c["conflicts"] and not d["conflicts"] and "network" not in e
print("Inventory PASS")
