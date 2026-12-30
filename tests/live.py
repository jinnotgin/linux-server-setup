"""Exercise Outpost on a disposable booted VM. Run through tests/vm.sh, never on a real server."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import setup as v

HERE = Path(__file__).resolve().parent
KEY, CERT, TLS_KEY = HERE / "id", HERE / "cert.pem", HERE / "key.pem"
HOST, TARGET = "test.example", "www.microsoft.com"


def sh(command, ok=True):
    r = subprocess.run(command, shell=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if ok is not None and (r.returncode == 0) != ok:
        sys.exit(f"Unexpected exit {r.returncode}: {command}\n{r.stdout}")
    return r.stdout


def passed(text):
    print("ok  ", text, flush=True)


def state():
    return json.loads(Path("/etc/outpost/state.json").read_text())


def outpost(config=None, ok=True, **fields):
    path = HERE / "config.json"
    v.write(path, json.dumps({**(config or {}), **fields}))
    return sh(f"outpost --config {path} </dev/null", ok)


def login(command="true", port=2222, user="ops", ok=True, options="-o BatchMode=yes"):
    return sh(
        f"ssh {options} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
        f"-o ConnectTimeout=5 -i {KEY} -p {port} {user}@127.0.0.1 {command!r} 2>&1",
        ok,
    )


def outbound(s, proto, user):
    settings = {"address": "127.0.0.1", "port": v.PORTS[proto]}
    if proto == "ss":
        settings.update(method=v.METHOD, password=s["psk"] + ":" + user["ss"])
        return {"protocol": "shadowsocks", "settings": settings}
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
    else:
        trust = [{"usage": "verify", "certificateFile": str(CERT)}]
        stream = {"security": "tls", "tlsSettings": {"serverName": HOST, "certificates": trust}}
    if proto == "hy2":
        settings["version"] = 2
        stream.update(network="hysteria", hysteriaSettings={"version": 2, "auth": user["hy2"]})
        stream["tlsSettings"]["alpn"] = ["h3"]
        return {"protocol": "hysteria", "settings": settings, "streamSettings": stream}
    if proto == "trojan":
        settings["password"] = user["trojan"]
        return {"protocol": "trojan", "settings": settings, "streamSettings": stream}
    settings.update(id=user["vless"], encryption="none")
    if proto == "vision":
        settings["flow"] = "xtls-rprx-vision"
    else:
        stream.update(network="xhttp", xhttpSettings={"path": s["path"]})
    return {"protocol": "vless", "settings": settings, "streamSettings": stream}


def fetch(s, proto, user):
    """Load a public HTTPS page through the running proxy service."""
    cfg = {
        "log": {"loglevel": "error"},
        "inbounds": [{"listen": "127.0.0.1", "port": 1080, "protocol": "socks"}],
        "outbounds": [outbound(s, proto, user)],
    }
    path = HERE / "client.json"
    v.write(path, json.dumps(cfg))
    client = subprocess.Popen([v.BIN, "run", "-config", path], stdout=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        curl = "curl -s -o /dev/null -m 15 --proxy socks5h://127.0.0.1:1080 https://example.com"
        return subprocess.call(curl, shell=True) == 0
    finally:
        client.terminate()
        client.wait()


def install():
    sh(f"ssh-keygen -q -t ed25519 -N '' -f {KEY}")
    base = {
        "swap": True,
        "update": True,
        "firewall": True,
        "monitor": True,
        "ssh": 2222,
        "admin": "ops",
        "password": "disposable-vm-only",
        "public_key": KEY.with_suffix(".pub").read_text(),
        "protocols": list(v.PORTS),
        "host": HOST,
        "target": TARGET,
        "cert": str(CERT),
        "key": str(TLS_KEY),
        "count": 2,
    }
    before = sh("cat /etc/fstab /etc/passwd; ls /etc/ssh/sshd_config.d")
    outpost(base, ok=False)
    assert before == sh("cat /etc/fstab /etc/passwd; ls /etc/ssh/sshd_config.d")
    passed("missing certificate rejected before any change")

    sh(
        f"openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -x509 -days 2 -subj /CN={HOST} "
        f"-addext subjectAltName=DNS:{HOST} -keyout {TLS_KEY} -out {CERT} 2>/dev/null"
    )
    sh(f"openssl ecparam -genkey -name prime256v1 -noout -out {HERE}/other.pem")
    outpost(base, ok=False, key=f"{HERE}/other.pem")
    outpost(base, ok=False, admin="root")
    outpost(base, ok=False, password="has:colon")
    outpost(base, ok=False, count=0)
    assert before == sh("cat /etc/fstab /etc/passwd; ls /etc/ssh/sshd_config.d")
    passed("mismatched certificate and invalid admin rejected before any change")
    bad = Path("/etc/ssh/sshd_config.d/00-a.conf")
    bad.write_text("NotARealOption yes\n")
    outpost(base, ok=False)
    assert "ops" not in sh("ls /home") and ":22 " in sh("ss -Hlnt")
    passed("existing sshd error stops setup before packages change")
    # An override makes staging fail after the account exists. A rerun must resume it.
    bad.write_text("PubkeyAuthentication no\n")
    failure = outpost(base, ok=False)
    assert "SSH include overridden" in failure, failure
    assert ":22 " in sh("ss -Hlnt") and state()["pending_admin"] == "ops"
    bad.unlink()
    passed("failed SSH staging leaves port 22 up")
    sh("command -v ufw && ufw limit 22/tcp", ok=None)
    outpost(base)
    assert "ufw limit 22/tcp" in sh("ufw show added")
    assert state()["ssh"] == 2222 and "pending_admin" not in state()
    passed("same config resumes and completes")

    listening = sh("ss -Hlnt")
    assert ":22 " in listening and ":2222 " in listening
    assert login("id -un").strip().endswith("ops")
    passed("both SSH ports listen, new key works")
    base.pop("password")
    old = state()
    outpost(base)
    assert old == state()
    passed("second run changes nothing")
    s = state()
    for proto in s["protocols"]:
        assert fetch(s, proto, s["users"]["user1"]), proto
        passed(f"HTTPS through {proto}")
    assert "example.com" not in sh("journalctl -u vps-proxy")
    passed("visited sites are not logged")
    sh("outpost revoke user1")
    assert not fetch(s, "vision", s["users"]["user1"]) and not fetch(s, "hy2", s["users"]["user1"])
    assert fetch(s, "vision", s["users"]["user2"]) and fetch(s, "hy2", s["users"]["user2"])
    passed("revoked user refused, other user unaffected")

    # An open menu must not stop health checks or dashboard status.
    menu = subprocess.Popen(["outpost"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    time.sleep(1)
    sh("systemctl start vps-health.service")
    assert json.loads(sh('echo \'{"action":"status"}\' | outpost fleet'))["users"] == ["user2"]
    menu.kill()
    menu.wait()
    passed("health check and dashboard status work while the menu is open")


def after_reboot():
    for _ in range(30):
        if v.active("vps-proxy"):
            break
        time.sleep(1)
    s = state()
    # Check before any new SSH login could start a socket-activated service.
    print("     " + sh("outpost check").strip())
    assert "outpost.swap" in sh("swapon --show") and "Status: active" in sh("ufw status")
    sh("systemctl is-active vps-health.timer")
    sh("systemctl is-active outpost-update.timer")
    sh("outpost auto-update off")
    assert not state()["auto_update"]
    sh("systemctl is-active outpost-update.timer", ok=False)
    sh("outpost auto-update on")
    sh("systemctl is-active outpost-update.timer")
    passed("automatic updates survive reboot and can be disabled and re-enabled")
    assert fetch(s, "vision", s["users"]["user2"])
    passed("SSH, firewall, swap, timer and proxy survive a reboot")

    login("sudo -S -p '' --preserve-env=SSH_CONNECTION outpost finalize-ssh <<< disposable-vm-only")
    assert not re.search(r":22 ", sh("ss -Hlnt")) and s["ssh"] == 2222
    login()
    login(port=22, ok=False)
    login(user="root", ok=False)
    refused = login(options="-o PubkeyAuthentication=no -o BatchMode=yes", ok=False)
    assert "(publickey)" in refused, refused
    rules = sh("ufw show added")
    assert "ufw allow 2222/tcp" in rules and "ufw allow 22/tcp" not in rules
    passed("finalize closes port 22 and allows only key logins")

    sh("outpost remove trojan")
    assert "trojan" not in state()["protocols"] and str(v.PORTS["trojan"]) not in sh("ufw status")
    sh("outpost remove proxy")
    sh("outpost remove monitor")
    sh("outpost remove swap")
    assert not v.BIN.exists() and not list(Path("/etc/systemd/system").glob("vps-*"))
    assert "outpost" not in Path("/etc/fstab").read_text() and not Path("/outpost.swap").exists()
    assert not {"10443", "8388"} & set(re.findall(r"\d+", sh("ufw status")))
    login()
    passed("components removed cleanly, SSH still works")
    print("oom  ", sh("dmesg | grep -ci 'out of memory' || true").strip())
    print("PASS", v.out("uname", "-r"), os.uname().machine)


if __name__ == "__main__":
    {"install": install, "after-reboot": after_reboot}[sys.argv[1]]()
