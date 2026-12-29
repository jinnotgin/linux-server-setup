"""Run real Xray clients against the test server and two distinct local endpoints."""

import json
import socketserver
import subprocess
import threading
import time
from pathlib import Path

import setup as v


class Endpoint(socketserver.StreamRequestHandler):
    def handle(self):
        label = b"direct"
        if self.server.server_address[1] == 40001:
            label = b"warp"
            assert self.rfile.read(1) == b"\x05"
            self.rfile.read(self.rfile.read(1)[0])
            self.wfile.write(b"\x05\x00")
            assert self.rfile.read(4) == b"\x05\x01\x00\x01"
            self.rfile.read(6)
            self.wfile.write(b"\x05\x00\x00\x01" + bytes(6))
        assert self.rfile.readline().startswith(b"GET ")
        self.wfile.write(
            b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(label)).encode() + b"\r\n\r\n" + label
        )


def exercise(s):
    for port in [18080, 40001]:
        service = socketserver.ThreadingTCPServer(("127.0.0.1", port), Endpoint)
        threading.Thread(target=service.serve_forever, daemon=True).start()
    cfg = {"inbounds": [], "outbounds": [], "routing": {"rules": []}}
    for i, (proto, port, route) in enumerate(v.profiles(s)):
        tag = str(i)
        cfg["inbounds"].append(
            {"port": 10000 + i, "listen": "127.0.0.1", "protocol": "socks", "tag": tag}
        )
        settings = {"address": "127.0.0.1", "port": port}
        obj = {"tag": tag, "protocol": proto, "settings": settings}
        key = s["users"]["user1"][proto]
        if proto == "ss":
            obj["protocol"] = "shadowsocks"
            settings.update(method=v.METHOD, password=s["psk"] + ":" + key)
        else:
            stream = {
                "security": "tls",
                "tlsSettings": {
                    "serverName": s["host"],
                    "certificates": [{"usage": "verify", "certificateFile": "/tmp/cert"}],
                },
            }
            if proto == "vless":
                settings.update(id=key, encryption="none")
                stream.update(network="xhttp", xhttpSettings={"path": s["path"]})
            else:
                settings.update(password=key)
            obj["streamSettings"] = stream
        cfg["outbounds"].append(obj)
        cfg["routing"]["rules"].append({"type": "field", "inboundTag": [tag], "outboundTag": tag})
    Path("/tmp/client.json").write_text(json.dumps(cfg))
    client = subprocess.Popen(
        ["/x", "run", "-config", "/tmp/client.json"],
        env={"SSL_CERT_FILE": "/tmp/cert", "GOMEMLIMIT": "24MiB"},
    )
    try:
        time.sleep(0.5)
        assert client.poll() is None
        for i, (proto, port, route) in enumerate(v.profiles(s)):
            print("Request", proto, route, flush=True)
            assert (
                v.out(
                    "curl",
                    "-fsS",
                    "--noproxy",
                    "",
                    "-m",
                    "5",
                    "--proxy",
                    f"socks5h://127.0.0.1:{10000 + i}",
                    "http://127.0.0.1:18080/",
                )
                == route
            )
    finally:
        client.terminate()
        client.wait()
