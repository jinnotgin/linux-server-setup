"""Exercise the installer's config entry point without host-side changes."""

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup as kit


class Install(unittest.TestCase):
    def setUp(self):
        memory = patch.object(Path, "read_text", return_value="MemTotal: 524288 kB")
        memory.start()
        self.addCleanup(memory.stop)
        self.host = {"protocols": []}
        self.config = {
            "swap": False,
            "network": {
                "mode": "nat",
                "public_ip": "203.0.113.8",
                "tcp": "35023:21000",
                "udp": "35023:21000",
                "ssh_external": 35022,
            },
            "host": "edge.example.org",
            "target": "origin.example.org",
            "protocols": ["vision"],
            "tailscale": True,
            "firewall": True,
        }
        self.commands = []
        self.listener = 'LISTEN 0 100 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3))'

        def run(*cmd, **kwargs):
            self.commands.append(cmd)
            return {"ss": self.listener, "sshd": "port 22", "ufw": ""}.get(cmd[0], "ok")

        def proxy(state):
            state["private"] = "test"
            kit.prepare(state)

        for target, replacement in [
            ("run", run),
            ("proxy", proxy),
            ("save", lambda s: None),
            ("install_core", lambda: None),
            ("check_pair", lambda c: None),
            ("vendor", lambda *args: None),
        ]:
            mock = patch.object(kit, target, replacement)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(
            kit.subprocess,
            "run",
            return_value=kit.subprocess.CompletedProcess([], 0, json.dumps({"BackendState": "Running"})),
        )
        mock.start()
        self.addCleanup(mock.stop)

    def install(self):
        kit.apply(self.host, self.config, "debian", "bookworm")

    def test_install_and_rerun(self):
        self.install()
        self.assertIn(("tailscale", "set", "--ssh=false", "--relay-server-port="), self.commands)
        self.assertEqual(kit.published(self.host), {"22/tcp", "21000/tcp"})
        self.assertTrue(self.host["shared"])
        before = copy.deepcopy(self.host)
        self.install()
        self.assertEqual(before, self.host)

    def test_migration(self):
        self.host.update(protocols=["vision"], users={"user1": {"vless": "old"}}, private="test")
        with self.assertRaisesRegex(ValueError, "shared"):
            self.install()
        self.config["shared"] = True
        self.install()
        self.assertNotEqual(self.host["users"]["user1"]["vless"], "old")

    def test_refuse_wrong_ssh_service(self):
        self.listener = self.listener.replace("sshd", "nginx")
        with self.assertRaisesRegex(ValueError, "SSH listener"):
            self.install()
        self.assertFalse(any(cmd[0] == "ufw" for cmd in self.commands))

    def test_no_udp_before_changes(self):
        self.config["network"]["udp"] = ""
        self.config["protocols"].append("hy2")
        self.config.update(cert=str(Path(__file__).resolve()), key=str(Path(__file__).resolve()))
        with self.assertRaisesRegex(ValueError, "udp"):
            self.install()
        self.assertFalse(any(cmd[0] == "apt-get" for cmd in self.commands))


if __name__ == "__main__":
    unittest.main()
