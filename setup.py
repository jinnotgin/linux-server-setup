#!/usr/bin/env python3
"""Small VPS manager for fresh Debian and Ubuntu hosts."""

import argparse
import base64
import fcntl
import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

ROOT = Path("/etc/vps-kit")
STATE = ROOT / "state.json"
UNITS = Path("/etc/systemd/system")
BIN = Path("/usr/local/bin/vps-xray")
SSH = Path("/etc/ssh/sshd_config.d/00-vps-kit.conf")
SWAP = Path("/vps-kit.swap")
FSTAB = Path("/etc/fstab")
SWAPS = Path("/proc/swaps")
VERSION = "26.12.22"
BUILDS = {
    "amd64": ("64", "70d9c5eaee8950b117c1a00ee118ae1e65d3bfd4217c7447a4b37b0cb9d7d34e"),
    "arm64": ("arm64-v8a", "8285bb6947cd549abdee391ec022860bdf1230a410b4fc57bd2ecbedbe9c4bd6"),
}
PORTS = {"vless": 443, "trojan": 8443, "ss": 8388}
METHOD = "2022-blake3-aes-128-gcm"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def run(*args, data=None, capture=False):
    return subprocess.run(
        list(map(str, args)),
        input=data,
        text=True,
        check=True,
        stdout=subprocess.PIPE if capture else None,
    ).stdout


def out(*args):
    return run(*args, capture=True).strip()


def active(unit):
    return subprocess.call(["systemctl", "is-active", "--quiet", unit]) == 0


def write(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(content)
    os.chmod(f.name, mode)
    os.replace(f.name, path)


def save(s):
    write(STATE, json.dumps(s, indent=2) + "\n")


def apt(*packages):
    run("apt-get", "-y", "--no-install-recommends", "install", *packages)


def swap():
    if len(SWAPS.read_text().splitlines()) > 1:
        return
    fstab = FSTAB
    require(
        not SWAP.exists() and str(SWAP) not in fstab.read_text(), "Inspect inactive vps-kit swap first"
    )
    require(shutil.disk_usage("/").free > 1536 * 1024**2, "Need 1.5 GiB free for swap and packages")
    SWAP.touch(mode=0o600, exist_ok=False)
    try:
        run("dd", "if=/dev/zero", "of=" + str(SWAP), "bs=1M", "count=512", "status=none")
        run("mkswap", SWAP)
        run("swapon", SWAP)
    except Exception:
        SWAP.unlink()
        raise
    with fstab.open("a") as f:
        f.write(f"\n{SWAP} none swap sw 0 0 # vps-kit\n")


def published(s):
    ports = set()
    if s.get("ssh"):
        ports.add(str(s["ssh"]) + "/tcp")
    if not s.get("locked"):
        ports.add("22/tcp")
    if s.get("tailscale"):
        ports.update(["40000/udp", "41641/udp"])
    for proto in s.get("protocols", []):
        for offset in [0, 1] if s.get("warp") else [0]:
            port = str(PORTS[proto] + offset)
            ports.add(port + "/tcp")
            if proto == "ss":
                ports.add(port + "/udp")
    return ports


def firewall(s):
    if not s.get("firewall"):
        return
    # Change only rules carrying our comment. Never delete a pre-existing allow.
    listing = out("ufw", "show", "added")
    owned = set(
        re.findall(r"^ufw allow (\d+/(?:tcp|udp)) comment '?vps-kit'?\s*$", listing, re.MULTILINE)
    )
    wanted = published(s)
    for port in sorted(wanted - owned):
        if not re.search(r"^ufw allow " + re.escape(port) + r"( |$)", listing, re.MULTILINE):
            run("ufw", "allow", port, "comment", "vps-kit")
    for port in sorted(owned - wanted):
        run("ufw", "--force", "delete", "allow", port)
    run("ufw", "default", "deny", "incoming")
    run("ufw", "--force", "enable")


def admin(c):
    name = c["admin"]
    require(re.fullmatch("[a-z][a-z0-9_-]{0,30}", name) and name != "root", "Invalid admin")
    key = c["public_key"].strip()
    require(
        "\n" not in key and key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")),
        "Provide one SSH public key",
    )
    run("ssh-keygen", "-l", "-f", "-", data=key + "\n")
    password = c.get("password") or getpass.getpass("New sudo password: ")
    require(password and "\n" not in password and ":" not in password, "Invalid password")
    home = Path("/home") / name
    require(not home.exists() and not home.is_symlink(), "Choose a new account")
    run("useradd", "-m", "-U", "-s", "/bin/bash", "-G", "sudo", name)
    run("chpasswd", data=name + ":" + password + "\n")
    # Install as the user to avoid following user-controlled links as root.
    run("runuser", "-u", name, "--", "mkdir", "-m700", "-p", home / ".ssh")
    run("runuser", "-u", name, "--", "tee", home / ".ssh/authorized_keys", data=key + "\n", capture=True)


def ssh(s, lock=False):
    port = s["ssh"]
    old = SSH.read_text() if SSH.exists() else None
    settings = f"Port {port}\nPubkeyAuthentication yes\n"
    if lock:
        settings += "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
    else:
        settings += "Port 22\n"
    sock = active("ssh.socket")

    def restart():
        run("systemctl", "daemon-reload")
        if sock:
            run("systemctl", "restart", "ssh.socket")
        run("systemctl", "restart", "ssh.service")

    try:
        write(SSH, settings)
        run("sshd", "-t")
        effective = out("sshd", "-T").splitlines()
        require(
            f"port {port}" in effective and "pubkeyauthentication yes" in effective,
            "SSH include overridden",
        )
        if lock:
            require(
                all(x in effective for x in settings.lower().splitlines())
                and "port 22" not in effective,
                "Conflicting sshd settings",
            )
        restart()
        listeners = out("ss", "-Hlnpt")
        require(
            f":{port} " in listeners and (not lock or ":22 " not in listeners), "Check SSH listeners"
        )
    except Exception:
        if old is None:
            SSH.unlink(missing_ok=True)
        else:
            write(SSH, old)
        restart()
        raise
    s["locked"] = lock


def install_core():
    arch, digest = BUILDS[out("dpkg", "--print-architecture")]
    with tempfile.TemporaryDirectory(dir=BIN.parent) as d:
        archive = Path(d) / "core.zip"
        run(
            "curl",
            "-fsSL",
            "--retry",
            "2",
            "-o",
            archive,
            f"https://github.com/XTLS/Xray-core/releases/download/v{VERSION}/Xray-linux-{arch}.zip",
        )
        require(out("sha256sum", archive).split()[0] == digest, "Xray checksum mismatch")
        with zipfile.ZipFile(archive) as z:
            z.extract("xray", d)
        exe = Path(d) / "xray"
        exe.chmod(0o755)
        os.replace(exe, BIN)


def psk():
    return base64.b64encode(secrets.token_bytes(16)).decode()


def add(s, count):
    require(type(count) is int and 1 <= count <= 500, "Choose 1–500 credentials")
    for _ in range(count):
        name = "user" + str(s.get("next", 1))
        s["next"] = s.get("next", 1) + 1
        s.setdefault("users", {})[name] = {
            "vless": str(uuid.uuid4()),
            "trojan": secrets.token_hex(24),
            "ss": psk(),
        }
        print("Created", name)


def profiles(s):
    for proto in s["protocols"]:
        for warp in range(1 + int(s.get("warp", False))):
            yield proto, PORTS[proto] + warp, "warp" if warp else "direct"


def config(s):
    inbounds, rules = [], []
    outs = [{"protocol": "freedom", "tag": "direct"}, {"protocol": "blackhole", "tag": "reject"}]
    if s.get("warp"):
        outs.append(
            {"protocol": "socks", "tag": "warp", "settings": {"address": "127.0.0.1", "port": 40001}}
        )
    for proto, port, route in profiles(s):
        tag = proto + "-" + route
        clients = [
            dict(email=n + "@vps.local", **{"id" if proto == "vless" else "password": u[proto]})
            for n, u in s["users"].items()
        ]
        obj = {"tag": tag, "port": port, "protocol": proto, "settings": {"clients": clients}}
        if proto == "ss":
            obj.update(protocol="shadowsocks")
            obj["settings"].update(method=METHOD, password=s["psk"], network="tcp,udp")
        else:
            cert = {
                "certificate": Path(s["cert"]).read_text().splitlines(),
                "key": Path(s["key"]).read_text().splitlines(),
            }
            stream = {"security": "tls", "tlsSettings": {"certificates": [cert]}}
            if proto == "vless":
                obj["settings"]["decryption"] = "none"
                stream.update(network="xhttp", xhttpSettings={"path": s["path"]})
            obj["streamSettings"] = stream
        inbounds.append(obj)
        if route == "warp":
            rules.append(
                {"type": "field", "inboundTag": [tag], "network": "udp", "outboundTag": "reject"}
            )
            rules.append({"type": "field", "inboundTag": [tag], "outboundTag": "warp"})
    return {
        "log": {"loglevel": "warning"},
        "inbounds": inbounds,
        "outbounds": outs,
        "routing": {"rules": rules},
    }


def links(s, name):
    user = s["users"][name]
    host = s["host"]
    for proto, port, route in profiles(s):
        auth = user[proto]
        query = ""
        if proto == "ss":
            from urllib.parse import quote

            auth = METHOD + ":" + quote(s["psk"] + ":" + auth, safe="")
        else:
            query = "?security=tls&sni=" + host
            query += (
                "&type=xhttp&mode=auto&path=%2F" + s["path"][1:] if proto == "vless" else "&type=tcp"
            )
        yield f"{proto}://{auth}@{host}:{port}{query}#{name}-{proto}-{route}"


def unit(name, body):
    write(UNITS / name, body, 0o644)
    run("systemctl", "daemon-reload")


def proxy(s):
    path = ROOT / "xray.json"
    candidate = ROOT / "candidate.json"
    write(candidate, json.dumps(config(s)))
    run(BIN, "run", "-test", "-config", candidate)
    unit(
        "vps-proxy.service",
        """[Unit]
Description=VPS proxy
After=network.target
[Service]
DynamicUser=yes
LoadCredential=xray.json:/etc/vps-kit/xray.json
ExecStart=/usr/local/bin/vps-xray run -config %d/xray.json
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
Environment=GOMEMLIMIT=32MiB
Restart=on-failure
RestartSec=5
[Install]
WantedBy=multi-user.target
""",
    )
    previous = path.read_text() if path.exists() else None
    os.replace(candidate, path)
    try:
        run("systemctl", "enable", "vps-proxy")
        run("systemctl", "restart", "vps-proxy")
        time.sleep(1)
        require(active("vps-proxy"), "Xray failed, inspect journalctl -u vps-proxy")
    except Exception:
        if previous:
            write(path, previous)
            run("systemctl", "restart", "vps-proxy")
        else:
            run("systemctl", "disable", "--now", "vps-proxy")
            path.unlink()
        raise
    save(s)


def vendor(package, distro, codename):
    if package == "tailscale":
        url = "https://pkgs.tailscale.com/stable/" + distro
        source = url + " " + codename + " main"
        key = url + "/" + codename + ".noarmor.gpg"
        digest = "3e03dacf222698c60b8e2f990b809ca1b3e104de127767864284e6c228f1fb39"
        suffix = ".gpg"
    else:
        source = "https://pkg.cloudflareclient.com/ " + codename + " main"
        key = "https://pkg.cloudflareclient.com/pubkey.gpg"
        digest = "0f37fc298c98e88ee3c0ee68c95b69f1dba9eb477abe3167e13982105911264d"
        suffix = ".asc"
    dest = Path("/usr/share/keyrings/vps-" + package + suffix)
    tmp = ROOT / "key.tmp"
    run("curl", "-fsSL", key, "-o", tmp)
    require(out("sha256sum", tmp).split()[0] == digest, "Check vendor key rotation")
    shutil.copyfile(tmp, dest)
    dest.chmod(0o644)
    write(
        Path("/etc/apt/sources.list.d/vps-" + package + ".list"),
        f"deb [signed-by={dest}] {source}\n",
        0o644,
    )
    run("apt-get", "update")
    apt(package)


def warp_setup(distro, codename):
    if not shutil.which("warp-cli"):
        vendor("cloudflare-warp", distro, codename)
    run("systemctl", "enable", "--now", "warp-svc")
    cli = ["warp-cli", "--accept-tos"]
    if subprocess.call(cli + ["registration", "show"], stdout=subprocess.DEVNULL):
        run(*cli, "registration", "new")
    run(*cli, "mode", "proxy")
    run(*cli, "proxy", "port", "40001")
    run(*cli, "connect")
    for _ in range(12):
        if warp_ok():
            return
        time.sleep(2)
    raise ValueError("Cannot confirm WARP egress. Check warp-cli status")


def warp_ok():
    result = subprocess.run(
        [
            "curl",
            "-fsS",
            "--max-time",
            "6",
            "--noproxy",
            "",
            "--proxy",
            "socks5h://127.0.0.1:40001",
            "https://www.cloudflare.com/cdn-cgi/trace",
        ],
        check=False,
        stdout=subprocess.PIPE,
        text=True,
    )
    return bool(re.search("^warp=(on|plus)$", result.stdout, re.MULTILINE))


def check(s):
    issues = []
    for feature, service in [("ssh", "ssh"), ("protocols", "vps-proxy"), ("tailscale", "tailscaled")]:
        if s.get(feature) and not active(service):
            issues.append(service)
    if s.get("ssh") and f":{s['ssh']} " not in out("ss", "-Hlnpt"):
        issues.append("SSH port")
    if (
        s.get("tailscale")
        and json.loads(out("tailscale", "status", "--json"))["BackendState"] != "Running"
    ):
        issues.append("tailnet")
    if s.get("warp") and not warp_ok():
        issues.append("WARP")
    listeners = out("ss", "-Hlnpt")
    for proto, port, _ in profiles(s):
        if not re.search(rf":{port} .*vps-xray", listeners):
            issues.append(proto + str(port))
    if issues:
        raise ValueError("Unhealthy: " + ", ".join(issues))
    if s.get("heartbeat"):
        run(
            "curl",
            "-fsS",
            "--max-time",
            "15",
            "-o",
            "/dev/null",
            "--config",
            "-",
            data='url = "' + s["heartbeat"] + '"\n',
        )
    print("OK", Path("/proc/uptime").read_text().split()[0], "seconds uptime")


def monitor():
    write(ROOT / "check.py", Path(__file__).read_text())
    unit(
        "vps-health.service",
        """[Unit]
Description=Check VPS services
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /etc/vps-kit/check.py check
TimeoutStartSec=90
""",
    )
    unit(
        "vps-health.timer",
        """[Unit]
Description=Check VPS every twenty minutes
[Timer]
OnCalendar=*:0/20
Persistent=true
[Install]
WantedBy=timers.target
""",
    )
    run("systemctl", "enable", "--now", "vps-health.timer")


def remove(s, what):
    if what == "swap":
        fstab = FSTAB
        line = f"{SWAP} none swap sw 0 0 # vps-kit\n"
        require(line in fstab.read_text() and SWAP.is_file(), "No managed swap file")
        run("swapoff", SWAP)
        write(fstab, fstab.read_text().replace(line, ""), fstab.stat().st_mode & 0o777)
        SWAP.unlink()
        return
    if what == "monitor":
        require(s.get("monitor"), "Monitor not installed")
        run("systemctl", "disable", "--now", "vps-health.timer")
        for name in ["vps-health.timer", "vps-health.service"]:
            (UNITS / name).unlink(missing_ok=True)
        (ROOT / "check.py").unlink(missing_ok=True)
        s.pop("heartbeat", None)
        s.pop("monitor")
    elif what == "warp":
        require(s.get("warp"), "WARP profiles not enabled")
        s["warp"] = False
        proxy(s)
        run("warp-cli", "disconnect")
    elif what == "tailscale":
        require(s.get("tailscale"), "Tailscale not managed")
        run("tailscale", "set", "--ssh=false", "--relay-server-port=")
        s.pop("tailscale")
    elif what in PORTS and len(s["protocols"]) > 1:
        s["protocols"].remove(what)
        proxy(s)
    else:
        require(
            s["protocols"] and (what == "proxy" or what in s["protocols"]),
            "Unknown or inactive component",
        )
        run("systemctl", "disable", "--now", "vps-proxy")
        (UNITS / "vps-proxy.service").unlink(missing_ok=True)
        BIN.unlink(missing_ok=True)
        for name in ["candidate.json", "xray.json"]:
            (ROOT / name).unlink(missing_ok=True)
        for key in ["users", "psk", "path", "warp", "host", "cert", "key"]:
            s.pop(key, None)
        s["protocols"] = []
    save(s)
    run("systemctl", "daemon-reload")
    firewall(s)


def yes(question, default=False):
    reply = input(question + (" [Y/n] " if default else " [y/N] ")).strip().lower()
    return reply == "y" or reply == "yes" or (not reply and default)


def prompt(s):
    c = {"update": yes("Upgrade installed packages?", True), "swap": yes("Add swap if missing?", True)}
    if not s.get("ssh") and yes("Create sudo admin and stage key-only SSH?", True):
        c.update(
            admin=input("New admin name: ").strip(),
            public_key=input("SSH public key: "),
            ssh=int(input("New SSH port [2222]: ") or 2222),
        )
    if not s.get("firewall"):
        c["firewall"] = yes("Enable UFW with inbound deny on this fresh server?", True)
    if not s.get("tailscale"):
        c["tailscale"] = yes("Enable Tailscale SSH and peer relay?")
    if yes("Configure proxy services?"):
        c["protocols"] = input(
            "Enabled protocols, space separated [vless] (vless trojan ss): "
        ).split() or ["vless"]
        c["host"] = input("Public DNS name: ").strip()
        if set(c["protocols"]) - {"ss"}:
            c.update(cert=input("Fullchain PEM path: "), key=input("Private key PEM path: "))
        if not s["protocols"]:
            c["count"] = int(input("How many credentials? [1] ") or 1)
        c["warp"] = yes(
            "Add WARP TCP profiles and accept Cloudflare terms? (dedicated client only)",
            s.get("warp", False),
        )
    if not s.get("monitor") and yes("Check services every 20 minutes?", True):
        c.update(monitor=True, heartbeat=input("HTTPS success heartbeat URL (blank for journal only): "))
    require(yes("Apply selected changes?"), "Cancelled")
    return c


def apply(s, c, distro, codename):
    flags = {"swap", "update", "tailscale", "warp", "monitor", "firewall"}
    require(
        not set(c)
        - flags
        - {
            "tailscale_key_file",
            "protocols",
            "admin",
            "password",
            "ssh",
            "public_key",
            "count",
            "host",
            "cert",
            "key",
            "heartbeat",
        },
        "Unknown config field",
    )
    require(all(type(c.get(k, False)) is bool for k in flags), "Expected boolean option")
    if "ssh" in c and s.get("ssh"):
        require(
            c["ssh"] == s["ssh"] and c.get("admin") == s["admin"],
            "Existing SSH account or port differs. Change manually from a recovery session.",
        )
        c = {k: val for k, val in c.items() if k != "ssh"}
    if "ssh" in c:
        port = c["ssh"]
        require(
            not s.get("ssh")
            and type(port) is int
            and 1024 <= port <= 65535
            and port not in {8388, 8389, 8443, 8444, 40001},
            "Choose an unused SSH port",
        )
        require(not out("ss", "-Hlnt", "sport", "=", str(port)), "SSH port busy")
        require("admin" in c and "public_key" in c, "SSH requires admin and public_key")
        require(":22 " in out("ss", "-Hlnpt"), "Expected SSH on 22 before staging")
    if c.get("firewall") and not s.get("ssh"):
        require(":22 " in out("ss", "-Hlnpt"), "Expected standard SSH port before enabling UFW")
    if c.get("heartbeat"):
        require(re.fullmatch(r"https://[a-zA-Z0-9./_?=&:%+-]+", c["heartbeat"]), "Invalid heartbeat")
    if "protocols" in c:
        p = c["protocols"]
        require(
            isinstance(p, list) and p and len(set(p)) == len(p) and set(p) <= PORTS.keys(),
            "Invalid protocols",
        )
        require(re.fullmatch(r"[A-Za-z0-9.-]+", c["host"]), "Expected DNS hostname")
        if set(p) - {"ss"}:
            for k in ["cert", "key"]:
                require(Path(c[k]).is_absolute() and Path(c[k]).is_file(), "Supply absolute PEM paths")
    if "protocols" not in c:
        require(not c.get("warp"), "Select protocols for WARP")
    if c.get("swap", True):
        swap()
    run("apt-get", "update")
    if c.get("update"):
        run("apt-get", "-y", "--no-remove", "upgrade")
    apt("ca-certificates", "curl", "iproute2")
    if c.get("firewall"):
        apt("ufw")
        s["firewall"] = True
    if "ssh" in c:
        apt("openssh-server", "sudo")
        admin(c)
        s.update(ssh=c["ssh"], admin=c["admin"])
        firewall(s)
        ssh(s)
        print(
            f"Keep this session open. Test ssh -p {s['ssh']} {s['admin']}@HOST then run finalize-ssh with sudo."
        )
    save(s)
    firewall(s)
    if c.get("tailscale"):
        if not shutil.which("tailscale"):
            vendor("tailscale", distro, codename)
        run("systemctl", "enable", "--now", "tailscaled")
        status = subprocess.run(
            ["tailscale", "status", "--json"], check=False, text=True, stdout=subprocess.PIPE
        )
        if status.returncode or json.loads(status.stdout or "{}").get("BackendState") != "Running":
            extra = []
            if c.get("tailscale_key_file"):
                auth = Path(c["tailscale_key_file"])
                require(
                    auth.is_absolute() and auth.stat().st_mode & 0o077 == 0,
                    "Use a private auth key file",
                )
                extra.append("--auth-key=file:" + str(auth))
            run("tailscale", "up", *extra)
        run("tailscale", "set", "--ssh=true", "--relay-server-port=40000")
        s["tailscale"] = True
        save(s)
        firewall(s)
    if c.get("protocols"):
        apt("qrencode")
        install_core()
        if c.get("warp"):
            warp_setup(distro, codename)
        if not s["protocols"]:
            s.update(psk=psk(), path="/" + secrets.token_hex(12))
            add(s, c.get("count", 1))
        s.update(protocols=c["protocols"], host=c["host"], warp=c.get("warp", False))
        if set(s["protocols"]) - {"ss"}:
            s.update(cert=c["cert"], key=c["key"])
        proxy(s)
        firewall(s)
    if c.get("monitor"):
        monitor()
        s.update(monitor=True, heartbeat=c.get("heartbeat", ""))
    save(s)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?")
    parser.add_argument("value", nargs="?")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    require(
        sys.platform == "linux" and os.getuid() == 0 and Path("/run/systemd/system").exists(),
        "Run as root on a Linux systemd host",
    )
    release = dict(
        line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line
    )
    distro, code = (release[k].strip('"') for k in ["ID", "VERSION_CODENAME"])
    require(
        (distro, code)
        in [("debian", "bookworm"), ("debian", "trixie"), ("ubuntu", "jammy"), ("ubuntu", "noble")],
        "Supported: Debian 12/13 and Ubuntu 22.04/24.04",
    )
    os.umask(0o022)
    os.environ.update(
        LC_ALL="C",
        DEBIAN_FRONTEND="noninteractive",
        PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    )
    ROOT.mkdir(mode=0o700, exist_ok=True)
    ROOT.chmod(0o700)
    lock = (ROOT / "lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    s = json.loads(STATE.read_text()) if STATE.exists() else {"protocols": []}
    action, value = args.action, args.value
    if args.config:
        require(
            not action and args.config.stat().st_mode & 0o077 == 0, "Use --config alone with chmod 600"
        )
        c = json.loads(args.config.read_text())
        require("ssh" not in c or c.get("password"), "Provide sudo password in private config")
        apply(s, c, distro, code)
        return
    if not action:
        print("Enabled protocols:", *s["protocols"], "\nUsers:", *s.get("users", {}))
        action = (
            input("setup / finalize-ssh / add / revoke / qr / refresh / check / remove [setup]: ")
            or "setup"
        )
    if action == "setup":
        apply(s, prompt(s), distro, code)
    elif action == "finalize-ssh":
        require(
            s.get("ssh")
            and os.getenv("SUDO_USER") == s["admin"]
            and os.getenv("SSH_CONNECTION", "").split()[-1:] == [str(s["ssh"])],
            "Use new admin session and sudo --preserve-env=SSH_CONNECTION",
        )
        ssh(s, True)
        save(s)
        firewall(s)
    elif action == "check":
        check(s)
    elif action == "remove":
        remove(
            s,
            value
            or input(
                "Remove proxy (all credentials), vless, trojan, ss, warp, tailscale features, swap or monitor: "
            ),
        )
    elif action in ("add", "revoke", "refresh", "qr"):
        require(s["protocols"], "No proxy installed")
        if action == "add":
            add(s, int(value or input("Number to add: ")))
        if action in ("revoke", "qr"):
            name = value or input("Credential name: ")
            if action == "qr":
                for link in links(s, name):
                    print(link, flush=True)
                    run("qrencode", "-t", "ANSIUTF8", data=link)
                return
            require(len(s["users"]) > 1, "Use remove proxy to revoke all")
            del s["users"][name]
        proxy(s)
        firewall(s)
    else:
        parser.error("Unknown action")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
