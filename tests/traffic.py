"""Run real Xray clients against the test server and two distinct local endpoints."""

import json
import socket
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
            cmd = self.rfile.read(4)
            if cmd == bytes([5, 3, 0, 1]):
                self.rfile.read(6)
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay:
                    relay.bind(("127.0.0.1", 0))
                    relay.settimeout(5)
                    self.wfile.write(
                        bytes([5, 0, 0, 1, 127, 0, 0, 1]) + relay.getsockname()[1].to_bytes(2, "big")
                    )
                    data, addr = relay.recvfrom(2048)
                    assert data[:10] == bytes([0, 0, 0, 1, 1, 1, 1, 1, 0, 53])
                    relay.sendto(data[:12] + bytes([129]) + data[13:], addr)
                    self.rfile.read(1)
                return
            assert cmd == bytes([5, 1, 0, 1])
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
            {
                "port": 10000 + i,
                "listen": "127.0.0.1",
                "protocol": "socks",
                "settings": {"udp": True},
                "tag": tag,
            }
        )
        settings = {"address": "127.0.0.1", "port": port}
        obj = {"tag": tag, "protocol": proto, "settings": settings}
        key = s["users"]["user1"]["vless" if proto in v.REALITY else proto]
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
            if proto in v.REALITY:
                stream = {
                    "security": "reality",
                    "network": "raw",
                    "realitySettings": {
                        "fingerprint": "chrome",
                        "serverName": s["target"],
                        "publicKey": s["public"],
                        "shortId": s["sid"],
                    },
                }
                obj["protocol"] = "vless"
            if proto == "hy2":
                obj["protocol"] = "hysteria"
                settings.update(version=2)
                stream.update(network="hysteria", hysteriaSettings={"version": 2, "auth": key})
                stream["tlsSettings"]["alpn"] = ["h3"]
            elif proto == "vision":
                settings.update(id=key, encryption="none", flow="xtls-rprx-vision")
            elif proto in ("vless", "xreality"):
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
        v.udp_probe(40001)
        # Real Hysteria 2 UDP datagram through Xray to the local stand-in.
        v.udp_probe(10000 + list(v.profiles(s)).index(("hy2", 444, "warp")))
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
