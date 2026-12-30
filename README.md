# Outpost

Provision, secure and manage your Linux servers from one place.

Outpost prepares a fresh Debian or Ubuntu VPS, from 128 MiB upward, and lets you change the setup later by running the same command again. Everything is optional: hardened SSH, a firewall, swap, Tailscale, health checks and proxy profiles. A separate dashboard shows all your servers in one place.

**Supported:** Debian 12/13 and Ubuntu 22.04/24.04 with systemd, on amd64 or arm64.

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

- **`setup.py`** is the whole installer. It has no dependencies beyond Python 3 and runs on each VPS as `/usr/local/sbin/outpost`. With no arguments it asks questions; with `--config file.json` it runs unattended.
- **State** lives in `/etc/outpost/state.json`, readable only by root. It records what Outpost manages. Later runs read it to add, change or remove only those parts, and firewall rules are tagged so your own rules stay untouched.
- **Proxy exits** are chosen by credential. Each user gets one login that exits directly and, if WARP is enabled, another that exits through Cloudflare. Both use the same port. If WARP is down, its logins fail instead of falling back to your server's address.
- **SSH changes happen in two stages.** The old port keeps working until you log in with the new account and run `finalize-ssh`, which reduces the chance of locking yourself out.
- **The dashboard** stores no server data. It asks each VPS for its status over SSH and can only add a user, revoke a user or reload the proxy.

No container engine runs on the VPS. Docker and VMs are only used for tests.

## Quick start

Take a snapshot and keep the provider's console available: Outpost changes the host and cannot undo a whole run. Copy `setup.py` to the server, then

```sh
sudo install -m 755 setup.py /usr/local/sbin/outpost
sudo outpost
```

Then follow [First deployment](#first-deployment-on-a-dedicated-address), or read [NAT VPS](#shared-ipv4-and-nat-vps) first if your provider gives you only a few forwarded ports.

| Command | Purpose |
|---|---|
| `sudo outpost` | Menu and setup wizard |
| `sudo outpost --config FILE` | Unattended setup |
| `sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh` | Close the old SSH access, run from the new login |
| `sudo outpost check` | Health check now |
| `sudo outpost add 2` | Add two proxy users |
| `sudo outpost qr user1` | Show a user's links and QR codes |
| `sudo outpost revoke user2` | Revoke a user |
| `sudo outpost refresh` | Rebuild the proxy config, for example after renewing a certificate |
| `sudo outpost remove NAME` | Remove `proxy`, one protocol, `warp`, `tailscale`, `swap` or `monitor` |

### If something goes wrong

- **Setup stopped part way.** Fix the reported problem and run the same command or config again. If it stopped while creating the admin account, use the same account name.
- **Locked out of SSH.** From the provider console, run the following, then connect on port 22 again. Older installs use `00-server-kit.conf` or `00-vps-kit.conf`.

  ```sh
  mv /etc/ssh/sshd_config.d/00-outpost.conf /root/
  ufw allow 22/tcp
  sshd -t && systemctl daemon-reload
  systemctl is-active -q ssh.socket && systemctl restart ssh.socket
  systemctl restart ssh
  ```

- **Proxy down.** Run `sudo outpost check` and `journalctl -u vps-proxy`.

### Upgrading Outpost

Install the new `setup.py` over `/usr/local/sbin/outpost`. If you use monitoring, run `sudo outpost --config` with `{"swap": false, "monitor": true}` to refresh its private copy. Installs from when this was called VPS Kit or Server Kit are detected and keep their existing directory, firewall tags, SSH file and swap file. Point any sudoers entries, forced SSH commands and scripts at `/usr/local/sbin/outpost`, then delete `/usr/local/sbin/vps-kit` or `/usr/local/sbin/server-kit`.

## Shared IPv4 and NAT VPS

Choose **nat** when the provider forwards a few ports to your server. Copy the provider's actual mappings. Outpost does not change the provider firewall, request new forwards or verify upstream reachability. Keep the provider console and current SSH session available.

For example, suppose SSH is forwarded from 35022 to 22 and you have one additional public number 35023 for both TCP and UDP. Configure your DNS and certificate first, then use the wizard or merge these fields into a private JSON config.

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

Replace sample values. This example omits account creation and Tailscale enrollment. Add their configuration below or use interactive setup. The public hostname must resolve to the shared address. Supply a certificate matching that hostname for Hysteria 2. Vision uses TCP and Hysteria 2 uses UDP on local 2200. QR links advertise 35023. Direct and WARP logins use distinct credentials on each listener. WARP's application UDP limitations still apply.

- Use comma-separated public ports, inclusive ranges or translated ranges. For example, `35023-35025:2200,35030` maps 35023–35025 to 2200–2202 and 35030 to itself. Limit each pool to 1024 entries. Leave UDP empty on TCP-only providers. Exclude SSH. Shadowsocks needs an identical TCP and UDP pair. The allocator retains existing assignments where possible. Reimport changed links after pool edits.
- Use the **existing internal SSH port** for the `ssh` config field when creating an admin. Keep the provider forward. Log in from a second terminal with `ssh -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -p 35022 ops@edge.example.org` in this example. Run `sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh` there. Verify another fresh login. Finalization disables password and root access and preserves the internal listener. Do not close port 22 when it is the provider's SSH destination.
- Relay hosting defaults off on NAT. To opt in, include a UDP mapping with identical public and internal ports in the pool and set `network.relay` to that number. Tailscale can still use other relays without hosting one. The dashboard connects over Tailscale to the internal SSH port. On NAT hosts retaining 22, leave `tailscale_ssh` false so OpenSSH handles dashboard keys.
- Use `dedicated` for normal public hosts, `dual` for dual-stack inventory, `ipv6` to bind proxies to a specific local IPv6 literal or `tailscale` to bind proxies to the node's Tailscale IPv4. The latter two use the supplied address as the client endpoint. They do not restrict management SSH. For TLS, the certificate needs to cover the endpoint. Dedicated and dual use the system's wildcard listeners.
- **Migration** — New proxy installations share ports by default. Existing installs retain separate listeners on refresh, add and revoke. To migrate, reselect protocols and choose shared listeners or pass `"shared": true`. This rotates all credentials so old WARP clients cannot silently connect as direct clients. Reimport all profiles. NAT requires shared listeners. Keep a snapshot for rollback. When changing network settings on an active proxy, include its complete desired protocol and WARP configuration.

## First deployment on a dedicated address

1. Take a snapshot. Keep your original SSH session open. Allow TCP 22 and your new port (default 2222) in the provider firewall. Start with a standard OpenSSH installation listening on 22. Check for existing UFW rules, SSH overrides and services using the ports below. UFW switches to default deny incoming. Pre-existing allow and limit rules remain.
2. Install the script and start the wizard as shown in [Quick start](#quick-start). Install Python 3 first if it is missing.
3. Choose a **new** sudo username, paste your public key and set a unique sudo password. While staging, the old SSH authentication policy still applies, including to the new account. Complete the next step promptly. If other components fail after staging, finish SSH separately.
4. From another terminal, sign in with the key and confirm sudo works. Replace the account, port and address as needed.

   ```sh
   ssh -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -p 2222 ops@your-server
   sudo -v
   sudo --preserve-env=SSH_CONNECTION outpost finalize-ssh
   ```

5. Test another fresh login before ending your recovery session. Verify TCP 22 is closed publicly and remove it from the provider firewall. The script checks sshd configuration and listeners and attempts to restore its previous drop-in on failure. The `SSH_CONNECTION` check is a safeguard against mistakes, not proof of key authentication. Custom Match blocks and provider firewalls need independent review. Recovery steps are under [If something goes wrong](#if-something-goes-wrong).

## Profiles and ports

Choose proxy setup explicitly. Enter a public DNS name or IPv4 address for the VPS. The interactive default for a fresh installation is Vision, plus Hysteria 2 when the kernel reports at least 384 MiB. Existing selections are preserved at the prompt. These are starting points, not capacity guarantees. One pinned Xray process serves all profiles. This keeps the service count low. We haven't benchmarked it against standalone Hysteria.

New installs use the third column for both paths on dedicated hosts. The last column applies only to existing separate-port deployments. NAT uses your allocated ports instead.

| Config ID | Profile | Direct / shared | Legacy WARP |
|---|---|---|---|
| vision | VLESS Vision REALITY | 10443 TCP | 10444 TCP |
| hy2 | Hysteria 2 | 443 UDP | 444 UDP |
| xreality | VLESS XHTTP REALITY | 11443 TCP | 11444 TCP |
| vless | VLESS XHTTP TLS | 443 TCP | 444 TCP |
| trojan | Trojan TLS | 8443 TCP | 8444 TCP |
| ss | Shadowsocks 2022 AES-128-GCM | 8388 TCP/UDP | 8389 TCP/UDP |

Open only the selected ports at the provider. The existing vless profile keeps its original ports. REALITY profiles share a generated server key pair and short ID. Supply a separate reachable TLS 1.3 hostname on port 443 for `target`, preferably a site you control supporting HTTP/2. These profiles don't need a local certificate. The hy2, vless and trojan options require an existing trusted full chain and matching unencrypted key, both absolute PEM paths matching the VPS hostname. Setup rejects a certificate and key that do not belong together. Run `sudo outpost refresh` after renewal. Xray handles TLS directly. No certificate issuer or Nginx is installed.

[REALITY](https://github.com/XTLS/REALITY) and [XHTTP](https://github.com/XTLS/Xray-core/discussions/4113) are separate choices. XHTTP with REALITY remains optional given a [report of intermittent stalls](https://github.com/XTLS/Xray-core/discussions/7766) on this version. [Xray's native Hysteria transport](https://xtls.github.io/en/config/transports/hysteria.html) provides a QUIC alternative where UDP is usable. The pinned build warns about the deprecation of Trojan, Shadowsocks and the blackhole outbound. Retest before upgrading. [Independent measurements](https://gfw.report/publications/usenixsecurity25/en/) document selective QUIC blocking. No profile guarantees reachability. Test from the intended networks.

### WARP and UDP

The transport to the VPS and the traffic leaving it are separate. Hysteria 2 always connects via UDP, even when forwarding a TCP application stream. Direct profiles allow UDP forwarding with compatible clients.

- With `"warp": true`, the installer accepts Cloudflare terms, registers a dedicated client if needed and changes it to local proxy mode on 127.0.0.1 port 40001. This mode rejects application UDP on WARP profiles. [Cloudflare's mode documentation](https://developers.cloudflare.com/warp-client/warp-modes/) describes SOCKS5 without guaranteeing UDP ASSOCIATE. Xray has no direct fallback for WARP profiles.
- For opt-in UDP, set `"warp": true, "warp_port": 40002` or select an existing gateway interactively. Supply the actual port of a separately provisioned, trusted loopback SOCKS5 gateway routing both TCP and UDP over WARP. This option leaves the vendor daemon untouched. Use an isolated gateway with its own tunnel and fail-closed routing. Do not switch the whole VPS to full tunnel as that can change SSH and direct egress.
- Setup and timed checks require a WARP HTTPS trace and, for an external gateway, an IPv4 UDP ASSOCIATE and DNS reply from 1.1.1.1. The DNS round trip verifies UDP forwarding only. It cannot prove the UDP exit address. Verify that independently with a controlled external endpoint. The script does not provision an isolated WARP tunnel or continuously enforce gateway behavior.

## Day two

Run `sudo outpost` to see user IDs and the interactive menu. Changes restart Xray and interrupt active connections. QR codes and URIs are bearer credentials. Avoid shared terminals, session recording and screenshots. Use clients supporting XHTTP and Shadowsocks 2022 multi-user keys.

Run only the actions you intend. Removing the last protocol or the whole proxy deletes all managed proxy credentials, generated configuration, unit and binary. Removing WARP profiles with `remove warp` also disconnects the managed client but leaves an external gateway alone. Removing the whole proxy leaves vendor clients alone. `remove tailscale` disables managed SSH and peer relay settings while retaining tailnet membership. Avoid running this from a Tailscale SSH session. Package repositories, shared packages, sudo users, hardening and firewall defaults remain. The script reconciles its tagged UFW rules. Review `ufw status verbose` afterward. It never purges the host or resets the firewall. Preserve a snapshot if full rollback is needed.

State and TLS copies live in the root-only directory `/etc/outpost`. Protect backups. A fresh setup with no active swap adds a 512 MiB swap file and fstab entry. This needs a compatible filesystem, 1.5 GiB free and kernel permission. If swap cannot be created, as in many container-based VPSes, setup prints a warning and continues. Set `"swap": false` to skip it. Only use `remove swap` with enough available RAM to page everything back in.

## Configuration and fleet operation

Copy `example.json` to a private file, edit it, then run

```sh
sudo install -m 600 example.json /root/vps.json
sudoedit /root/vps.json
sudo outpost --config /root/vps.json
```

The example upgrades packages, enables UFW and installs the timer. It omits account creation and proxies. Optional JSON fields follow.

- SSH requires `"ssh": 2222`, `"admin": "ops"`, `"public_key": "ssh-ed25519 ..."` and `"password"` with a unique secret. Remove the plaintext password file after use. Reapplying the same admin and port needs no password and leaves the existing password and key unchanged. Finalization is always separate.
- Set `"tailscale": true` and supply `"tailscale_key_file"` with an absolute path to a mode 600 file containing a short-lived auth key for unattended enrollment. Otherwise follow the sign-in URL. Configure [peer relay grants](https://tailscale.com/docs/features/peer-relay) and Tailscale SSH policy separately. Permit UDP 40000 for peer relay and UDP 41641 for direct connectivity. Verify with `tailscale netcheck` and `tailscale ping` from a peer. Direct connectivity generally performs best. This does not advertise an exit node or subnet routes.
- Supply `"protocols": ["vision", "hy2"]` or a list of IDs from the table, `"host"`, `"target"` for REALITY, PEM paths `"cert"` and `"key"` for TLS, initial `"count": 2` and optional `"warp": true`. Specifying protocols replaces the enabled list and defaults WARP to off. Omit protocols to leave them alone. Use add/revoke after initial creation.
- Boolean setup switches generally enable or skip steps. `swap` defaults to on and the others to off. Use explicit removal commands to uninstall. Package upgrades include new kernels, never remove packages and never reboot; setup tells you when a reboot is needed. Proxy destinations are not logged. Xray is pinned separately to 26.12.22 and verified by architecture-specific SHA-256. Review new release digests before changing pins. Vendor apt signing keys are also pinned.
- With `"monitor": true`, a systemd timer checks services and listeners at minutes 00, 20 and 40. It also checks tailnet state and WARP when managed. Set `"heartbeat"` to an external HTTPS success URL for missed-ping alerts. Configure the receiver for 20 minutes plus grace. Without it, only the local journal records the result. Inspect with `journalctl -u vps-health`. Reapplying monitor setup keeps the saved heartbeat URL unless you supply a new one. An empty string clears it.

### Deployment choice

Native systemd keeps the host free of a container engine and a public management API. Docker offers reproducible images, version rollback and convenient removal for application stacks, but host SSH, firewall, swap and Tailscale still require host changes. Published ports can also complicate firewall policy. Keep Docker for tests and possibly the central controller.

At 128 MiB, start with SSH, swap and monitoring, then trial one service at a time. At 256 MiB, measure memory pressure under load before enabling WARP. Start full-stack evaluation at 512 MiB or higher. These are rollout recommendations, not measured minimums. Check `free -m`, `vmstat 1` and kernel OOM logs. Swap cannot guarantee service availability.

For multiple servers, run the [separate fleet console](dashboard/README.md) on a trusted Tailscale controller. Start a local demo with `python3 dashboard/server.py --demo` and visit http://127.0.0.1:8765. Only demo mode uses simulated data. The live single-operator UI collects current stats and can add or revoke credentials and reload proxy configuration via restricted SSH. A server can also [manage itself](dashboard/README.md#include-the-controller-itself).

## Tests

| Command | Needs | Covers |
|---|---|---|
| `python3 tests/network.py` | Python | NAT port planning, migration, rejected configs |
| `python3 tests/dashboard.py` | Python | Dashboard login, allowed commands, hostile or slow servers |
| `tests/run.sh` | Docker | All twelve direct and WARP profiles with real Xray clients at 128, 256 and 512 MiB. WARP is simulated |
| `tests/vm.sh ubuntu-22.04` | [Lima](https://lima-vm.io) | A booted 512 MiB VM: real systemd, UFW, swap, SSH staging and finalizing, HTTPS through every protocol, revocation, reboot and removal |

Choose another container image with `BASE=debian:trixie-slim`, `BASE=ubuntu:22.04` or `BASE=ubuntu:24.04`. `tests/vm.sh` also accepts `ubuntu-24.04` and `debian-12`, and deletes its VM when it finishes.

**Not covered by any test:** real Tailscale and WARP enrollment, a provider's actual port forwarding, a publicly trusted certificate, scanning QR codes with phone apps, amd64 hosts, and whether any profile is reachable from China. Try those on one disposable server before rolling out to a fleet.
