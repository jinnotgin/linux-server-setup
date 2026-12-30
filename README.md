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

4. If you created a new SSH admin, log in from a second terminal and close the old access:

   ```sh
   ssh -p 2222 ops@your-server
   sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh
   ```

5. Check that another fresh login works before closing the original session.

### Servers already in use

The wizard labels each component **Managed** (recorded by Outpost), **External** (detected on the host) or **Missing** (no evidence found). Press Enter at `Review external components individually?` to skip them. Answer `y` to choose which ones to configure. Each external choice defaults to no. Existing swap is always left alone.

Even a stock SSH server counts as external. To stage a new admin on a fresh VPS, choose review and opt into SSH. If you keep an external firewall, open the required ports yourself. Package upgrades default to off when external components are detected.

Detection is best effort. It checks SSH settings, swap, firewall rules, Tailscale, WARP, Xray and common monitoring units. Custom installations may be missed. A listener on port 40001 alone does not verify a WARP gateway. Outpost checks a gateway when you choose to reuse it. When `ss` is available, setup checks new proxy ports for conflicts across all local addresses.

Discovery alone never adds a component to Outpost’s managed state. The wizard’s skip choices do not apply to `--config`. Review the fields in your JSON before running unattended setup.

## Commands

```sh
sudo outpost                 # menu and setup wizard
sudo outpost --config FILE   # unattended setup
sudo outpost check
sudo outpost add 2           # two more proxy users
sudo outpost qr user1        # links and QR codes; treat them as passwords
sudo outpost revoke user2
sudo outpost refresh         # after renewing a certificate
sudo outpost auto-update off # or on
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

The defaults are `vless` and `hy2`. On small servers, measure memory under load.

| Config ID | Profile | Direct / shared | Legacy WARP |
|---|---|---|---|
| vision | VLESS Vision REALITY | 10443 TCP | 10444 TCP |
| hy2 | Hysteria 2 | 8443 UDP | 8444 UDP |
| xreality | VLESS XHTTP REALITY | 11443 TCP | 11444 TCP |
| vless | VLESS XHTTP TLS | 8443 TCP | 8444 TCP |
| trojan | Trojan TLS | 9443 TCP | 9444 TCP |
| ss | Shadowsocks 2022 AES-128-GCM | 8388 TCP/UDP | 8389 TCP/UDP |

Direct and WARP logins share a port. The last column applies only to installs from before that change, until you pass `"shared": true`, which replaces all credentials.

- `vision` and `xreality` need no domain or certificate, only a `target`: another site supporting TLS 1.3 and HTTP/2.
- `hy2`, `vless` and `trojan` need a [certificate](#certificates).
- `xreality` has a [report of stalled downloads](https://github.com/XTLS/Xray-core/discussions/7766). Xray has deprecated `trojan` and `ss`.
- China [selectively blocks QUIC](https://gfw.report/publications/usenixsecurity25/en/), which `hy2` uses. No protocol guarantees access.

### Certificates

- **Automatic:** set `acme_email` and `dns_credentials`. This accepts the Let's Encrypt terms. The second is a root-owned, mode 600 file containing `dns_cloudflare_api_token = YOUR_TOKEN`, limited to DNS edits on the zones you need. Keep it in place, because renewal uses it. Each renewal briefly restarts the proxy.
- **Manual:** set `cert` (full chain) and `key` to absolute PEM paths, and run `sudo outpost refresh` after renewing.

Xray handles TLS directly. Certbot checks twice daily using DNS-01, so no Nginx or inbound validation ports are needed. The certificate must cover `sni`, which defaults to `host`, and `cdn` if you use one.

### CDN

`cdn` and `cdn_port` add a separate `vless` link through a CDN hostname. The default HTTPS port is 8443. Configure DNS, strict origin verification and any port translation with the provider. [Cloudflare's self-service terms](https://www.cloudflare.com/terms/) prohibit VPN and similar proxy services, so use this only where you have permission. The direct links still reveal the server's address, and `hy2` never uses the CDN.

### WARP

`hy2` and every other protocol can exit through WARP. Hysteria 2 uses UDP to reach the server. The managed WARP exit accepts Cloudflare’s terms, takes over the local WARP client and forwards only application TCP. For application UDP, set `warp_port` to a local WARP SOCKS5 gateway. Outpost checks UDP forwarding but cannot verify its exit IP.

## NAT VPS

Use this when the provider forwards only a few ports. In this example, public 35022 reaches SSH on 22, and public 35023 reaches 2200 for both TCP and UDP. The server also has its own IPv6 address, used on port 8443. Leave out `ipv6` and `ipv6_port` if yours has none.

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
  "protocols": ["vless", "hy2"],
  "shared": true,
  "host": "203.0.113.8",
  "sni": "edge.example.org",
  "ipv6": "2001:db8::8",
  "ipv6_port": 8443,
  "acme_email": "ops@example.org",
  "dns_credentials": "/root/cloudflare.ini",
  "warp": true,
  "count": 2,
  "firewall": true,
  "monitor": true,
  "tailscale_ssh": false
}
```

- If the provider forwards no TCP or no UDP, the affected protocol is offered over IPv6 only.
- The firewall opens the forwarded local ports on IPv6 too. Block them at the provider if you want only 8443 reachable there.
- Port lists accept `35023-35025:2200,35030` (public:local). Leave out the SSH port, and leave `udp` empty if the provider forwards only TCP. `ss` needs the same number on both.
- To create an admin, set `ssh` to the existing internal port. Log in through the public port to finalize. The internal port stays open.
- Leave `tailscale_ssh` off when SSH stays on port 22, or it will intercept the dashboard's connection.
- Hosting a Tailscale relay needs a UDP forward with the same number on both sides, set as `network.relay`.

Other modes are `dedicated` (default), `dual`, and `ipv6` or `tailscale`, which bind the proxies to the address in `host`.

## Unattended setup

Start from `example.json`, save it with mode 600 and pass it to `--config`. Unmentioned parts stay as they are, except swap and automatic updates, which are on unless set to `false`.

| Fields | Notes |
|---|---|
| `admin`, `public_key`, `password`, `ssh` | New sudo account and SSH port. Delete the password from the file afterwards |
| `protocols`, `host`, `target`, `count`, `warp`, and the certificate, CDN and IPv6 fields above | Replaces the enabled protocols and turns WARP off unless `warp` is true. `host` alone selects the default protocols. `count` applies only to the first install |
| `tailscale`, `tailscale_key_file`, `tailscale_ssh` | Without a key file, setup prints a sign-in link. Set up Tailscale's own SSH and [relay](https://tailscale.com/docs/features/peer-relay) policies separately |
| `monitor`, `heartbeat` | Checks every 20 minutes. Without a heartbeat URL, failures appear only in `journalctl -u vps-health` |
| `auto_update` | On by default. See [Updates](#updates) |
| `update`, `firewall` | Never removes packages or reboots |

## Updates

Each server checks the latest GitHub release daily and installs it only if it is newer and correctly signed. This updates Outpost itself, not Xray, system packages or the dashboard. Check now with `sudo outpost self-update`, and see past results with `journalctl -u outpost-update`.

To roll back, turn automatic updates off, then copy `/etc/outpost/outpost.previous` over `/usr/local/sbin/outpost` (mode 755) and over `check.py` and `renew.py` in `/etc/outpost` if they exist (mode 600).

**Publish a release.** Increase `RELEASE` in `setup.py`, commit all changes on main, then run `sh release.sh sign` and the push command it prints. Signing uses `~/.config/outpost/release` locally. Keep an offline backup and never upload the private key. The signed Git tag carries the installer signature.

GitHub Actions tests pull requests, main and version tags. Only a version tag on main with matching version and valid signatures publishes `setup.py` and `setup.py.sig`. To retry publication, run the Outpost workflow from main with the signed tag while the installer and signing script are unchanged. Each host independently checks the installer against its installed public key before updating.

VPS Kit and Server Kit installs are detected and keep their file names.

## Tests

`python3 tests/network.py` and `python3 tests/dashboard.py` need only Python and OpenSSH. `tests/run.sh` (Docker) sends traffic through every profile. `tests/vm.sh ubuntu-22.04` ([Lima](https://lima-vm.io)) runs a full install, reboot and removal on a real VM, then deletes it.

Not covered: real Tailscale and WARP sign-in, a real NAT provider, live certificate issuance, CDN routing, amd64, phone apps, and access from China. Try one disposable server first.
