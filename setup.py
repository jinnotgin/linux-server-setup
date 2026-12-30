#!/usr/bin/env python3
"""Outpost manager for Debian and Ubuntu hosts."""

import argparse
import base64
import fcntl
import getpass
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

KIT = "outpost"
ROOT = Path("/etc") / KIT
STATE = ROOT / "state.json"
UNITS = Path("/etc/systemd/system")
BIN = Path("/usr/local/bin/vps-xray")
SSH = Path(f"/etc/ssh/sshd_config.d/00-{KIT}.conf")
SWAP = Path(f"/{KIT}.swap")
FSTAB = Path("/etc/fstab")
SWAPS = Path("/proc/swaps")
VERSION = "26.12.22"
BUILDS = {
    "amd64": ("64", "70d9c5eaee8950b117c1a00ee118ae1e65d3bfd4217c7447a4b37b0cb9d7d34e"),
    "arm64": ("arm64-v8a", "8285bb6947cd549abdee391ec022860bdf1230a410b4fc57bd2ecbedbe9c4bd6"),
}
REALITY = {"vision", "xreality"}
TLS = {"vless", "hy2", "trojan"}
PORTS = {"vision": 10443, "xreality": 11443, "hy2": 8443, "vless": 8443, "trojan": 9443, "ss": 8388}
TEMP = ".outpost-"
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


def service_up(unit):
    # Ubuntu 24.04 starts ssh.service on the first connection to ssh.socket.
    return active(unit) or (unit == "ssh" and active("ssh.socket"))


def write(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=TEMP, mode="w", delete=False) as f:
        try:
            f.write(content)
            f.flush()
            os.chmod(f.name, mode)
            os.replace(f.name, path)
        except BaseException:
            os.unlink(f.name)
            raise


def save(s):
    write(STATE, json.dumps(s, indent=2) + "\n")


def apt_get(*args):
    # First-boot upgrades often hold the lock. Keep local config files on upgrade.
    run(
        "apt-get",
        "-y",
        "-o",
        "DPkg::Lock::Timeout=300",
        "-o",
        "Dpkg::Options::=--force-confdef",
        "-o",
        "Dpkg::Options::=--force-confold",
        *args,
    )


def apt_update():
    # DPkg::Lock::Timeout does not cover the package list lock.
    lists = Path("/var/lib/apt/lists/lock")
    for _ in range(60 if lists.exists() else 0):
        with lists.open("a") as f:
            try:
                fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                print("Waiting for another package update to finish")
                time.sleep(5)
    apt_get("update")


def apt(*packages):
    apt_get("--no-install-recommends", "install", *packages)


def swap():
    if len(SWAPS.read_text().splitlines()) > 1:
        return
    fstab = FSTAB
    require(not SWAP.exists() and str(SWAP) not in fstab.read_text(), "Inspect inactive Outpost swap first")
    require(shutil.disk_usage("/").free > 1536 * 1024**2, "Need 1.5 GiB free for swap and packages")
    SWAP.touch(mode=0o600, exist_ok=False)
    try:
        run("dd", "if=/dev/zero", "of=" + str(SWAP), "bs=1M", "count=512", "status=none")
        run("mkswap", SWAP)
        run("swapon", SWAP)
    except BaseException:
        SWAP.unlink()
        raise
    with fstab.open("a") as f:
        f.write(f"\n{SWAP} none swap sw 0 0 # {KIT}\n")


def pool(spec):
    """Expand public:local and publicStart-publicEnd:localStart entries."""
    ports = {}
    for item in spec.split(",") if spec else []:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?(?::(\d+))?", item.strip())
        require(m, "Expected 35023-35027:2000 or 35023:2000")
        start = int(m[1])
        end = int(m[2] or start)
        local = int(m[3] or start)
        require(
            1 <= start <= end <= 65535
            and 1 <= local <= 65535 - end + start
            and len(ports) + end - start < 1024,
            "Invalid port range (maximum 1024)",
        )
        for public in range(start, end + 1):
            require(public not in ports and local not in ports.values(), "Overlapping port mappings")
            ports[public] = local
            local += 1
    return ports


def transports(proto):
    return ("tcp", "udp") if proto == "ss" else ("udp",) if proto == "hy2" else ("tcp",)


def nat(s):
    return s.get("network", {}).get("mode") == "nat"


def relay(s):
    return s.get("network", {}).get("relay", 0 if nat(s) else 40000) if s.get("tailscale") else 0


def reserved(s):
    return {
        "tcp": {
            22,
            s.get("ssh", s.get("network", {}).get("ssh_internal", 22)),
            s.get("warp_port", 40001),
        },
        "udp": {relay(s), 41641},
    }


def extra_ipv6(s):
    return s.get("ipv6") and nat(s)


def allocate(s):
    net = s.get("network", {})
    require(
        net.get("mode", "dedicated") in ("dedicated", "nat", "ipv6", "dual", "tailscale"),
        "Invalid network mode",
    )
    require(
        not set(net) - {"mode", "tcp", "udp", "ssh_external", "ssh_internal", "relay", "public_ip"},
        "Unknown network option",
    )
    require(
        nat(s) or not set(net).intersection({"tcp", "udp", "ssh_external", "ssh_internal"}),
        "Forwarded ports require NAT mode",
    )
    ssh = s.get("ssh", net.get("ssh_internal", 22))
    external = net.get("ssh_external", ssh)
    for port in (ssh, external):
        require(type(port) is int and 1 <= port <= 65535, "Invalid SSH mapping")
    require(net.get("ssh_internal", ssh) == ssh, "SSH mapping must match current listener")
    if "public_ip" in net:
        ipaddress.ip_address(net["public_ip"])
    if net.get("mode") == "ipv6" and s["protocols"]:
        require(not ipaddress.IPv6Address(s["host"]).is_unspecified, "Use a specific local IPv6 address")
    if net.get("mode") == "tailscale" and s["protocols"]:
        require(
            ipaddress.ip_address(s["host"]) in ipaddress.ip_network("100.64.0.0/10"),
            "Use the node's Tailscale IPv4",
        )
    pools = {t: pool(net.get(t, "")) for t in ("tcp", "udp")}
    if nat(s):
        require(
            external not in pools["tcp"] and ssh not in pools["tcp"].values(),
            "Exclude SSH from proxy pools",
        )
    r = relay(s)
    require(type(r) is int and 0 <= r <= 65535, "Invalid relay port")
    if r and nat(s):
        require(pools["udp"].get(r) == r, "Relay needs a same-number UDP forward")
    require(r != 41641, "Relay conflicts with Tailscale UDP")
    blocked = reserved(s)
    if not nat(s):
        for proto, port, _ in profiles({**s, "mapping": {}}):
            require(
                all(port not in blocked[t] for t in transports(proto)),
                "Listener conflicts with reserved port",
            )
        return {}
    if extra_ipv6(s):
        for proto in {"vless", "hy2"}.intersection(s["protocols"]):
            require(s["ipv6_port"] not in blocked[transports(proto)[0]], "Reserved IPv6 port")
    result = {}

    def candidates(proto):
        kinds = transports(proto)
        return [
            (a, b)
            for a, b in pools[kinds[0]].items()
            if (not extra_ipv6(s) or b != s["ipv6_port"] or proto in ("vless", "hy2"))
            and all(pools[t].get(a) == b and b not in blocked[t] for t in kinds)
        ]

    # Reserve paired TCP/UDP slots before single-transport protocols.
    ordered = sorted(s["protocols"], key=lambda p: (p != "ss", p not in s.get("mapping", {})))
    for proto in ordered:
        if extra_ipv6(s) and proto in ("vless", "hy2") and not pools[transports(proto)[0]]:
            continue  # This transport is available only over IPv6.
        options = candidates(proto)
        require(options, f"No available {'/'.join(transports(proto))} mapping for {proto}")
        old = tuple(s.get("mapping", {}).get(proto, []))
        occupied = [
            tuple(pair)
            for key, pair in s.get("mapping", {}).items()
            if key in ordered and key != proto and set(transports(key)).intersection(transports(proto))
        ]
        public, local = old if old in options else min(options, key=occupied.count)
        result[proto] = [public, local]
        for t in transports(proto):
            blocked[t].add(local)
    return result


def published(s):
    net = s.get("network", {})
    ports = {f"{s.get('ssh', net.get('ssh_internal', 22))}/tcp"}
    if not nat(s) and not s.get("locked"):
        ports.add("22/tcp")
    if s.get("tailscale") and not nat(s):
        ports.add("41641/udp")
    if relay(s):
        ports.add(f"{relay(s)}/udp")
    if net.get("mode") != "tailscale":
        for proto, port, _, _ in proxy_listeners(s):
            ports.update(f"{port}/{t}" for t in transports(proto))
    return ports


def firewall(s):
    if not s.get("firewall"):
        return
    # Change only rules carrying our comment. Never delete a pre-existing allow.
    listing = out("ufw", "show", "added")
    owned = set(re.findall(rf"^ufw allow (\d+/(?:tcp|udp)) comment '?{KIT}'?\s*$", listing, re.MULTILINE))
    wanted = published(s)
    for port in sorted(wanted - owned):
        rule = re.search(rf"^ufw (\w+) {re.escape(port)}( |$)", listing, re.MULTILINE)
        require(not rule or rule[1] in ("allow", "limit"), f"An existing UFW rule blocks {port}")
        if not rule:  # Keep the owner's allow or rate limit.
            run("ufw", "allow", port, "comment", KIT)
    for port in sorted(owned - wanted):
        run("ufw", "--force", "delete", "allow", port)
    run("ufw", "default", "deny", "incoming")
    run("ufw", "--force", "enable")


def check_admin(c, s):
    """Validate the account before anything on the host changes."""
    name = c["admin"]
    require(re.fullmatch("[a-z][a-z0-9_-]{0,30}", name) and name != "root", "Invalid admin")
    key = c["public_key"].strip()
    require(
        "\n" not in key and key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")),
        "Provide one SSH public key",
    )
    run("ssh-keygen", "-l", "-f", "-", data=key + "\n")
    password = c.get("password")
    require(password and "\n" not in password and ":" not in password, "Invalid password")
    home = Path("/home") / name
    pending = s.get("pending_admin")
    require(pending in (None, name), f"Finish setup with {pending} or delete that account first")
    exists = subprocess.call(["id", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    if not (pending and exists):
        require(not exists and not home.exists() and not home.is_symlink(), "Choose a new account")
    return name, key, password, home, exists


def admin(c, s):
    """Create the sudo account. A rerun resumes an account this script started."""
    name, key, password, home, exists = check_admin(c, s)
    if not exists:
        s["pending_admin"] = name
        save(s)
        run("useradd", "-m", "-U", "-s", "/bin/bash", "-G", "sudo", name)
    run("chpasswd", data=name + ":" + password + "\n")
    # Install as the user to avoid following user-controlled links as root.
    run("runuser", "-u", name, "--", "mkdir", "-m700", "-p", home / ".ssh")
    run("runuser", "-u", name, "--", "tee", home / ".ssh/authorized_keys", data=key + "\n", capture=True)


def ssh(s, lock=False):
    port = s["ssh"]
    old = SSH.read_text() if SSH.exists() else None
    settings = f"Port {port}\nPubkeyAuthentication yes\n"
    if nat(s) and not (old and f"Port {port}" in old.splitlines()):
        settings = "PubkeyAuthentication yes\n"
    if lock:
        settings += "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
    elif not nat(s) and port != 22:
        settings += "Port 22\n"
    keep22 = nat(s) or port == 22
    # Upgrading OpenSSH on Ubuntu 24.04 stops ssh.service, which removes this directory.
    Path("/run/sshd").mkdir(exist_ok=True)
    run("sshd", "-t")
    sock = active("ssh.socket")
    restarted = False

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
                and (keep22 or "port 22" not in effective),
                "Another sshd setting conflicts. Look for Port, PermitRootLogin or PasswordAuthentication in /etc/ssh",
            )
        restarted = True
        restart()
        listeners = out("ss", "-Hlnpt")
        require(
            f":{port} " in listeners and (keep22 or not lock or ":22 " not in listeners),
            "Check SSH listeners",
        )
    except BaseException:
        if old is None:
            SSH.unlink(missing_ok=True)
        else:
            write(SSH, old)
        if restarted:
            restart()
        raise
    s["locked"] = lock


RELEASE = 1
RELEASE_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINo7KdbFMGL/eElDY95B8MlnaaQK7aNJhb7uo8kCXEB9"
RELEASE_URL = "https://github.com/jinnotgin/linux-server-setup/releases/latest/download"
CLI = Path("/usr/local/sbin/outpost")


def schedule_updates(s):
    if s["auto_update"]:
        apt("openssh-client", "curl", "ca-certificates")
        if Path(__file__).resolve() != CLI:
            write(CLI, Path(__file__).read_text(), 0o755)
        timer("update", f"{CLI} scheduled-update", "daily")
    elif (UNITS / "outpost-update.timer").exists():
        run("systemctl", "disable", "--now", "outpost-update.timer")


def self_update(s):
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        directory = Path(tmp)
        candidate = directory / "setup.py"
        signature = directory / "setup.py.sig"
        allowed = directory / "signers"
        write(allowed, "outpost " + RELEASE_KEY + "\n")
        for path in (candidate, signature):
            status = out(
                "curl",
                "-q",
                "-sSL",
                "--proto",
                "=https",
                "--max-time",
                "90",
                "--max-filesize",
                "1048576",
                "-w",
                "%{http_code}",
                "-o",
                path,
                f"{RELEASE_URL}/{path.name}",
            )
            if status == "404" and path == candidate:
                print("No Outpost release asset published.")
                return
            require(status == "200", f"Cannot download {path.name} (HTTP {status})")
        source = candidate.read_text()
        run(
            "ssh-keygen",
            "-Y",
            "verify",
            "-f",
            allowed,
            "-I",
            "outpost",
            "-n",
            "outpost-release",
            "-s",
            signature,
            data=source,
        )
        version = re.search(r"^RELEASE = ([0-9]+)$", source, re.MULTILINE)
        require(version, "Missing release number")
        if int(version[1]) <= RELEASE:
            print(f"Outpost release {RELEASE} is current or newer.")
            return
        require(source.startswith("#!/usr/bin/env python3\n"), "Invalid Outpost executable")
        run("/usr/bin/python3", "-I", candidate, "--help", capture=True)
        targets = [(CLI, 0o755)]
        if s.get("monitor"):
            targets.append((ROOT / "check.py", 0o600))
        if s.get("acme_email"):
            targets.append((ROOT / "renew.py", 0o600))
        previous = {path: path.read_text() for path, _ in targets}
        write(ROOT / "outpost.previous", previous[CLI])
        try:
            for path, mode in targets:
                write(path, source, mode)
        except BaseException:
            for path, mode in targets:
                write(path, previous[path], mode)
            raise
        print(f"Installed Outpost release {version[1]}.")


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
            "hy2": secrets.token_urlsafe(24),
        }
        print("Created", name)


def profiles(s):
    for proto in s["protocols"]:
        for warp in range(1 + int(s.get("warp", False))):
            local = s.get("mapping", {}).get(proto, [0, PORTS[proto]])[1]
            yield proto, local + (0 if s.get("shared") else warp), "warp" if warp else "direct"


def proxy_listeners(s):
    for proto, port, route in profiles(s):
        if s.get("shared") and route == "warp":
            continue
        if extra_ipv6(s) and proto not in s["mapping"]:
            yield proto, s["ipv6_port"], route, s["ipv6"]
            continue
        yield proto, port, route, None
        if extra_ipv6(s) and proto in ("vless", "hy2") and port != s["ipv6_port"]:
            yield proto, s["ipv6_port"], route, s["ipv6"]


def prepare(s):
    for user in s["users"].values():
        user.setdefault("hy2", secrets.token_urlsafe(24))
        if s.get("shared") and s.get("warp") and "warp" not in user:
            user["warp"] = dict(
                vless=str(uuid.uuid4()),
                hy2=secrets.token_urlsafe(24),
                ss=psk(),
                trojan=secrets.token_hex(24),
            )
    if REALITY.intersection(s["protocols"]) and "private" not in s:
        pair = out(BIN, "x25519").splitlines()
        s.update(private=pair[0].split(": ")[1], public=pair[1].split(": ")[1], sid=secrets.token_hex(8))


def config(s):
    inbounds, rules = [], []
    outs = [{"protocol": "freedom", "tag": "direct"}]
    if s.get("warp"):
        outs.append(
            {
                "protocol": "socks",
                "tag": "warp",
                "settings": {"address": "127.0.0.1", "port": s.get("warp_port", 40001)},
            }
        )
        if not s.get("warp_udp"):
            outs.append({"protocol": "blackhole", "tag": "reject"})
    for proto, port, route, address in proxy_listeners(s):
        tag = proto + "-" + route + ("-ipv6" if address else "")
        protocol = {"ss": "shadowsocks", "hy2": "hysteria", "trojan": "trojan"}.get(proto, "vless")
        clients = []
        for name, account in s["users"].items():
            for suffix, user in (
                [("direct", account), ("warp", account["warp"])]
                if s.get("shared") and s.get("warp")
                else [(route, account)]
            ):
                client = {"email": name + "-" + suffix + "@vps.local"}
                if protocol == "vless":
                    client.update(id=user["vless"])
                    if proto == "vision":
                        client.update(flow="xtls-rprx-vision")
                elif proto == "hy2":
                    client.update(auth=user[proto])
                else:
                    client.update(password=user[proto])
                clients.append(client)
        settings = {"clients": clients}
        obj = {"tag": tag, "port": port, "protocol": protocol, "settings": settings}
        if address:
            obj["listen"] = address
        elif s.get("network", {}).get("mode") in ("ipv6", "tailscale"):
            obj["listen"] = s["host"]
        if protocol == "vless":
            settings["decryption"] = "none"
        if proto == "ss":
            settings.update(method=METHOD, password=s["psk"], network="tcp,udp")
        else:
            if proto in REALITY:
                stream = {
                    "network": "raw",
                    "security": "reality",
                    "realitySettings": {
                        "target": s["target"] + ":443",
                        "serverNames": [s["target"]],
                        "privateKey": s["private"],
                        "shortIds": [s["sid"]],
                    },
                }
            else:
                cert = {
                    "certificate": Path(s["cert"]).read_text().splitlines(),
                    "key": Path(s["key"]).read_text().splitlines(),
                }
                stream = {"security": "tls", "tlsSettings": {"certificates": [cert]}}
            if proto in ("vless", "xreality"):
                stream.update(network="xhttp", xhttpSettings={"path": s["path"]})
            if proto == "hy2":
                obj["settings"] = {"version": 2, "users": clients}
                stream.update(network="hysteria", hysteriaSettings={"version": 2})
                stream["tlsSettings"]["alpn"] = ["h3"]
            obj["streamSettings"] = stream
        inbounds.append(obj)
        if route == "warp":
            if not s.get("warp_udp"):
                rules.append(
                    {"type": "field", "inboundTag": [tag], "network": "udp", "outboundTag": "reject"}
                )
            rules.append({"type": "field", "inboundTag": [tag], "outboundTag": "warp"})
    if s.get("shared") and s.get("warp"):
        for route in ("warp", "direct"):
            match = {"type": "field", "user": [name + "-" + route + "@vps.local" for name in s["users"]]}
            if route == "warp" and not s.get("warp_udp"):
                rules.append(dict(match, network="udp", outboundTag="reject"))
            rules.append(dict(match, outboundTag=route))
        if s.get("warp_udp"):
            outs.append({"protocol": "blackhole", "tag": "reject"})
        rules.append({"type": "field", "network": "tcp,udp", "outboundTag": "reject"})
    return {
        "log": {"loglevel": "warning", "access": "none"},  # Never record visited sites.
        "inbounds": inbounds,
        "outbounds": outs,
        "routing": {"rules": rules},
    }


def links(s, name):
    from urllib.parse import quote, urlencode

    host = s["host"]
    if ":" in host:
        host = "[" + host + "]"
    for proto, port, route in profiles(s):
        port = s.get("mapping", {}).get(proto, [port])[0]
        user = s["users"][name]
        if s.get("shared") and route == "warp":
            user = user["warp"]
        scheme = {"vision": "vless", "xreality": "vless", "hy2": "hysteria2"}.get(proto, proto)
        auth = user["vless" if proto in REALITY else proto]
        params = {"sni": s.get("sni", s["host"])}
        if proto == "ss":
            auth = METHOD + ":" + quote(s["psk"] + ":" + auth, safe="")
            params = {}
        elif proto in REALITY:
            params.update(security="reality", sni=s["target"], fp="chrome", pbk=s["public"], sid=s["sid"])
            if proto == "vision":
                params.update(type="tcp", flow="xtls-rprx-vision")
        elif proto != "hy2":
            params.update(security="tls", type="tcp")
        if proto in ("vless", "xreality"):
            params.update(type="xhttp", mode="auto", path=s["path"])
        if scheme == "vless":
            params.update(encryption="none")
        endpoints = [(host, port, "", params)]
        if extra_ipv6(s) and proto in ("vless", "hy2"):
            if proto not in s["mapping"]:
                endpoints.clear()
            endpoints.append((f"[{s['ipv6']}]", s["ipv6_port"], "-ipv6", params))
        if proto == "vless" and s.get("cdn"):
            cdn = s["cdn"]
            endpoints.append((cdn, s["cdn_port"], "-cdn", dict(params, sni=cdn, host=cdn)))
        for address, public, suffix, options in endpoints:
            query = "?" + urlencode(options) if options else ""
            yield f"{scheme}://{auth}@{address}:{public}{query}#{name}-{proto}{suffix}-{route}"


def unit(name, body):
    write(UNITS / name, body, 0o644)
    run("systemctl", "daemon-reload")


TLS_OPTIONS = {"sni", "ipv6", "ipv6_port", "cdn", "cdn_port", "acme_email", "dns_credentials"}


def validate_tls(c, net):
    def domain(name):
        return isinstance(name, str) and re.fullmatch(
            r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}", name
        )

    c.setdefault("sni", c["host"])
    require(c["sni"] == c["host"] or domain(c["sni"]), "Invalid TLS hostname")
    for field in ("ipv6", "cdn"):
        port = field + "_port"
        if field in c:
            n = c.setdefault(port, 8443)
            require(type(n) is int and 1 <= n <= 65535, "Invalid " + port)
        else:
            require(port not in c, "Missing " + field)
    if "ipv6" in c:
        require(
            net.get("mode") == "nat" and {"vless", "hy2"}.intersection(c["protocols"]),
            "Additional IPv6 requires NAT XHTTP or Hysteria",
        )
        addr = ipaddress.IPv6Address(c["ipv6"])
        require(
            not (addr.is_unspecified or addr.is_multicast or addr.ipv4_mapped or addr.scope_id),
            "Use a specific IPv6 address",
        )
        c["ipv6"] = str(addr)
    if "cdn" in c:
        require(
            domain(c["cdn"]) and "vless" in c["protocols"] and net.get("mode") not in ("ipv6", "tailscale"),
            "CDN requires public XHTTP TLS",
        )
    if "acme_email" in c or "dns_credentials" in c:
        require(not {"cert", "key"}.intersection(c), "Choose ACME or manual PEM files")
        require(
            domain(c["sni"]) and re.fullmatch(r"[^@\s]+@[^@\s]+", c.get("acme_email", "")),
            "DNS-01 requires a certificate hostname and email",
        )
        credentials = Path(c["dns_credentials"])
        require(
            credentials.is_absolute()
            and credentials.is_file()
            and credentials.stat().st_uid == 0
            and not credentials.stat().st_mode & 0o077,
            "Use a root-owned private Cloudflare INI file",
        )
    else:
        for k in ("cert", "key"):
            require(Path(c[k]).is_absolute() and Path(c[k]).is_file(), "Supply absolute PEM paths")
        check_pair(c)


def issue(c):
    import hashlib

    names = sorted({c["sni"], c.get("cdn", c["sni"])})
    lineage = "outpost-" + hashlib.sha256(",".join(names).encode()).hexdigest()[:16]
    directory = ROOT / "acme"
    run(
        "certbot",
        "certonly",
        "--config-dir",
        directory,
        "--non-interactive",
        "--agree-tos",
        "--email",
        c["acme_email"],
        "--dns-cloudflare",
        "--dns-cloudflare-credentials",
        c["dns_credentials"],
        "--dns-cloudflare-propagation-seconds",
        "60",
        "--cert-name",
        lineage,
        "--keep-until-expiring",
        "-d",
        ",".join(names),
    )
    live = directory / "live" / lineage
    c.update(cert=str(live / "fullchain.pem"), key=str(live / "privkey.pem"))
    check_pair(c)


def renewal_timer(s):
    if not s.get("acme_email"):
        if (UNITS / "outpost-renew.timer").exists():
            run("systemctl", "disable", "--now", "outpost-renew.timer")
        return
    write(ROOT / "renew.py", Path(__file__).read_text())
    timer("renew", f"/usr/bin/python3 {ROOT}/renew.py renew", "*-*-* 00,12:00:00")


def timer(action, command, schedule):
    name = "outpost-" + action
    unit(
        name + ".service",
        f"""[Unit]
Description=Outpost {action}
After=network-online.target
[Service]
Type=oneshot
ExecStart={command}
TimeoutStartSec=15min
""",
    )
    unit(
        name + ".timer",
        f"""[Unit]
Description=Schedule Outpost {action}
[Timer]
OnCalendar={schedule}
RandomizedDelaySec=1h
Persistent=true
[Install]
WantedBy=timers.target
""",
    )
    run("systemctl", "enable", "--now", name + ".timer")


def check_pair(c):
    """Xray only warns about an unusable certificate, then refuses every TLS client."""
    import ssl as tls

    try:
        tls.SSLContext(tls.PROTOCOL_TLS_SERVER).load_cert_chain(c["cert"], c["key"], password=lambda: "")
    except (OSError, ValueError) as error:
        raise ValueError(f"Certificate and key cannot be used together: {error}") from error


def proxy(s):
    if TLS.intersection(s["protocols"]):
        check_pair(s)
    s["mapping"] = allocate(s)
    prepare(s)
    path = ROOT / "xray.json"
    candidate = ROOT / "candidate.json"
    write(candidate, json.dumps(config(s)))
    run(BIN, "run", "-test", "-config", candidate)
    unit(
        "vps-proxy.service",
        f"""[Unit]
Description=Outpost proxy
After=network.target
[Service]
DynamicUser=yes
LoadCredential=xray.json:{ROOT}/xray.json
ExecStart=/usr/local/bin/vps-xray run -config ${{CREDENTIALS_DIRECTORY}}/xray.json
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
    try:
        os.replace(candidate, path)
        run("systemctl", "enable", "vps-proxy")
        run("systemctl", "restart", "vps-proxy")
        time.sleep(1)
        require(active("vps-proxy"), "Xray failed, inspect journalctl -u vps-proxy")
        save(s)
    except BaseException:
        if previous:
            write(path, previous)
            run("systemctl", "restart", "vps-proxy")
        else:
            run("systemctl", "disable", "--now", "vps-proxy")
            path.unlink(missing_ok=True)
        raise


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
    apt_update()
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


def udp_probe(port):
    """Require a working SOCKS5 UDP association and a DNS round trip."""
    import socket
    import struct

    def read(n):
        data = ctrl.recv(n, socket.MSG_WAITALL)
        require(len(data) == n, "Short SOCKS response")
        return data

    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as ctrl,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp,
    ):
        udp.settimeout(5)
        ctrl.sendall(bytes([5, 1, 0]))
        require(read(2) == bytes([5, 0]), "Expected local unauthenticated SOCKS5")
        ctrl.sendall(bytes([5, 3, 0, 1]) + bytes(6))
        require(read(4) == bytes([5, 0, 0, 1]), "Gateway lacks IPv4 UDP ASSOCIATE")
        require(read(4) in (bytes(4), socket.inet_aton("127.0.0.1")), "Expected loopback relay")
        udp.connect(("127.0.0.1", struct.unpack("!H", read(2))[0]))
        header = bytes([0, 0, 0, 1, 1, 1, 1, 1, 0, 53])
        ident = secrets.token_bytes(2)
        udp.send(header + ident + bytes.fromhex("010000010000000000000000010001"))
        reply = udp.recv(4096)
        require(
            len(reply) >= 22 and reply.startswith(header + ident) and reply[12] & 128,
            "UDP DNS probe failed",
        )


def warp_ok(port=40001):
    result = subprocess.run(
        [
            "curl",
            "-fsS",
            "--max-time",
            "6",
            "--noproxy",
            "",
            "--proxy",
            f"socks5h://127.0.0.1:{port}",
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
        if s.get(feature) and not service_up(service):
            issues.append(service)
    if s.get("ssh") and f":{s['ssh']} " not in out("ss", "-Hlnpt"):
        issues.append("SSH port")
    if s.get("tailscale") and json.loads(out("tailscale", "status", "--json"))["BackendState"] != "Running":
        issues.append("tailnet")
    if s.get("warp") and not warp_ok(s.get("warp_port", 40001)):
        issues.append("WARP")
    if s.get("warp_udp"):
        udp_probe(s["warp_port"])
    listeners = out("ss", "-Hlnptu")
    for proto, port, _, _ in proxy_listeners(s):
        if not all(
            re.search(rf"^{t}\s.*:{port} .*vps-xray", listeners, re.MULTILINE) for t in transports(proto)
        ):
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
        f"""[Unit]
Description=Check Outpost services
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {ROOT}/check.py check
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
        line = f"{SWAP} none swap sw 0 0 # {KIT}\n"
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
        managed = "warp_port" not in s
        s["warp"] = False
        s.pop("warp_port", None)
        s.pop("warp_udp", None)
        proxy(s)
        firewall(s)
        if managed and (not shutil.which("warp-cli") or subprocess.call(["warp-cli", "disconnect"])):
            print("Warning: WARP profiles removed, but warp-cli could not disconnect.", file=sys.stderr)
    elif what == "tailscale":
        require(s.get("tailscale"), "Tailscale not managed")
        run("tailscale", "set", "--ssh=false", "--relay-server-port=")
        s.pop("tailscale")
        s.pop("tailscale_ssh", None)
    elif what in s["protocols"] and len(s["protocols"]) > 1:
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
        for key in [
            "users",
            "shared",
            "psk",
            "path",
            "private",
            "public",
            "sid",
            "target",
            "warp_port",
            "warp_udp",
            "warp",
            "host",
            "cert",
            "key",
        ]:
            s.pop(key, None)
        s["protocols"] = []
        s["mapping"] = {}
    if (what == "proxy" or what in PORTS) and not TLS.intersection(s["protocols"]):
        for key in TLS_OPTIONS | {"cert", "key"}:
            s.pop(key, None)
        renewal_timer(s)
    save(s)
    run("systemctl", "daemon-reload")
    firewall(s)


def yes(question, default=False):
    reply = input(question + (" [Y/n] " if default else " [y/N] ")).strip().lower()
    return reply == "y" or reply == "yes" or (not reply and default)


def default_protocols(net, ipv6=None):
    return [p for p in ("vless", "hy2") if ipv6 or net.get("mode") != "nat" or net.get(transports(p)[0])]


def probe(*args):
    """Best-effort local inventory. Never print raw command output."""
    if not shutil.which(args[0]):
        return ""
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=4, errors="replace"
        )
        return result.stdout if not result.returncode else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def inventory(s):
    """Return ownership and evidence separately from persistent settings."""
    units = set(re.findall(
        r"^(\S+\.(?:service|timer))\s", probe("systemctl", "list-unit-files", "--no-legend"), re.M
    ))
    fstab = FSTAB.read_text()
    managed_swap = f"{SWAP} none swap sw 0 0 # {KIT}" in fstab.splitlines()
    managed = dict(
        ssh=s.get("ssh"), firewall=s.get("firewall"), tailscale=s.get("tailscale"),
        swap=managed_swap, proxy=s["protocols"], monitor=s.get("monitor"),
        warp=s.get("warp") and "warp_port" not in s,
    )
    found = {}
    if shutil.which("sshd") or SSH.exists() or units & {"ssh.service", "sshd.service"}:
        settings = probe("sshd", "-T")
        ports = re.findall(r"^port (\d+)$", settings, re.M)
        found["ssh"] = "sshd installed"
        if ports:
            found["ssh"] = "SSH port " + ", ".join(ports)
            if "passwordauthentication no" in settings.splitlines():
                found["ssh"] += ", password authentication disabled"
    if len(SWAPS.read_text().splitlines()) > 1:
        found["swap"] = "active"
    elif re.search(r"^[ \t]*[^#\s]+\s+\S+\s+swap\s", fstab, re.M) or SWAP.exists():
        found["swap"] = "configured but inactive"
    if probe("ufw", "status").startswith("Status: active"):
        found["firewall"] = "UFW active"
    elif probe("nft", "list", "ruleset").strip():
        found["firewall"] = "nftables ruleset"
    elif any(re.search(r"^(-A |-P \S+ (?!ACCEPT))", probe(cmd, "-S"), re.M)
             for cmd in ("iptables", "ip6tables")):
        found["firewall"] = "iptables rules"
    if shutil.which("tailscale") or "tailscaled.service" in units:
        running = re.search(r'"BackendState"\s*:\s*"Running"', probe("tailscale", "status", "--json"))
        found["tailscale"] = "connected" if running else "installed"
    if s.get("warp_port"):
        found["warp"] = f"gateway configured on {s['warp_port']}"
    elif shutil.which("warp-cli") or "warp-svc.service" in units:
        found["warp"] = "WARP client installed"
    elif re.search(r":40001\s", probe("ss", "-Hlnt", "sport", "=", "40001")):
        found["warp"] = "port 40001 occupied, gateway unverified"
    if BIN.exists() or shutil.which("xray") or units & {"xray.service", "vps-proxy.service"}:
        found["proxy"] = "Xray installation"
    monitors = units & {
        "vps-health.timer", "vps-health.service", "monit.service", "netdata.service",
        "prometheus-node-exporter.service", "zabbix-agent.service", "zabbix-agent2.service",
    }
    if monitors:
        found["monitor"] = ", ".join(sorted(monitors))
    external = set()
    for name, owned in managed.items():
        status = "Managed" if owned else "Missing"
        if not owned and name in found:
            external.add(name)
            status = "External"
        print(f"{name:12} {status:9} {found.get(name, '')}".rstrip())
    return external, bool(managed_swap)


def check_proxy_ports(s, planned):
    def ports(state):
        return {(t, port) for proto, port, _, _ in proxy_listeners(state) for t in transports(proto)}

    new = ports(planned) - ports(s)
    if not new or not shutil.which("ss"):
        return
    for line in out("ss", "-Hlnut").splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[0] in ("tcp", "udp"):
            port = fields[4].rsplit(":", 1)[-1]
            if port.isdigit():
                require((fields[0], int(port)) not in new, f"Proxy port busy: {port}/{fields[0]}")


def prompt(s):
    external, managed_swap = inventory(s)
    if external:
        print("External components stay unmanaged unless you opt in. Open required ports yourself on external firewalls.")

    review = external - {"swap"} and yes("Review external components individually?")

    def select(name, question, default=False):
        if name in external:
            return bool(review) and yes(f"External {name}. {question}")
        return yes(question, default)

    c = {"update": yes("Upgrade installed packages?", not external), "swap": False}
    if not managed_swap and "swap" not in external:
        c["swap"] = yes("Add swap if missing?", True)
    c["auto_update"] = yes(
        "Install signed Outpost releases from GitHub automatically?", s.get("auto_update", True)
    )
    net = s.get("network", {})
    if (not net and not s["protocols"]) or yes("Edit network settings?"):
        mode = (
            input("Network: dedicated / nat / ipv6 / dual / tailscale [dedicated]: ").strip() or "dedicated"
        )
        net = {"mode": mode}
        if mode == "nat":
            net.update(
                public_ip=input("Shared public IP: ").strip(),
                ssh_external=int(input("External SSH port: ")),
                ssh_internal=int(input("Existing internal SSH port [22]: ") or 22),
            )
            print("Exclude SSH. Enter comma-separated forwards e.g. 35023-35027:2000 or 35023. Blank = none.")
            net.update(tcp=input("TCP: "), udp=input("UDP: "))
        c["network"] = net
    if not s.get("ssh") and select("ssh", "Create sudo admin and stage key-only SSH?", True):
        c.update(
            admin=input("New admin name: ").strip(),
            public_key=input("SSH public key: "),
            password=getpass.getpass("New sudo password: "),
            ssh=net.get("ssh_internal", 22)
            if net.get("mode") == "nat"
            else int(input("New SSH port [2222]: ") or 2222),
        )
    if not s.get("firewall"):
        c["firewall"] = select("firewall", "Enable UFW with inbound deny?", bool(s.get("ssh") or c.get("ssh")))
    if not s.get("tailscale"):
        c["tailscale"] = select("tailscale", "Enable and manage Tailscale?")
    if s.get("tailscale") or c.get("tailscale"):
        c["tailscale_ssh"] = yes(
            "Use Tailscale SSH on port 22? Choose no for dashboard OpenSSH on 22.",
            s.get("tailscale_ssh", net.get("mode") != "nat" or net.get("ssh_internal", 22) != 22),
        )
    if (s.get("tailscale") or c.get("tailscale")) and ("network" in c or c.get("tailscale")):
        net = dict(net)
        net["relay"] = (
            int(input("UDP relay port [40000]: ") or 40000)
            if yes("Host a Tailscale peer relay?", net.get("mode") != "nat")
            else 0
        )
        c["network"] = net
    if select("proxy", "Configure Outpost proxy services?"):
        ram = int(Path("/proc/meminfo").read_text().split()[1]) // 1024
        if net.get("mode") == "nat":
            address = input("Additional local IPv6 for XHTTP and Hysteria [skip]: ").strip()
            if address:
                c.update(ipv6=address, ipv6_port=int(input("IPv6 port [8443]: ") or 8443))
        default = " ".join(s["protocols"] or default_protocols(net, c.get("ipv6")))
        print(f"{ram} MiB RAM. Measure memory under load before adding WARP.")
        c["protocols"] = (
            input(f"Protocols: vision hy2 xreality vless ss trojan [{default}]: ") or default
        ).split()
        if s["protocols"] and not s.get("shared"):
            c["shared"] = yes(
                "Migrate to shared listeners? This rotates existing credentials. Reimport all profiles."
            )
        c["host"] = input("Proxy hostname or IP (tailnet IPv4 for tailscale mode): ").strip()
        if REALITY.intersection(c["protocols"]):
            c["target"] = input("REALITY TLS 1.3 target hostname: ").strip()
        if TLS.intersection(c["protocols"]):
            c["sni"] = input("TLS certificate hostname [proxy host]: ").strip() or c["host"]
            if "vless" in c["protocols"] and net.get("mode") not in ("tailscale", "ipv6"):
                cdn = input("Authorized CDN hostname for XHTTP [skip]: ").strip()
                if cdn:
                    c.update(cdn=cdn, cdn_port=int(input("CDN HTTPS port [8443]: ") or 8443))
            if yes("Use Let's Encrypt DNS-01 via Cloudflare and accept Let's Encrypt terms?"):
                c.update(
                    acme_email=input("Email: ").strip(),
                    dns_credentials=input("Cloudflare INI path: ").strip(),
                )
            else:
                c.update(cert=input("Fullchain PEM path: "), key=input("Private key PEM path: "))
        if not s["protocols"]:
            c["count"] = int(input("How many credentials? [1] ") or 1)
        if yes("Use an existing local WARP SOCKS5 gateway with UDP?", bool(s.get("warp_port"))):
            c.update(warp=True, warp_port=int(input("Loopback gateway port: ")))
        else:
            c["warp"] = select(
                "warp",
                "Add WARP TCP profiles and accept Cloudflare terms? (dedicated client only)",
                s.get("warp", False),
            )
    if not s.get("monitor") and select("monitor", "Check services every 20 minutes?", True):
        c.update(monitor=True, heartbeat=input("HTTPS success heartbeat URL (blank for journal only): "))
    require(yes("Apply selected changes?"), "Cancelled")
    return c


def apply(s, c, distro, codename):
    flags = {
        "auto_update",
        "tailscale_ssh",
        "shared",
        "swap",
        "update",
        "tailscale",
        "warp",
        "monitor",
        "firewall",
    }
    require(
        not set(c)
        - flags
        - TLS_OPTIONS
        - {
            "target",
            "warp_port",
            "network",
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
    if shutil.which("sshd"):
        # A package upgrade restarts sshd, so an existing config error would cut off SSH.
        run("sshd", "-t")
    net = c.get("network", s.get("network", {}))
    require(isinstance(net, dict), "Expected network object")
    if "host" in c and "protocols" not in c:
        c = dict(c, protocols=default_protocols(net, c.get("ipv6")))
    require(
        not TLS_OPTIONS.intersection(c) or TLS.intersection(c.get("protocols", [])),
        "Select TLS protocols for TLS options",
    )
    mapped = net.get("mode") == "nat"
    if mapped:
        require(net.get("public_ip"), "Specify shared public IP")
        require("ssh_external" in net, "Specify external SSH port")
        internal = net.get("ssh_internal", 22)
        require(c.get("ssh", internal) == internal, "Keep provider SSH port")
        require(
            type(internal) is int
            and f"port {internal}" in out("sshd", "-T").splitlines()
            and re.search(rf":{internal} .*\b(sshd|systemd)\b", out("ss", "-Hlnpt")),
            "Expected mapped SSH listener",
        )
    if nat(s) and not mapped:
        require(
            s.get("ssh") or s["network"].get("ssh_internal", 22) == 22,
            "Verify and migrate nonstandard SSH manually before leaving NAT mode",
        )

    def layout(n):
        return {k: v for k, v in n.items() if k != "relay"}

    if s["protocols"] and layout(net) != layout(s.get("network", {})):
        require("protocols" in c, "Reselect protocols when changing network")
    if "ssh" in c and s.get("ssh"):
        require(
            c["ssh"] == s["ssh"] and c.get("admin") == s["admin"],
            "Existing SSH account or port differs. Change manually from a recovery session.",
        )
        c = {k: val for k, val in c.items() if k != "ssh"}
    if "ssh" in c:
        port = c["ssh"]
        if not mapped:
            require(
                type(port) is int and 1024 <= port <= 65535 and port != 40001,
                "Choose an unused SSH port",
            )
            require(not out("ss", "-Hlnt", "sport", "=", str(port)), "SSH port busy")
        require("admin" in c and "public_key" in c, "SSH requires admin and public_key")
        check_admin(c, s)
        require(mapped or ":22 " in out("ss", "-Hlnpt"), "Expected SSH on 22 before staging")
    if c.get("firewall") and not s.get("ssh"):
        require(mapped or ":22 " in out("ss", "-Hlnpt"), "Expected standard SSH port before enabling UFW")
    if c.get("heartbeat"):
        require(re.fullmatch(r"https://[a-zA-Z0-9./_?=&:%+-]+", c["heartbeat"]), "Invalid heartbeat")
    count = c.get("count", 1)
    require(type(count) is int and 1 <= count <= 500, "Choose 1–500 credentials")
    if "protocols" in c:
        p = c["protocols"]
        require(
            isinstance(p, list) and p and len(set(p)) == len(p) and set(p) <= PORTS.keys(),
            "Invalid protocols",
        )
        if ":" in c["host"]:
            ipaddress.IPv6Address(c["host"])
        else:
            require(re.fullmatch(r"[A-Za-z0-9.-]+", c["host"]), "Expected DNS hostname")
        if REALITY.intersection(p):
            require(
                re.fullmatch(r"[A-Za-z0-9.-]+", c.get("target", "")) and c["target"] != c["host"],
                "Provide separate REALITY TLS hostname",
            )
        if TLS.intersection(p):
            validate_tls(c, net)
    if "warp_port" in c:
        require(
            c.get("warp") and type(c["warp_port"]) is int and 1 <= c["warp_port"] <= 65535,
            "Invalid WARP gateway",
        )
        require(warp_ok(c["warp_port"]), "WARP trace failed")
        udp_probe(c["warp_port"])
    if "protocols" not in c:
        require(not c.get("warp"), "Select protocols for WARP")
    if c.get("protocols"):
        ram = int(Path("/proc/meminfo").read_text().split()[1]) // 1024
        if ram < 384 and (len(c["protocols"]) > 1 or c.get("warp") or "hy2" in c["protocols"]):
            print(
                f"Warning: {ram} MiB RAM. Measure memory under load before enabling multiple services.",
                file=sys.stderr,
            )
    shared = c.get("shared", s.get("shared", not s["protocols"]))
    require(not (s.get("shared") and not shared), "Cannot downgrade shared credentials")
    require(
        not (mapped and c.get("protocols", s["protocols"]) and not shared),
        "NAT requires shared listeners",
    )
    require("shared" not in c or "protocols" in c, "Reselect protocols for migration")
    planned = {
        **s,
        **c,
        "network": net,
        "shared": shared,
        "tailscale": s.get("tailscale") or c.get("tailscale"),
    }
    if c.get("protocols"):
        for key in TLS_OPTIONS - c.keys():
            planned.pop(key, None)
        planned.update(warp=c.get("warp", False), warp_port=c.get("warp_port", 40001))
    mapping = allocate(planned)
    if c.get("protocols"):
        if not s["protocols"]:
            require(not BIN.exists() and not (UNITS / "vps-proxy.service").exists(),
                    "Unmanaged vps-proxy installation. Inspect it before configuring proxies.")
        check_proxy_ports(s, dict(planned, mapping=mapping))
    if "ssh" in c and SSH.exists() and not s.get("ssh"):
        raise ValueError(f"Unmanaged SSH configuration at {SSH}. Inspect it before configuring SSH.")
    if c.get("monitor") and not s.get("monitor"):
        require(not any((UNITS / f"vps-health.{suffix}").exists() for suffix in ("timer", "service")),
                "Unmanaged vps-health unit. Inspect it before enabling monitoring.")
    if s["protocols"] and "protocols" not in c:
        require(mapping == s.get("mapping", {}), "Relay port is in use by a proxy. Reselect protocols")
    if not s["protocols"] or "protocols" not in c:
        s["network"] = net
    elif (
        mapped
        and s.get("network", {}).get("ssh_internal", 22) != net.get("ssh_internal", 22)
        and not s.get("ssh")
    ):
        require("ssh" in c, "Configure SSH tracking before changing internal SSH on an active proxy")
    if mapping:
        print("Public → local ports:", mapping)
    if c.get("swap", True):
        try:
            swap()
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            # Containers and some filesystems forbid swap. The rest still works.
            print(f"Warning: continuing without swap. {error}", file=sys.stderr)
    apt_update()
    if c.get("update"):
        apt_get("--no-remove", "--with-new-pkgs", "upgrade")
    apt("ca-certificates", "curl", "iproute2")
    guarded = bool(s.get("firewall") or c.get("firewall"))
    if c.get("firewall"):
        apt("ufw")
    if "ssh" in c:
        apt("openssh-server", "sudo")
        admin(c, s)
        staged = {**s, "network": net, "ssh": c["ssh"], "firewall": guarded}
        firewall(staged)
        ssh(staged)
        s.pop("pending_admin", None)
        s.update(ssh=c["ssh"], admin=c["admin"], firewall=guarded, locked=False)
        save(s)
        print(
            f"Keep this session open. Test ssh -p {net.get('ssh_external', s['ssh'])} {s['admin']}@HOST then run finalize-ssh with sudo."
        )
    firewall({**s, "network": net, "firewall": guarded})
    s["firewall"] = guarded
    save(s)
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

        s["tailscale"] = True
        save(s)
    if c.get("protocols"):
        if c.get("acme_email"):
            apt("certbot", "python3-certbot-dns-cloudflare")
            issue(c)
        apt("qrencode")
        install_core()
        s.pop("warp_port", None)
        s.pop("warp_udp", None)
        if "warp_port" in c:
            s.update(warp_port=c["warp_port"], warp_udp=True)
        elif c.get("warp"):
            warp_setup(distro, codename)
        if not s["protocols"]:
            s.update(psk=psk(), path="/" + secrets.token_hex(12))
            add(s, c.get("count", 1))
        if shared and s["protocols"] and not s.get("shared"):
            for user in s["users"].values():
                user.update(
                    vless=str(uuid.uuid4()),
                    trojan=secrets.token_hex(24),
                    hy2=secrets.token_urlsafe(24),
                    ss=psk(),
                )
            print("Migrated credentials. Reimport every profile after success.")
        for key in TLS_OPTIONS | {"cert", "key"}:
            s.pop(key, None)
        s.update({k: c[k] for k in TLS_OPTIONS.intersection(c)})
        s.update(network=net, shared=shared, mapping=mapping)
        s.update(protocols=c["protocols"], host=c["host"], warp=c.get("warp", False))
        if REALITY.intersection(s["protocols"]):
            s.update(target=c["target"])
        if TLS.intersection(s["protocols"]):
            s.update(cert=c["cert"], key=c["key"])
        proxy(s)
        renewal_timer(s)
        firewall(s)
    if s.get("tailscale") and (c.get("tailscale") or "network" in c or "tailscale_ssh" in c):
        ts_ssh = c.get(
            "tailscale_ssh", s.get("tailscale_ssh", not mapped or net.get("ssh_internal", 22) != 22)
        )
        run(
            "tailscale",
            "set",
            "--ssh=" + str(ts_ssh).lower(),
            "--relay-server-port=" + str(relay(s) or ""),
        )
        s["tailscale_ssh"] = ts_ssh
        firewall(s)
    if s.get("monitor"):
        write(ROOT / "check.py", Path(__file__).read_text())
    if c.get("monitor"):
        monitor()
        s.update(monitor=True, heartbeat=c.get("heartbeat", s.get("heartbeat", "")))
    s["auto_update"] = c.get("auto_update", s.get("auto_update", True))
    schedule_updates(s)
    save(s)
    print("Setup complete.")
    if Path("/run/reboot-required").exists():
        print("Reboot when convenient to finish the package updates.")


def network_report(s):
    net = s.get("network", {})
    internal = s.get("ssh", net.get("ssh_internal", 22))
    rows = [["ssh", "tcp", net.get("ssh_external", internal), internal]]
    if relay(s):
        rows.append(["relay", "udp", relay(s), relay(s)])
    for proto, port, route in profiles(s):
        if route == "warp" and s.get("shared"):
            continue
        if extra_ipv6(s) and proto not in s["mapping"]:
            continue
        for t in transports(proto):
            rows.append(
                [
                    proto if route == "direct" else proto + " WARP",
                    t,
                    s.get("mapping", {}).get(proto, [port])[0],
                    port,
                ]
            )
    free = {}
    if nat(s):
        for t in ("tcp", "udp"):
            free[t] = [
                f"{a}→{b}"
                for a, b in pool(net.get(t, "")).items()
                if b not in reserved(s)[t] and not any(k == t and (a == x or b == y) for _, k, x, y in rows)
            ]
    if extra_ipv6(s):
        for proto in ("vless", "hy2"):
            if proto in s["protocols"]:
                rows.append([proto + " IPv6", transports(proto)[0], s["ipv6_port"], s["ipv6_port"]])
    if s.get("cdn") and "vless" in s["protocols"]:
        origin = s["ipv6_port"] if extra_ipv6(s) else s["mapping"].get("vless", [0, PORTS["vless"]])[1]
        rows.append(["vless CDN", "tcp", s["cdn_port"], origin])
    tail = "Unmanaged"
    if s.get("tailscale"):
        try:
            tail = json.loads(out("tailscale", "status", "--json"))["BackendState"]
        except (ValueError, KeyError, OSError, subprocess.CalledProcessError):
            tail = "Unavailable"
    return dict(
        mode=net.get("mode", "dedicated"),
        public=net.get("public_ip", s.get("host", "")),
        ipv6_address=s.get("ipv6", ""),
        cdn=s.get("cdn", ""),
        rows=rows,
        free=free,
        tail=tail,
        tailSSH=s.get("tailscale_ssh", True) if s.get("tailscale") else None,
        udp=bool(net.get("udp")) if nat(s) else None,
        ipv6=any(
            ipaddress.ip_address(int(line.split()[0], 16)).is_global
            for line in Path("/proc/net/if_inet6").read_text().splitlines()
        )
        if Path("/proc/net/if_inet6").exists()
        else False,
    )


def fleet(s, request):
    action = request["action"]
    if action != "status":
        require(s["protocols"], "No proxy")
        if action == "add":
            add(s, 1)
        elif action == "revoke":
            require(len(s["users"]) > 1, "Cannot remove last user")
            del s["users"][request["user"]]
        else:
            require(action == "refresh", "Unknown action")
        proxy(s)
        print("DONE")
        return
    mem = {
        line.split(":")[0]: int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
    }
    disk = shutil.disk_usage("/")
    services = {
        unit: service_up(unit)
        for flag, unit in [
            ("ssh", "ssh"),
            ("tailscale", "tailscaled"),
            ("protocols", "vps-proxy"),
            ("monitor", "vps-health.timer"),
        ]
        if s.get(flag)
    }
    print(
        json.dumps(
            dict(
                uptime=int(float(Path("/proc/uptime").read_text().split()[0])),
                total=mem["MemTotal"] // 1024,
                used=(mem["MemTotal"] - mem["MemAvailable"]) // 1024,
                disk=round(100 * disk.used / disk.total),
                load=os.getloadavg()[0],
                services=services,
                network=network_report(s),
                protocols=s["protocols"],
                users=list(s.get("users", {})),
                warp="TCP + UDP" if s.get("warp_udp") else "TCP" if s.get("warp") else "Off",
            )
        )
    )


def state_root(etc):
    """Find an existing installation without claiming unrelated directories."""

    def private(path):
        info = path.lstat()
        return info.st_uid == os.geteuid() and not info.st_mode & 0o022 and not path.is_symlink()

    installed = []
    for path in (etc / name for name in ("outpost", "server-kit", "vps-kit")):
        state = path / "state.json"
        require(not path.is_symlink() and not state.is_symlink(), f"Refusing symlink at {path}")
        if state.is_file():
            require(private(path) and private(state), f"Unsafe state ownership or permissions in {path}")
            data = json.loads(state.read_text())
            require(
                isinstance(data, dict) and isinstance(data.get("protocols"), list),
                f"Unrecognized state in {path}",
            )
            installed.append(path)
    require(len(installed) <= 1, "Multiple Outpost state files found. Resolve before proceeding.")
    if installed:
        return installed[0]
    root = etc / "outpost"
    if root.exists():
        require(
            root.is_dir()
            and private(root)
            and all(p.name == "lock" or p.name.startswith(TEMP) for p in root.iterdir()),
            f"Refusing to adopt unrelated {root}",
        )
    return root


def configure_paths():
    global ROOT, STATE, KIT, SSH, SWAP
    ROOT = state_root(Path("/etc"))
    KIT = ROOT.name
    STATE = ROOT / "state.json"
    SSH = Path(f"/etc/ssh/sshd_config.d/00-{KIT}.conf")
    SWAP = Path(f"/{KIT}.swap")


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {"protocols": []}


def lock():
    """Serialize changes. Reads don't lock because state is replaced atomically."""
    handle = (ROOT / "lock").open("a")
    for _ in range(50):
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Finish or roll back even if the SSH session drops.
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            return handle
        except BlockingIOError:
            time.sleep(0.2)
    raise ValueError("Another Outpost command is making changes. Try again when it finishes.")


def main():
    parser = argparse.ArgumentParser(description="Outpost — provision and manage a Linux server")
    parser.add_argument(
        "action",
        nargs="?",
        help="setup, finalize-ssh, check, add, revoke, qr, refresh, self-update, auto-update on/off or remove",
    )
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
    configure_paths()
    ROOT.mkdir(mode=0o700, exist_ok=True)
    ROOT.chmod(0o700)
    # sshd -t needs this directory. Socket-activated hosts may not have it yet.
    Path("/run/sshd").mkdir(exist_ok=True)
    s = load()
    action, value = args.action, args.value
    if args.config:
        require(not action and args.config.stat().st_mode & 0o077 == 0, "Use --config alone with chmod 600")
        c = json.loads(args.config.read_text())
        held = lock()
        s = load()
        require(
            "ssh" not in c or s.get("ssh") or c.get("password"), "Provide sudo password in private config"
        )
        apply(s, c, distro, code)
        return
    if not action:
        print("Enabled protocols:", *s["protocols"], "\nUsers:", *s.get("users", {}))
        action = (
            input("setup / finalize-ssh / add / revoke / qr / refresh / check / remove [setup]: ") or "setup"
        )
    if action in ("auto-update", "self-update", "scheduled-update"):
        held = lock()
        s = load()
        if action == "auto-update":
            require(value in ("on", "off"), "Use auto-update on or off")
            s["auto_update"] = value == "on"
            schedule_updates(s)
            save(s)
        elif action == "self-update" or s.get("auto_update"):
            self_update(s)
        return
    if action == "renew":
        held = lock()
        s = load()
        if s.get("acme_email"):
            issue(s)
            if json.loads((ROOT / "xray.json").read_text()) != config(s):
                proxy(s)
        return
    if action == "check":
        check(s)
        return
    if action == "fleet":
        signal.alarm(15)  # Drop idle connections.
        request = json.loads(sys.stdin.buffer.readline(1024))
        signal.alarm(0)
        if request["action"] != "status":
            held = lock()
            s = load()
        fleet(s, request)
        return
    if action == "setup":
        c = prompt(s)
    elif action == "remove":
        value = value or input(
            "Remove proxy (all credentials), vision, hy2, xreality, vless, trojan, ss, warp, tailscale features, swap or monitor: "
        )
    elif action in ("add", "revoke", "refresh", "qr"):
        require(s["protocols"], "No proxy installed")
        if action == "add":
            value = int(value or input("Number to add: "))
        elif action != "refresh":
            value = value or input("Credential name: ")
            require(value in s["users"], "Unknown credential. Users: " + " ".join(s["users"]))
        if action == "qr":
            for link in links(s, value):
                print(link, flush=True)
                run("qrencode", "-t", "ANSIUTF8", data=link)
            return
    elif action != "finalize-ssh":
        parser.error("Unknown action")

    # Answer prompts first so an idle menu never blocks other commands.
    held = lock()  # noqa: F841 - released on exit
    require(load() == s, "Settings changed in another session. Run the command again.")
    if action == "setup":
        apply(s, c, distro, code)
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
    elif action == "remove":
        remove(s, value)
    else:
        if action == "add":
            add(s, value)
        elif action == "revoke":
            require(len(s["users"]) > 1, "Use remove proxy to revoke all")
            del s["users"][value]
        proxy(s)
        firewall(s)


if __name__ == "__main__":
    try:
        main()
    except KeyError as error:
        sys.exit(f"Missing setting: {error}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("Cancelled")
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
