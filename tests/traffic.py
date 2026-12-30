"""Run real Xray clients against the test server and two distinct local endpoints."""

import json
import socket
import socketserver
import subprocess
import threading
import time
from pathlib import Path

import setup as v


def forward(kind, public, local):
    """Loopback port translation inside an isolated container."""
    import select

    if kind == "tcp":

        class Pipe(socketserver.BaseRequestHandler):
            def handle(self):
                with socket.create_connection(("127.0.0.1", local)) as upstream:
                    endpoints = [self.request, upstream]
                    while True:
                        sockets = select.select(endpoints, [], [], 12)[0]
                        if not sockets:
                            return
                        for src in sockets:
                            try:
                                data = src.recv(65536)
                                if not data:
                                    return
                                endpoints[1 - endpoints.index(src)].sendall(data)
                            except OSError:
                                return

        server = socketserver.ThreadingTCPServer(("127.0.0.1", public), Pipe)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
    else:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", public))

        def relay():
            remote = ("127.0.0.1", local)
            peers = {}
            while True:
                for src in select.select([sock, *peers.values()], [], [])[0]:
                    if src == sock:
                        data, client = sock.recvfrom(65535)
                        if client not in peers:
                            peers[client] = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                            peers[client].connect(remote)
                        peers[client].send(data)
                    else:
                        client = next(c for c, u in peers.items() if u == src)
                        sock.sendto(src.recv(65535), client)

        threading.Thread(target=relay, daemon=True).start()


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
    for proto, (external, internal) in s["mapping"].items():
        for kind in v.transports(proto):
            forward(kind, external, internal)
    for port in [18080, 40001]:
        service = socketserver.ThreadingTCPServer(("127.0.0.1", port), Endpoint)
        threading.Thread(target=service.serve_forever, daemon=True).start()
    paths = list(v.profiles(s))
    paths.extend((p, s["ipv6_port"], r) for p, _, r in v.profiles(s) if p in ("hy2", "vless"))
    cfg = {"inbounds": [], "outbounds": [], "routing": {"rules": []}}
    for i, (proto, port, route) in enumerate(paths):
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
        settings = {"address": "127.0.0.1", "port": s["mapping"][proto][0]}
        if port == s["ipv6_port"]:
            settings.update(address=s["ipv6"], port=port)
        obj = {"tag": tag, "protocol": proto, "settings": settings}
        user = s["users"]["user1"]
        if route == "warp" and s.get("shared"):
            user = user["warp"]
        key = user["vless" if proto in v.REALITY else proto]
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
        v.udp_probe(10000 + list(v.profiles(s)).index(("hy2", s["mapping"]["hy2"][1], "warp")))
        for i, (proto, port, route) in enumerate(paths):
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
