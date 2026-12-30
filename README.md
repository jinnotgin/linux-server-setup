# Outpost

Provision, harden, and manage Linux servers from a single script: staged SSH hardening, UFW firewall, swap, Tailscale, Xray proxies, and health monitoring. Every component is optional, and you can rerun Outpost at any time to change your setup.

**Supported platforms:** Debian 12/13 and Ubuntu 22.04/24.04 with systemd (`amd64` or `arm64`). No Docker required on the server.

## How it works

```text
 your computer ──SSH tunnel──▶ controller: dashboard/server.py
                                      │  SSH over Tailscale (one restricted command)
                     ┌────────────────┼────────────────┐
                     ▼                ▼                ▼
                  VPS: outpost     VPS: outpost     VPS: outpost
                     │
                     ├─ sshd, UFW, swap, Tailscale   (configured in place)
                     ├─ vps-proxy.service            (single Xray process, all profiles)
                     └─ vps-health.timer             (health check every 20 minutes)
```

- **Single-file installer:** `setup.py` is the entire tool. It stores managed state and secrets in `/etc/outpost` (root-only, mode `700`) and only modifies components it owns on later runs.
- **Safe SSH rollout:** Existing SSH access stays open until you sign in with the new admin account and run `finalize-ssh`.
- **Direct + WARP proxy profiles:** Each proxy user gets a direct profile and, when WARP is enabled, a second profile routed through Cloudflare WARP. If WARP goes down, the WARP profile fails closed instead of leaking the server's IP.
- **Least-privilege fleet console:** The optional [fleet dashboard](dashboard/README.md) can view server status, add or revoke proxy users, and reload Xray—nothing else.

---

## Quick start

### Before you start

1. Take a snapshot at your VPS provider, keep your current SSH session open, and make sure you have provider console access. A run cannot be rolled back as a whole.
2. In your provider's firewall, allow your new SSH port (default `2222` if hardening SSH) and any [proxy ports](#proxies) you plan to use.

### Install and run

Copy `setup.py` to the server, install it, and launch the interactive wizard:

```sh
sudo install -m 755 setup.py /usr/local/sbin/outpost
sudo outpost
```

### How the wizard handles existing services

Before prompting, the wizard scans the host and labels each component:

| Label | Meaning | Default action |
|---|---|---|
| **Managed** | Previously configured by Outpost | Managed normally |
| **External** | Detected on the host outside Outpost | Skipped unless you opt in |
| **Missing** | No existing setup detected | Offered normally |

At the `Review external components individually?` prompt:

- Press **Enter** (`N`) to leave all external components untouched.
- Answer **`y`** to review them one by one (each still defaults to `N`).

> **Note for fresh servers:** Even a stock SSH server is labeled **External**, because Outpost cannot tell whether you customized it. To create a new sudo admin and harden SSH on a fresh VPS, answer `y` to review external components and opt into SSH.

Additional safeguards when external components are detected:

- Existing swap is always left alone.
- Package upgrades default to **off**.
- If you keep an external firewall, open the required ports yourself.
- Detection is best-effort (checks `sshd -T`, active/configured swap, UFW/nftables/iptables, Tailscale, WARP, Xray, and common monitoring units) and never adds a component to Outpost's managed state unless you opt in.
- A listener on port `40001` alone does not verify a WARP gateway; Outpost probes the gateway when you choose to reuse it.
- When `ss` is available, setup checks new proxy ports for conflicts across all local addresses before making changes.

### Finalize SSH hardening

If you created a new SSH admin, open a **second** terminal, test the new login, and then lock down old SSH access:

```sh
ssh -p 2222 ops@your-server
sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh
```

Verify that another fresh SSH login succeeds before closing your original session.

---

## Commands

| Command | Purpose |
|---|---|
| `sudo outpost` | Interactive menu and setup wizard |
| `sudo outpost setup` | Run the setup wizard directly |
| `sudo outpost --config FILE` | Run unattended setup from a `chmod 600` JSON file |
| `sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh` | Lock down SSH after testing the new admin session |
| `sudo outpost check` | Verify managed services, listeners, Tailscale, and WARP |
| `sudo outpost add N` | Add `N` proxy user credentials |
| `sudo outpost qr USER` | Print share links and terminal QR codes for `USER` (treat as passwords) |
| `sudo outpost revoke USER` | Revoke one proxy user (use `remove proxy` to remove the last user) |
| `sudo outpost refresh` | Reload Xray (for example, after renewing a manual certificate) |
| `sudo outpost remove NAME` | Remove `proxy`, a protocol (`vision`, `hy2`, `xreality`, `vless`, `trojan`, `ss`), `warp`, `tailscale`, `swap`, or `monitor` |
| `sudo outpost self-update` | Check for and install a newer signed Outpost release now |
| `sudo outpost auto-update on\|off` | Enable or disable daily automatic Outpost updates |

**Side effects to keep in mind:**

- Adding, revoking, or refreshing proxy users restarts `vps-proxy` and drops active proxy connections.
- `remove` only tears down Outpost-managed units/config; it leaves installed packages, user accounts, SSH hardening, and your own firewall rules in place.

---

## Proxies

The default protocols are `vless` and `hy2`. On low-memory servers, measure memory usage under load before enabling multiple protocols or WARP.

| Config ID | Protocol | Default port | Requirement | Notes |
|---|---|---|---|---|
| `vless` | VLESS XHTTP TLS | `8443/tcp` | [Certificate](#certificates) | Default; optional [CDN](#cdn) support |
| `hy2` | Hysteria 2 | `8443/udp` | [Certificate](#certificates) | Default; uses QUIC ([selectively blocked in China](https://gfw.report/publications/usenixsecurity25/en/)) |
| `vision` | VLESS Vision REALITY | `10443/tcp` | `target` host | No domain or certificate needed |
| `xreality` | VLESS XHTTP REALITY | `11443/tcp` | `target` host | No domain or certificate needed; [known stalled-download report](https://github.com/XTLS/Xray-core/discussions/7766) |
| `trojan` | Trojan TLS | `9443/tcp` | [Certificate](#certificates) | Deprecated by Xray |
| `ss` | Shadowsocks 2022 AES-128-GCM | `8388/tcp+udp` | None | Deprecated by Xray |

- **No protocol guarantees access** on restrictive networks.
- **REALITY (`vision`, `xreality`):** Set `target` to another hostname that supports TLS 1.3 and HTTP/2.
- **Shared vs. legacy WARP ports:** New installs share a single port per protocol for both direct and WARP logins. Legacy installs from before shared listeners use `port + 1` (`10444`, `8444`, `11444`, `9444`, `8389`) for WARP until you pass `"shared": true`, which rotates all credentials (every client must reimport profiles).

### Certificates

Xray terminates TLS directly, so no Nginx or inbound HTTP validation port is required. The certificate must cover `sni` (which defaults to `host`) and `cdn` if configured.

- **Automatic (Let's Encrypt DNS-01 via Cloudflare):** Set `acme_email` (accepts Let's Encrypt terms) and `dns_credentials`. The credentials file must be root-owned, mode `600`, and contain:

  ```ini
  dns_cloudflare_api_token = YOUR_TOKEN
  ```

  Scope the token to DNS edits on only the required zones, and keep the file in place for automatic renewals. Certbot checks twice daily; each actual renewal briefly restarts the proxy.
- **Manual:** Set `cert` (fullchain PEM) and `key` (private key PEM) to absolute paths, and run `sudo outpost refresh` whenever you renew them.

### CDN

Setting `cdn` and `cdn_port` (default `8443`) adds an extra `vless` share link routed through a CDN hostname:

- Configure DNS, strict origin TLS verification, and any port translation with your CDN provider.
- Direct links still reveal the server's real IP, and `hy2` never uses the CDN.
- [Cloudflare's self-service terms](https://www.cloudflare.com/terms/) prohibit VPN and proxy services; use a CDN only where permitted.

### WARP

Every protocol—including `hy2`—can exit through Cloudflare WARP:

- **Managed WARP (`"warp": true`):** Accepts Cloudflare's terms, takes over the local `warp-cli` client on loopback port `40001`, and forwards **application TCP only** (Hysteria 2 still uses UDP between client and server).
- **External WARP gateway (`"warp": true, "warp_port": PORT`):** Points Outpost at an existing local unauthenticated WARP SOCKS5 gateway that supports `UDP ASSOCIATE` for **application TCP + UDP**. Outpost probes UDP forwarding, though it cannot verify the UDP exit IP.

---

## Network modes & NAT VPS

Outpost supports five network modes under `network.mode`:

| Mode | Use when |
|---|---|
| `dedicated` *(default)* | Standard server with a public IPv4 address |
| `dual` | Server with public IPv4 and IPv6 |
| `ipv6` | IPv6-only server; binds proxies to the address in `host` |
| `tailscale` | Private tailnet-only proxies; binds to the server's Tailscale IPv4 (`100.64.0.0/10`) in `host` |
| `nat` | Shared public IPv4 with limited provider-forwarded ports (requires `"shared": true`) |

### NAT VPS example

Use `nat` mode when your provider forwards only specific ports. In this example, public `35022` forwards to SSH on `22`, public `35023` forwards to local `2200` for TCP and UDP, and the server also serves proxies on its own IPv6 address on port `8443` (omit `ipv6` and `ipv6_port` if you do not have IPv6):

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

**NAT rules and caveats:**

- **Port pools (`tcp`, `udp`):** Comma-separated entries like `35023-35025:2200,35030` (`public:local`, or `port` when both match). Exclude the SSH port, and leave `udp` empty if only TCP is forwarded. `ss` requires the same port number on both sides.
- **IPv6 fallback:** If TCP or UDP forwarding is absent on IPv4, the affected protocol (`vless` or `hy2`) is served over IPv6 only. Note that UFW opens forwarded local ports on IPv6 as well—block them at the provider if you only want `ipv6_port` reachable on IPv6.
- **SSH admin creation:** Set `ssh` to the existing `ssh_internal` port. Sign in through `ssh_external` to run `finalize-ssh`. The internal port remains open.
- **Tailscale SSH:** Keep `"tailscale_ssh": false` when SSH stays on port `22`, otherwise Tailscale SSH intercepts the fleet dashboard's OpenSSH connection.
- **Tailscale peer relay:** Requires a same-number UDP forward configured as `network.relay`.

---

## Unattended setup (`--config`)

Start from [example.json](example.json), restrict its permissions, and pass it to `--config`:

```sh
chmod 600 config.json
sudo outpost --config config.json
```

**Important differences from the interactive wizard:**

- `--config` does **not** apply the wizard's external-component skip defaults—it executes whatever fields you specify. Review your JSON carefully before running it on an existing server. (Outpost still refuses to overwrite unmanaged `00-outpost.conf`, `vps-proxy`, `vps-health`, or occupied proxy ports.)
- Omitted sections stay as they are, **except** `swap` (defaults to `true`) and `auto_update` (defaults to `true` on first install, or keeps its saved setting on reruns).

### Configuration reference

| Fields | Behavior |
|---|---|
| `update`, `firewall`, `swap` | Package upgrades (never removes packages or reboots), UFW inbound deny, and 512 MiB swap file (`swap` defaults to `true`) |
| `admin`, `public_key`, `password`, `ssh` | Stages a new sudo user and SSH port. Delete `password` from the JSON file afterward |
| `network` | Network layout object (`mode`, and NAT fields `public_ip`, `ssh_external`, `ssh_internal`, `tcp`, `udp`, `relay`) |
| `protocols`, `host`, `target`, `count`, `shared`, `warp`, `warp_port` | Replaces enabled protocols and turns WARP off unless `warp` is `true`. Providing `host` without `protocols` selects the default protocols. `count` applies only on first proxy install |
| `sni`, `acme_email`, `dns_credentials`, `cert`, `key`, `cdn`, `cdn_port`, `ipv6`, `ipv6_port` | TLS certificate, CDN, and NAT IPv6 options (requires at least one TLS protocol) |
| `tailscale`, `tailscale_key_file`, `tailscale_ssh` | Without a private `tailscale_key_file` (mode `600`), setup prints a sign-in URL. Configure Tailscale's own SSH and [peer relay](https://tailscale.com/docs/features/peer-relay) ACL policies separately |
| `monitor`, `heartbeat` | Runs health checks every 20 minutes. Without an HTTPS `heartbeat` URL, failures are logged only to `journalctl -u vps-health` |
| `auto_update` | Defaults to `true`. See [Updates & rollback](#updates--rollback) |

---

## Updates & rollback

Each host checks the latest GitHub release daily via `outpost-update.timer` and installs it only if the release number is higher and its Ed25519 signature matches the public key embedded in Outpost.

- **Scope:** Updates Outpost itself—not Xray, OS packages, or the fleet dashboard.
- **Inspect or trigger:** Run `sudo outpost self-update` to check immediately, `journalctl -u outpost-update` to view history, or `sudo outpost auto-update off` to disable.
- **Legacy installs:** Existing VPS Kit (`/etc/vps-kit`) and Server Kit (`/etc/server-kit`) installs are detected automatically and keep their original file names.

### Roll back an Outpost update

1. Disable automatic updates: `sudo outpost auto-update off`
2. Restore `/etc/outpost/outpost.previous` over `/usr/local/sbin/outpost` (mode `755`).
3. If `/etc/outpost/check.py` or `/etc/outpost/renew.py` exist, copy `/etc/outpost/outpost.previous` over them too (mode `600`).

---

## Troubleshooting

- **Setup stopped partway:** Fix the reported error and rerun with the same settings.
- **Proxy is down:** Run `sudo outpost check` and inspect `journalctl -u vps-proxy`.
- **Locked out of SSH:** Open your VPS provider's console and run the commands below to restore port `22` access (older installs use `00-server-kit.conf` or `00-vps-kit.conf`):

  ```sh
  mv /etc/ssh/sshd_config.d/00-outpost.conf /root/
  ufw allow 22/tcp
  sshd -t && systemctl daemon-reload
  systemctl is-active -q ssh.socket && systemctl restart ssh.socket
  systemctl restart ssh
  ```

---

## Development

### Tests

| Command | Requirements | Coverage |
|---|---|---|
| `python3 tests/network.py` | Python, OpenSSH | Network allocation, inventory detection, setup/rerun, update verification |
| `python3 tests/dashboard.py` | Python, OpenSSH | Fleet console API, auth, conflict detection |
| `tests/run.sh` | Docker | End-to-end proxy traffic across every protocol |
| `tests/vm.sh ubuntu-22.04` | [Lima](https://lima-vm.io) | Full install, reboot, and removal on a real VM (deleted afterward) |

**Not covered by automated tests:** live Tailscale or WARP sign-in, real NAT providers, live Let's Encrypt issuance, CDN routing, `amd64` full-install tests, mobile clients, and real-world access from China. Test changes on a disposable server first.

### Publishing a release

1. Increment `RELEASE` in `setup.py` and commit all changes on `main`.
2. Run `sh release.sh sign`, then run the `git push --atomic ...` command it prints.
   - Local signing uses `~/.config/outpost/release` (keep an offline backup; never upload the private key).
   - The signed Git tag embeds the installer signature.
3. GitHub Actions tests pull requests, `main`, and version tags. Only a signed version tag on `main` whose `RELEASE` number and signatures match publishes `setup.py` and `setup.py.sig`.
   - To retry a failed publication, re-run the Outpost workflow from `main` with the signed tag while `setup.py` and `release.sh` are unchanged.
