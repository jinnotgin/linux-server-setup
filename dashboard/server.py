"""Loopback fleet console. Reach via SSH forwarding over the tailnet."""

import argparse
import base64
import concurrent.futures
import contextlib
import hmac
import ipaddress
import json
import logging
import math
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
pool = concurrent.futures.ThreadPoolExecutor(max_workers=32)
lock = threading.Lock()
jobs_lock = threading.Lock()
jobs = {}
WAIT = 4  # Seconds to wait before showing slow servers as still checking.
demo = {}
for i, (name, region, total, used) in enumerate(
    [
        ("sg-edge-01", "Singapore", 512, 198),
        ("tyo-edge-01", "Tokyo", 256, 207),
        ("fra-core-01", "Frankfurt", 1024, 352),
        ("sjc-edge-02", "San Jose", 512, 126),
        ("hkg-edge-01", "Hong Kong", 128, 78),
        ("lon-edge-01", "London", 512, 180),
    ]
):
    demo[name] = dict(
        network=dict(
            mode="nat" if i in (0, 1, 4) else "dual",
            public="203.0.113.8" if i in (0, 1, 4) else "198.51.100." + str(i + 10),
            udp=i != 4,
            ipv6=i != 1,
            tail="Running",
            rows=[["ssh", "tcp", 35022 + i * 10, 22], ["vision", "tcp", 35023 + i * 10, 2200]]
            + ([["hy2", "udp", 35023 + i * 10, 2200]] if i != 4 else []),
            free={"tcp": [f"{35024 + i * 10}→2201"], "udp": []} if i in (0, 1, 4) else {},
        ),
        region=region,
        ip="100.78.4." + str(11 + i),
        total=total,
        used=used,
        load=[0.08, 0.19, 0.03, 0.21, 0.12, 0.01][i],
        uptime=[906123, 468830, 2938882, 67483, 893941, 125923][i],
        disk=[28, 54, 31, 18, 42, 21][i],
        services={"vps-proxy": i != 1, "tailscaled": True, "vps-health.timer": True},
        protocols=["vision", "hy2"] if i != 4 else ["vision"],
        warp=["TCP", "Off", "TCP + UDP"][i % 3],
        users=["user" + str(n + 1) for n in range([6, 3, 8, 5, 2, 4][i])],
    )


def collect():
    """Return finished checks. A slow server keeps running without delaying others."""
    with jobs_lock:
        for name in nodes:
            job, started = jobs.get(name, (None, 0))
            # Reuse a check in progress or a late result, but never an old one.
            if not job or (job.done() and time.monotonic() - started > 30):
                jobs[name] = (pool.submit(status, name), time.monotonic())
        batch = {name: job for name, (job, _) in jobs.items()}
    concurrent.futures.wait(batch.values(), timeout=WAIT)
    results = []
    for name, job in batch.items():
        if job.done():
            results.append(dict(job.result()))
            with jobs_lock:
                if jobs.get(name, (None,))[0] is job:
                    del jobs[name]
        else:
            node = nodes[name]
            results.append(dict(name=name, region=node["region"], ip=node["ip"], online=False, checking=True))
    return results


def clean(data):
    """Accept only the expected fields. A compromised server controls this input."""

    def text(value):
        return isinstance(value, str) and len(value) <= 200

    def number(value):
        return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e12

    fields = ("used", "total", "disk", "load", "uptime")
    if not (
        isinstance(data, dict)
        and all(number(data.get(k)) for k in fields)
        and data["total"] > 0
        and isinstance(data.get("users"), list)
        and all(text(u) and re.fullmatch(r"user[0-9]+", u) for u in data["users"])
        and isinstance(data.get("protocols"), list)
        and all(map(text, data["protocols"]))
        and isinstance(data.get("services"), dict)
        and all(text(k) and type(v) is bool for k, v in data["services"].items())
        and text(data.get("warp"))
    ):
        raise ValueError("Unexpected status")
    return {k: data[k] for k in (*fields, "users", "protocols", "services", "warp", "network") if k in data}


def inventory():
    results = collect()
    claims = {}
    for node in results:
        node["conflicts"] = []
        net = node.get("network", {})
        try:
            if net:
                if (
                    not isinstance(net["mode"], str)
                    or not isinstance(net["public"], str)
                    or not isinstance(net["rows"], list)
                    or not isinstance(net["free"], dict)
                    or not isinstance(net.get("tail", ""), str)
                ):
                    raise ValueError()
                for service, kind, a, b in net["rows"]:
                    if (
                        not isinstance(service, str)
                        or kind not in ("tcp", "udp")
                        or type(a) is not int
                        or type(b) is not int
                    ):
                        raise ValueError()
                if not all(isinstance(items, list) for items in net["free"].values()):
                    raise ValueError()
            elif "network" in node:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            node.pop("network", None)
            continue
        if not net.get("public") or net.get("mode") == "tailscale":
            continue
        for service, transport, external, _ in net["rows"]:
            address = net["public"]
            if service.endswith(" IPv6"):
                address = net.get("ipv6_address")
            elif service.endswith(" CDN"):
                continue  # CDN edge ports are shared between hostnames.
            if not isinstance(address, str) or not address:
                continue
            key = (address.lower(), transport, external)
            claims.setdefault(key, []).append(node)
    for (_, transport, port), owners in claims.items():
        if len(owners) > 1:
            for node in owners:
                others = ", ".join(n["name"] for n in owners if n is not node)
                node["conflicts"].append(f"{port}/{transport} also on {others}")
    return results


def exchange(command, request, timeout, limit=256 * 1024):
    """Run a command with bounded time and output."""
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as process:

        def stop():
            # Local sudo runs as root, so this account may not signal it.
            with contextlib.suppress(PermissionError):
                process.kill()

        timer = threading.Timer(timeout, stop)
        timer.start()
        try:
            process.stdin.write(request.encode())
            process.stdin.close()
            reply = process.stdout.read(limit + 1)
            if len(reply) > limit or process.wait():
                raise ValueError("Command failed")
            return reply.decode().strip()
        finally:
            timer.cancel()
            stop()


def remote(name, request):
    node = nodes[name]
    action = request["action"]
    if args.demo:
        with lock:
            if name == "lon-edge-01":
                raise ValueError()
            if action == "add":
                node["users"].append("user" + str(1 + max(int(x[4:]) for x in node["users"])))
            if action == "revoke":
                if len(node["users"]) <= 1:
                    raise ValueError()
                node["users"].remove(request["user"])
            if action == "refresh":
                node["services"]["vps-proxy"] = True
            return dict(node, name=name, online=True)
    outpost = ["sudo", "-n", "/usr/local/sbin/outpost", "fleet"]
    command = (
        outpost
        if node.get("local")
        else [
            "ssh",
            "-F",
            "/dev/null",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oIdentitiesOnly=yes",
            "-oConnectTimeout=5",
            "-i",
            str(args.key),
            "-p",
            str(node.get("port")),
            "fleet@" + node["ip"],
            " ".join(outpost),
        ]
    )
    reply = exchange(command, json.dumps(request) + "\n", 12 if action == "status" else 40)
    if action == "status":
        return dict(clean(json.loads(reply)), name=name, ip=node["ip"], region=node["region"], online=True)
    if not reply.endswith("DONE"):
        raise ValueError()
    return {"ok": True}


def status(name):
    try:
        return remote(name, {"action": "status"})
    except Exception:  # Any malformed reply affects only its own row.
        return dict(name=name, region=nodes[name]["region"], ip=nodes[name]["ip"], online=False)


class Handler(BaseHTTPRequestHandler):
    def respond(self, code, data, mime="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        if code == 401:
            self.send_header("WWW-Authenticate", 'Basic realm="Outpost"')
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'none'",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if self.headers.get("Host") not in {f"127.0.0.1:{args.port}", f"localhost:{args.port}"}:
            self.respond(403, {})
            return False
        if not args.demo and not hmac.compare_digest(self.headers.get("Authorization", "").encode(), auth):
            self.respond(401, {})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path == "/api/nodes":
            self.respond(200, dict(demo=args.demo, nodes=inventory()))
        elif self.path in ("/", "/app.js", "/style.css"):
            filename, mime = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript"),
                "/style.css": ("style.css", "text/css"),
            }[self.path]
            self.respond(200, (HERE / filename).read_bytes(), mime)
        else:
            self.respond(404, {})

    def do_POST(self):
        if not self.authorized():
            return
        if (
            self.path != "/api/manage"
            or self.headers.get("Origin") != "http://" + self.headers["Host"]
            or self.headers.get("Content-Type") != "application/json"
        ):
            return self.respond(403, {})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 512:
                raise ValueError()
            req = json.loads(self.rfile.read(size))
            name, action = req["name"], req["action"]
            if name not in nodes or action not in ("refresh", "add", "revoke"):
                raise ValueError()
            command = {"action": action}
            if action == "revoke":
                if not re.fullmatch(r"user[0-9]+", req["user"]):
                    raise ValueError()
                command["user"] = req["user"]
            logging.info("requested %s %s %s", name, action, command.get("user", ""))
            remote(name, command)
            with jobs_lock:
                jobs.pop(name, None)  # Discard a check that began before the change.
            logging.info("completed %s %s", name, action)
            self.respond(200, {"ok": True})
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
            self.respond(409, {"error": "Request failed. Refresh before retrying."})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--inventory", type=Path, default=Path("fleet.json"))
    parser.add_argument("--key", type=Path, default=Path("fleet-key"))
    parser.add_argument("--password", type=Path, default=Path("dashboard.pass"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    nodes = demo
    if not args.demo:
        nodes = json.loads(args.inventory.read_text())
        remotes = any(not node.get("local") for node in nodes.values())
        for path in (args.password, args.key) if remotes else (args.password,):
            if path.stat().st_mode & 0o077:
                parser.error("Private files require mode 600")
        password = args.password.read_bytes().strip()
        if len(password) < 20:
            parser.error("Use a random password of at least 20 characters")
        auth = b"Basic " + base64.b64encode(b"admin:" + password)
        for name, node in nodes.items():
            valid = re.fullmatch(r"[a-zA-Z0-9._-]{1,48}", name) and isinstance(node["region"], str)
            if node.get("local"):
                if not valid or node["local"] is not True or {"ip", "port"} & set(node):
                    parser.error("A local entry needs only region and local")
                node["ip"] = "This server"
                continue
            if not (
                valid
                and ipaddress.ip_address(node["ip"]) in ipaddress.ip_network("100.64.0.0/10")
                and type(node["port"]) is int
                and 1 <= node["port"] <= 65535
            ):
                parser.error("Invalid tailnet inventory entry")
    print(f"Open http://127.0.0.1:{args.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
