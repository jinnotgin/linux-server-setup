# NAT and fleet review

Two local code reviews covered connectivity and host safety, and the management UI and its SSH integration. The changes are based on commit 13e5fdd.

## Findings addressed

- A listening TCP port alone could be mistaken for SSH. NAT setup now checks the effective sshd configuration and listener owner before enabling UFW, retains the internal port during hardening and displays the external login port.
- Tailscale SSH can take over the dashboard's forced-key OpenSSH connection on tailnet port 22. Fresh NAT enrollment on that internal port defaults to Tailscale SSH off. Keep tailscaled active and use the host's internal SSH port in the inventory.
- Adding Shadowsocks could unnecessarily move assigned TCP/UDP pairs. The allocator now prefers unused pairs and excludes reserved listeners from the free lists. Health checks distinguish TCP from UDP. Existing monitoring code is refreshed during setup.
- Invalid mapping metadata from one server could break the fleet view. The controller isolates missing or malformed mapping data. Managed tailnet states other than Running and duplicate public transport/port claims now mark a host degraded.
- Legacy WARP credentials shared direct identities. Explicit migration rotates the credentials to prevent an old WARP profile from silently becoming direct. Ordinary refresh retains the old layout.

## Evidence and limits

- Debian 12/13 and Ubuntu 22.04/24.04 on arm64 passed at 128, 256 and 512 MiB in Docker. Each run made twelve TCP requests through local port translators to real Xray inbounds, including Hysteria 2 over UDP. Each also passed a UDP DNS probe through Hysteria 2 and a simulated WARP gateway, and key-based SSH login through forwarded 35022 to 22 and dedicated 2222. The SSH test waits for the socket to listen after an initial startup race.
- Run `python3 tests/network.py` for mocked provisioning, repeated setup, migration and failure cases. Run `python3 tests/dashboard.py` for authentication, allowed operations and conflict detection. Run `tests/run.sh` per base image as described in the README.
- Chrome demo checks covered shared-address search, port details, filtering, add/revoke, reload and dialog width at 390 pixels.
- Tests do not establish provider reachability, actual WARP exits, live Tailscale enrollment, systemd socket activation, UFW enforcement or swap behavior on a booted host. Validate with a console-backed canary, including an independent external SSH login, UDP probe, reboot and separate direct/WARP exit checks. The dashboard reports configured claims, not the provider's forwarding table.
