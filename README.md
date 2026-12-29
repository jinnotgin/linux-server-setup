# VPS Kit

One Python 3 script for a fresh systemd VPS. Target systems are Debian 12/13 and Ubuntu 22.04/24.04 on amd64 or arm64. All four releases passed container tests on arm64. Use a disposable VM with provider console access before rolling this out. The script changes the host and cannot roll back an entire provisioning run.

## First deployment

1. Take a snapshot. Keep your original SSH session open. Allow TCP 22 and your new port (default 2222) in the provider firewall. Start with a standard OpenSSH installation listening on 22. Check for existing UFW rules, SSH overrides and services using the ports below. UFW switches to default deny incoming. Pre-existing allow rules remain.
2. Copy `setup.py` to the host. Install Python 3 if absent. From the directory containing the file, run

   ```sh
   sudo install -m 755 setup.py /usr/local/sbin/vps-kit
   sudo vps-kit
   ```

3. Choose a **new** sudo username, paste your public key and set a unique sudo password. While staging, the old SSH authentication policy still applies, including to the new account. Complete the next step promptly. If other components fail after staging, finish SSH separately.
4. From another terminal, sign in with the key and confirm sudo works. Replace the account, port and address as needed.

   ```sh
   ssh -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -p 2222 ops@your-server
   sudo -v
   sudo --preserve-env=SSH_CONNECTION vps-kit finalize-ssh
   ```

5. Test another fresh login before ending your recovery session. Verify TCP 22 is closed publicly and remove it from the provider firewall. The script checks sshd configuration and listeners and attempts to restore its previous drop-in on failure. The environment check is a safeguard against mistakes, not proof of key authentication. Custom Match blocks and provider firewalls need independent review. For console recovery, move the VPS Kit SSH drop-in out of the sshd include directory, allow your recovery port in both firewalls, validate with `sshd -t`, reload systemd and restart the applicable SSH socket/service.

## Profiles and ports

Choose proxy setup explicitly. Supply a public DNS name pointing directly at the VPS. VLESS and Trojan require an existing trusted full-chain PEM and matching unencrypted key, both referenced by absolute paths. Run `sudo vps-kit refresh` after certificate renewal, ideally from the ACME deploy hook. Xray terminates TLS directly. No Nginx, certificate issuer or cover website is installed.

| Service | Direct | Via WARP |
|---|---|---|
| VLESS XHTTP TLS | 443 TCP | 444 TCP |
| Trojan TLS | 8443 TCP | 8444 TCP |
| Shadowsocks 2022 AES-128-GCM | 8388 TCP/UDP | 8389 TCP/UDP |

Open only selected ports at the provider. Each credential gets both paths when WARP is enabled. Direct supports forwarding UDP with compatible clients. Trojan carries datagrams inside its TLS connection. **WARP profiles only forward TCP.** The server rejects UDP on these profiles, including Shadowsocks datagrams. Xray sends WARP traffic to SOCKS5 on loopback port 40001 without a direct fallback. Use a dedicated Cloudflare client installation. Enabling this option accepts Cloudflare's terms, registers if needed and changes the client's mode. The installer checks Cloudflare's trace response. Check both exit addresses using your actual client before relying on them. A failed setup can leave the vendor daemon installed.

The default recommendation is VLESS over XHTTP. [Xray's WebSocket guide](https://xtls.github.io/en/config/transports/websocket.html) recommends XHTTP because of identifiable HTTP/1.1 characteristics. The pinned build warns about deprecation of Trojan and Shadowsocks and the blackhole outbound. These compatibility options need retesting on upgrades. [GFW Report measurements](https://gfw.report/publications/usenixsecurity23/en/) document passive detection of encrypted streams. No protocol guarantees reachability. Test from the intended networks. A shared IP means blocking one service may affect all the others. See also [Xray's Shadowsocks configuration](https://xtls.github.io/en/config/inbounds/shadowsocks.html) and [Cloudflare proxy modes](https://developers.cloudflare.com/warp-client/warp-modes/).

## Day two

Run `sudo vps-kit` to see user IDs and the interactive menu. Changes restart Xray and interrupt active connections. QR codes and URIs are bearer credentials. Avoid shared terminals, session recording and screenshots. Use clients supporting XHTTP and Shadowsocks 2022 multi-user keys.

```sh
sudo vps-kit add 2
sudo vps-kit qr user1
sudo vps-kit revoke user2
sudo vps-kit check
sudo vps-kit remove trojan
sudo vps-kit remove warp
sudo vps-kit remove proxy
sudo vps-kit remove monitor
```

Run only the actions you intend. Removing the last protocol or the whole proxy deletes all managed proxy credentials, generated configuration, unit and binary. Removing WARP profiles with `remove warp` also disconnects the client. Removing the whole proxy leaves vendor clients alone. `remove tailscale` disables managed SSH and peer relay settings while retaining tailnet membership. Avoid running this from a Tailscale SSH session. Package repositories, shared packages, sudo users, hardening and firewall defaults remain. The script reconciles its tagged UFW rules. Review `ufw status verbose` afterward. It never purges the host or resets the firewall. Preserve a snapshot if full rollback is needed.

State and TLS copies live in the root-only directory `/etc/vps-kit`. Protect backups. A fresh setup with no active swap adds a 512 MiB swap file and fstab entry. This needs a compatible filesystem, 1.5 GiB free and kernel permission. Restricted containers and some copy-on-write filesystems may reject it. Only use `remove swap` with enough available RAM to page everything back in.

## Configuration and fleet operation

Copy `example.json` to a private file, edit it, then run

```sh
sudo install -m 600 example.json /root/vps.json
sudoedit /root/vps.json
sudo vps-kit --config /root/vps.json
```

The example upgrades packages, enables UFW and installs the timer. It omits account creation and proxies. Optional JSON fields follow.

- SSH requires `"ssh": 2222`, `"admin": "ops"`, `"public_key": "ssh-ed25519 ..."` and `"password"` with a unique secret. Remove the plaintext password file after use. Reapplying the same admin and port leaves the existing password and key unchanged. Finalization is always separate.
- Set `"tailscale": true` and supply `"tailscale_key_file"` with an absolute path to a mode 600 file containing a short-lived auth key for unattended enrollment. Otherwise follow the sign-in URL. Configure [peer relay grants](https://tailscale.com/docs/features/peer-relay) and Tailscale SSH policy separately. Permit UDP 40000 for peer relay and UDP 41641 for direct connectivity. Verify with `tailscale netcheck` and `tailscale ping` from a peer. Direct connectivity generally performs best. This does not advertise an exit node or subnet routes.
- Supply `"protocols": ["vless", "trojan", "ss"]` or a subset, `"host"`, PEM paths `"cert"` and `"key"` for TLS, initial `"count": 2` and optional `"warp": true`. Specifying protocols replaces the enabled list and defaults WARP to off. Omit protocols to leave them alone. Use add/revoke after initial creation.
- Boolean setup switches generally enable or skip steps. Use explicit removal commands to uninstall. Package upgrades use apt without removals. Xray is pinned separately to 26.12.22 and verified by architecture-specific SHA-256. Review new release digests before changing pins. Vendor apt signing keys are also pinned.
- With `"monitor": true`, a systemd timer checks services and listeners at minutes 00, 20 and 40. It also checks tailnet state and WARP when managed. Set `"heartbeat"` to an external HTTPS success URL for missed-ping alerts. Configure the receiver for 20 minutes plus grace. Without it, only the local journal records the result. Inspect with `journalctl -u vps-health`. Reapply monitor setup after updating the script to refresh its private copy.

### Deployment choice

Native systemd keeps the host free of a container engine and a public management API. Docker offers reproducible images, version rollback and convenient removal for application stacks, but host SSH, firewall, swap and Tailscale still require host changes. Published ports can also complicate firewall policy. Keep Docker for tests and possibly the central controller.

At 128 MiB, start with SSH, swap and monitoring, then trial one service at a time. At 256 MiB, measure memory pressure under load before enabling WARP. Start full-stack evaluation at 512 MiB or higher. These are rollout recommendations, not measured minimums. Check `free -m`, `vmstat 1` and kernel OOM logs. Swap cannot guarantee service availability.

For multiple servers, run one separate dashboard on a larger tailnet node. Start with a heartbeat receiver and inventory keyed by tailnet name. Collect uptime, RAM, disk and service health via restricted SSH. Keep privileged changes separate from read-only metrics, with per-host access controls and an audit log. Roll out to a canary before batches. Do not collect private keys or proxy URIs in the dashboard. A web UI is outside this installer.

## Reproduce the mock VPS tests

Run `tests/run.sh` (default Debian 12) or prefix it with `BASE=debian:trixie-slim`, `BASE=ubuntu:22.04` or `BASE=ubuntu:24.04`. Run with Docker, Python 3, curl, shasum and unzip. It downloads the pinned core and runs unprivileged Docker test environments (root inside the container, no host networking or privileged mode). Real Xray clients send HTTP requests over all six profiles to distinguish direct and simulated WARP paths. Only the test config allows the loopback HTTP target. Tests also generate QR codes, create a sudo user, check sshd settings, sign in with a key and simulate UFW inventory, swap setup, timer installation and removal.

These tests exclude live systemd, host firewall enforcement, swap activation, Cloudflare and Tailscale enrollment, certificate renewal, UDP traffic, real client QR import and connectivity from China. Before fleet deployment, test those on a disposable VM, reboot, verify both SSH paths and timer persistence, revoke a credential and confirm that only the intended profiles stop working.
