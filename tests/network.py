"""Exercise the installer's config entry point without host-side changes."""

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup as kit


class Inventory(unittest.TestCase):
    def setUp(self):
        self.host = {"protocols": []}
        self.results = {
            "systemctl": "netdata.service enabled\nxray.service enabled\nwarp-svc.service enabled",
            "sshd": "port 2223\npasswordauthentication no",
            "tailscale": '{"BackendState": "Running"}',
            "nft": "table inet filter {}",
        }
        for mock in [
            patch.object(kit, "probe", side_effect=lambda cmd, *args: self.results.get(cmd, "")),
            patch.object(kit.shutil, "which", side_effect=lambda cmd: cmd in self.results),
            patch.object(Path, "exists", return_value=False),
            patch.object(Path, "read_text", return_value="Filename Type\n/dev/sda partition"),
        ]:
            mock.start()
            self.addCleanup(mock.stop)

    def test_keep_external_by_default(self):
        questions = []

        def answer(question):
            questions.append(question)
            return "y" if question.startswith("Apply") else ""

        with patch("builtins.input", answer), patch("builtins.print") as output:
            config = kit.prompt(self.host)
        self.assertEqual(self.host, {"protocols": []})
        self.assertEqual(config, dict(network={"mode": "dedicated"}, swap=False, update=False,
                                      auto_update=True, firewall=False, tailscale=False))
        self.assertFalse(any(q.startswith("External ") for q in questions))
        self.assertIn("SSH port 2223", str(output.call_args_list))
        self.assertIn("connected", str(output.call_args_list))

    def test_review_only_enables_selected_component(self):
        def answer(question):
            return "y" if question.startswith(("Review", "External tailscale", "Apply")) else ""

        with patch("builtins.input", answer):
            config = kit.prompt(self.host)
        self.assertTrue(config["tailscale"])
        self.assertFalse(config["firewall"])
        self.assertNotIn("ssh", config)
        self.assertNotIn("monitor", config)

    def test_ownership_and_external_gateway(self):
        self.host.update(ssh=2223, firewall=True, tailscale=True, protocols=["vision"],
                         monitor=True, warp=True, warp_port=40002)
        external, _ = kit.inventory(self.host)
        self.assertEqual(external, {"swap", "warp"})
        self.host.pop("warp_port")
        self.assertEqual(kit.inventory(self.host)[0], {"swap"})

    def test_inactive_swap_and_iptables(self):
        self.results = {"iptables": "-P INPUT DROP"}
        with patch.object(Path, "read_text", return_value="/dev/sda none swap sw 0 0"):
            self.assertEqual(kit.inventory(self.host)[0], {"swap", "firewall"})

    def test_port_conflict_is_transport_specific(self):
        planned = {"protocols": ["hy2"]}
        with patch.object(kit.shutil, "which", return_value="ss"), patch.object(
            kit, "out", return_value="udp UNCONN 0 0 [::]:8443 [::]:*"
        ):
            with self.assertRaisesRegex(ValueError, "8443/udp"):
                kit.check_proxy_ports(self.host, planned)
            kit.check_proxy_ports(self.host, {"protocols": ["vless"]})
            kit.check_proxy_ports(planned, planned)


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
            ("write", lambda *args: None),
            ("save", lambda s: None),
            ("install_core", lambda: None),
            ("apt_update", lambda: None),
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

    def test_skipped_components_stay_unmanaged(self):
        external = {"ssh", "firewall", "tailscale", "monitor", "swap", "warp", "proxy"}
        with patch.object(kit, "inventory", return_value=(external, False)), patch(
            "builtins.input", side_effect=lambda q: "y" if q.startswith("Apply") else ""
        ):
            self.config = kit.prompt(self.host)
        self.install()
        self.assertFalse(any(self.host.get(key) for key in external))
        self.assertFalse(self.host["protocols"])
        for cmd in self.commands:
            self.assertNotIn(cmd[0], {"ufw", "tailscale", "warp-cli", "swapon"})
            self.assertNotIn("upgrade", cmd)
        for component in ("tailscale", "monitor", "warp", "proxy"):
            with self.assertRaises(ValueError):
                kit.remove(self.host, component)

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

    def test_default_routes(self):
        from urllib.parse import parse_qs, urlsplit

        del self.config["protocols"]
        self.config.update(
            host="203.0.113.8",
            sni="direct.example.org",
            ipv6="2001:db8::1",
            cdn="cdn.example.org",
            cert=__file__,
            key=__file__,
        )
        self.install()
        self.assertEqual(self.host["protocols"], ["vless", "hy2"])
        self.assertTrue(self.host["auto_update"])
        self.assertIn(("systemctl", "enable", "--now", "outpost-update.timer"), self.commands)
        self.assertEqual(
            kit.published(self.host), {"22/tcp", "21000/tcp", "21000/udp", "8443/tcp", "8443/udp"}
        )
        urls = [urlsplit(link) for link in kit.links(self.host, "user1")]
        self.assertEqual(len(urls), 5)
        for url in urls:
            params = parse_qs(url.query)
            if url.hostname == "cdn.example.org":
                self.assertEqual(url.scheme, "vless")
                self.assertEqual(params["host"], params["sni"])
                self.assertEqual(params["sni"], [url.hostname])
            else:
                self.assertEqual(params["sni"], ["direct.example.org"])
            self.assertEqual(url.port, 35023 if url.hostname == "203.0.113.8" else 8443)
        self.assertEqual(len(kit.config(self.host)["inbounds"]), 4)
        self.config["network"]["udp"] = ""
        self.install()
        self.assertEqual(len(list(kit.links(self.host, "user1"))), 4)
        self.assertEqual(len(kit.config(self.host)["inbounds"]), 3)

    def test_dedicated_and_disable(self):
        self.config = {
            "host": "edge.example.org",
            "cert": __file__,
            "key": __file__,
            "swap": False,
            "auto_update": False,
        }
        self.install()
        self.assertEqual(kit.published(self.host), {"22/tcp", "8443/tcp", "8443/udp"})
        self.assertFalse(self.host["auto_update"])
        self.config = {"swap": False}
        self.install()
        self.assertFalse(self.host["auto_update"])

    def test_shared_local_and_ipv6_port(self):
        self.config.update(protocols=["vless", "hy2"], ipv6="2001:db8::9", cert=__file__, key=__file__)
        self.config["network"].update(tcp="35023:8443", udp="35023:8443")
        self.install()
        self.assertEqual(len(kit.config(self.host)["inbounds"]), 2)
        self.assertEqual(len(list(kit.links(self.host, "user1"))), 4)

    def test_health_checks_extra_ipv6(self):
        self.config.update(
            protocols=["vless", "hy2"], ipv6="2001:db8::9", cert=__file__, key=__file__, tailscale=False
        )
        self.install()
        sockets = "tcp LISTEN *:21000 vps-xray\nudp UNCONN *:21000 vps-xray\ntcp LISTEN [::]:8443 vps-xray"
        with patch.object(kit, "service_up", return_value=True), patch.object(kit, "out") as inventory:
            inventory.return_value = sockets
            with self.assertRaisesRegex(ValueError, "hy28443"):
                kit.check(self.host)
            inventory.return_value += "\nudp UNCONN [::]:8443 vps-xray"
            kit.check(self.host)

    def test_reject_invalid_endpoints_before_install(self):
        self.config.update(protocols=["vless"], cert=__file__, key=__file__)
        for options in (
            {"ipv6": "::"},
            {"ipv6": "2001:db8::8", "ipv6_port": 22},
            {"cdn": "broken/path"},
            {"cdn": "edge.example.org", "cdn_port": 65536},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                kit.apply(self.host, {**self.config, **options}, "debian", "bookworm")
        self.assertFalse(any(cmd[0] == "apt-get" for cmd in self.commands))

    def test_dns_certificate(self):
        c = {
            "sni": "direct.example.org",
            "cdn": "cdn.example.org",
            "acme_email": "ops@example.org",
            "dns_credentials": "/root/token.ini",
        }
        kit.issue(c)
        self.assertIn("cdn.example.org,direct.example.org", self.commands[-1])
        self.assertIn("--keep-until-expiring", self.commands[-1])
        self.assertEqual(Path(c["cert"]).parent, Path(c["key"]).parent)


class Updates(unittest.TestCase):
    def test_signed_update(self):
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = root / "key"
            cli = root / "outpost"
            cli.write_text("previous")
            (root / "check.py").write_text("previous")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
            source = root / "setup.py"
            source.write_text(f"#!/usr/bin/env python3\nRELEASE = {kit.RELEASE + 1}\n")
            subprocess.run(
                ["ssh-keygen", "-Y", "sign", "-f", key, "-n", "outpost-release", source], check=True
            )
            original = kit.run

            def run(*args, **kwargs):
                if args[0] == "curl":
                    target = args[args.index("-o") + 1]
                    target.write_bytes((root / target.name).read_bytes())
                    return "200"
                else:
                    return original(*args, **kwargs)

            with patch.multiple(
                kit, ROOT=root, CLI=cli, run=run, RELEASE_KEY=key.with_suffix(".pub").read_text()
            ):
                with patch.object(kit, "RELEASE", kit.RELEASE + 2):
                    kit.self_update({})
                self.assertEqual(cli.read_text(), "previous")
                kit.self_update({"monitor": True})
                self.assertEqual(cli.read_text(), source.read_text())
                self.assertEqual((root / "check.py").read_text(), source.read_text())
                self.assertEqual((root / "outpost.previous").read_text(), "previous")
                source.write_text("tampered")
                with self.assertRaises(subprocess.CalledProcessError):
                    kit.self_update({})
                self.assertNotEqual(cli.read_text(), "tampered")


if __name__ == "__main__":
    unittest.main()
