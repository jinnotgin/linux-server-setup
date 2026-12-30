# Outpost

Set up, secure and manage Linux servers from one place: hardened SSH, firewall, swap, Tailscale, proxies and health checks. Everything is optional, and you can rerun it to change your choices.

**Supported:** Debian 12/13 and Ubuntu 22.04/24.04 with systemd, on amd64 or arm64. No Docker on the server.

## How it works

```text
 your computer ──SSH tunnel──▶ controller: dashboard/server.py
                                      │  SSH over Tailscale, one permitted command
                     ┌────────────────┼────────────────┐
                     ▼                ▼                ▼
                  VPS: outpost     VPS: outpost     VPS: outpost
                     │
                     ├─ sshd, UFW, swap, Tailscale   (configured in place)
                     ├─ vps-proxy.service            (one Xray process, all profiles)
                     └─ vps-health.timer             (check every 20 minutes)
```

- `setup.py` is the whole installer. It records what it manages in `/etc/outpost` (root only, contains secrets) and later runs change only those parts.
- Each proxy user gets a direct login and, if WARP is enabled, a second one that exits through Cloudflare. If WARP is down, that login fails instead of exposing the server's address.
- The old SSH access stays open until you log in with the new account and run `finalize-ssh`.
- The [dashboard](dashboard/README.md) can read status, add or revoke proxy users and reload the proxy. Nothing else.

## Quick start

1. Take a snapshot, keep your SSH session open and have the provider's console ready. A run cannot be undone as a whole.
2. In the provider's firewall, allow the new SSH port (default 2222) and the [proxy ports](#proxies) you choose.
3. Copy `setup.py` to the server and run

   ```sh
   sudo install -m 755 setup.py /usr/local/sbin/outpost
   sudo outpost
   ```

4. From a second terminal, log in with the new account and close the old access:

   ```sh
   ssh -p 2222 ops@your-server
   sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh
   ```

5. Check that another fresh login works before closing the original session.

## Commands

```sh
sudo outpost                 # menu and setup wizard
sudo outpost --config FILE   # unattended setup
sudo outpost check
sudo outpost add 2           # two more proxy users
sudo outpost qr user1        # links and QR codes; treat them as passwords
sudo outpost revoke user2
sudo outpost refresh         # after renewing a certificate
sudo outpost remove NAME     # proxy, a protocol, warp, tailscale, swap or monitor
```

Changing proxy users restarts the proxy and drops active connections. Removing components leaves installed packages, accounts, SSH hardening and your own firewall rules in place.

## If something goes wrong

- **Setup stopped part way.** Fix the reported problem and run it again with the same settings.
- **Locked out of SSH.** From the provider console, run the following, then connect on port 22 again. Older installs use `00-server-kit.conf` or `00-vps-kit.conf`.

  ```sh
  mv /etc/ssh/sshd_config.d/00-outpost.conf /root/
  ufw allow 22/tcp
  sshd -t && systemctl daemon-reload
  systemctl is-active -q ssh.socket && systemctl restart ssh.socket
  systemctl restart ssh
  ```

- **Proxy down.** Run `sudo outpost check` and `journalctl -u vps-proxy`.

## Proxies

The wizard suggests `vision`, plus `hy2` with at least 384 MiB of RAM.

| Config ID | Profile | Direct / shared | Legacy WARP |
|---|---|---|---|
| vision | VLESS Vision REALITY | 10443 TCP | 10444 TCP |
| hy2 | Hysteria 2 | 443 UDP | 444 UDP |
| xreality | VLESS XHTTP REALITY | 11443 TCP | 11444 TCP |
| vless | VLESS XHTTP TLS | 443 TCP | 444 TCP |
| trojan | Trojan TLS | 8443 TCP | 8444 TCP |
| ss | Shadowsocks 2022 AES-128-GCM | 8388 TCP/UDP | 8389 TCP/UDP |

Direct and WARP logins share a port. The last column applies only to installs from before that change, until you pass `"shared": true`, which replaces all credentials.

- `vision` and `xreality` need no domain or certificate, only a `target`: another site supporting TLS 1.3 and HTTP/2.
- `hy2`, `vless` and `trojan` need a trusted certificate for your hostname. Outpost doesn't issue or renew it.
- `xreality` has a [report of stalled downloads](https://github.com/XTLS/Xray-core/discussions/7766). Xray has deprecated `trojan` and `ss`.
- China [selectively blocks QUIC](https://gfw.report/publications/usenixsecurity25/en/), which `hy2` uses. No protocol guarantees access.

**WARP** takes over the machine's Cloudflare client and accepts its terms. It carries TCP only. For UDP, set `warp_port` to a WARP SOCKS5 gateway you run on the same server; Outpost can confirm it forwards UDP, not which address the traffic leaves from.

## NAT VPS

Use this when the provider forwards only a few ports. In this example, public 35022 reaches SSH on 22, and public 35023 reaches 2200 for both TCP and UDP. That one number is enough for `vision` and `hy2`.

```json
{
  "network": {
    "mode": "nat",
    "public_ip": "203.0.113.8",
    "ssh_external": 35022,
    "ssh_internal": 22,
    "tcp": "35023:2200",
    "udp": "35023:2200",
    "relay": 0
  },
  "protocols": ["vision", "hy2"],
  "shared": true,
  "host": "edge.example.org",
  "target": "origin.example.org",
  "cert": "/etc/letsencrypt/live/edge.example.org/fullchain.pem",
  "key": "/etc/letsencrypt/live/edge.example.org/privkey.pem",
  "warp": true,
  "count": 2,
  "firewall": true,
  "monitor": true,
  "tailscale_ssh": false
}
```

- Port lists accept `35023-35025:2200,35030` (public:local). Leave out the SSH port, and leave `udp` empty if the provider forwards only TCP. `ss` needs the same number on both.
- To create an admin, set `ssh` to the existing internal port. Log in through the public port to finalize. The internal port stays open.
- Leave `tailscale_ssh` off when SSH stays on port 22, or it will intercept the dashboard's connection.
- Hosting a Tailscale relay needs a UDP forward with the same number on both sides, set as `network.relay`.

Other modes are `dedicated` (default), `dual`, and `ipv6` or `tailscale`, which bind the proxies to the address in `host`.

## Unattended setup

Start from `example.json`, save it with mode 600 and pass it to `--config`. Unmentioned parts stay as they are, except swap, which is added if missing unless `"swap": false`.

| Fields | Notes |
|---|---|
| `admin`, `public_key`, `password`, `ssh` | New sudo account and SSH port. Delete the password from the file afterwards |
| `protocols`, `host`, `target`, `cert`, `key`, `count`, `warp` | Replaces the enabled protocols and turns WARP off unless `warp` is true. `count` applies only to the first install |
| `tailscale`, `tailscale_key_file`, `tailscale_ssh` | Without a key file, setup prints a sign-in link. Set up Tailscale's own SSH and [relay](https://tailscale.com/docs/features/peer-relay) policies separately |
| `monitor`, `heartbeat` | Checks every 20 minutes. Without a heartbeat URL, failures appear only in `journalctl -u vps-health` |
| `update`, `firewall` | Never removes packages or reboots |

## Upgrading

Install the new `setup.py` over `/usr/local/sbin/outpost`, then apply `{"swap": false, "monitor": true}` if you use monitoring. VPS Kit and Server Kit installs are detected and keep their file names; point any scripts, sudoers entries and forced SSH commands at the new path.

## Tests

`python3 tests/network.py` and `python3 tests/dashboard.py` need only Python. `tests/run.sh` (Docker) sends traffic through every profile. `tests/vm.sh ubuntu-22.04` ([Lima](https://lima-vm.io)) runs a full install, reboot and removal on a real VM, then deletes it.

Not covered: real Tailscale and WARP sign-in, a real NAT provider, amd64, phone apps, and access from China. Try one disposable server first.
