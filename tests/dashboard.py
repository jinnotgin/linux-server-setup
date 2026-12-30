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
        json.dumps({"sg1": {"ip": "100.65.1.2", "port": 2222, "region": "Singapore"}})
    )
    fake = root / "ssh"
    fake.write_text("""#!/bin/sh
cat >>requests
case "$(tail -1 requests)" in
*status*) echo '{"services":{},"users":[]}' ;;
*) echo DONE ;;
esac
""")
    fake.chmod(0o700)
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
        auth = {
            "Authorization": "Basic " + base64.b64encode(b"admin:temporary-test-string-only").decode()
        }

        def call(headers, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST" if body else "GET", "/api/manage" if body else "/api/nodes", body, headers
            )
            r = conn.getresponse()
            result = r.status, json.loads(r.read())
            conn.close()
            return result

        assert call({})[0] == 401
        assert call(auth)[1]["nodes"][0]["online"]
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
            "rows": [["proxy", "udp" if name == "udp" else "tcp", 35023, 443]],
        }
    if name == "broken":
        del result["network"]["rows"]
    return result


console.status = report
a, b, c, d, e = console.inventory()
assert "second" in a["conflicts"][0] and "first" in b["conflicts"][0]
assert not c["conflicts"] and not d["conflicts"] and "network" not in e
print("Inventory PASS")
