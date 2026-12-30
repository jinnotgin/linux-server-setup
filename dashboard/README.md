# Fleet console

Run this on a trusted controller with Python 3.10+ and OpenSSH. Only the CLI runs on each VPS. Try sample data with `python3 dashboard/server.py --demo` at http://127.0.0.1:8765. Demo actions only change memory. Never expose this HTTP listener publicly.

## Controller setup

Use a dedicated unprivileged account. In its private working directory run

```sh
umask 077
ssh-keygen -t ed25519 -f fleet-key -N ''
openssl rand -hex 24 > dashboard.pass
cat fleet-key.pub
```

Create `fleet.json` in that directory. Use Tailscale IPv4 addresses, the **internal** OpenSSH port and unique names. For example, provider port 35022 forwarded to internal 22 means inventory port 22. Keep Tailscale connected and set `tailscale_ssh` false on these nodes. Tailscale SSH would otherwise intercept the forced OpenSSH key. If Tailscale SSH is enabled, choose a separate OpenSSH listener. Restrict tailnet access to the controller and trusted administrators.

```json
{
  "sg-edge-01": {"region":"Singapore", "ip":"100.90.10.11", "port":2222}
}
```

### Include the controller itself

If the dashboard runs on a server that Outpost also manages, add it with `local`. The dashboard then runs the command directly, without SSH or a key.

```json
{
  "this-server": {"region":"Home", "local":true},
  "sg-edge-01": {"region":"Singapore", "ip":"100.90.10.11", "port":2222}
}
```

Allow only that command for the account running the dashboard, here `controller`. As root:

```sh
printf '%s\n' 'controller ALL=(root) NOPASSWD: /usr/local/sbin/outpost fleet' > /etc/sudoers.d/outpost-dashboard
chmod 440 /etc/sudoers.d/outpost-dashboard
visudo -cf /etc/sudoers.d/outpost-dashboard
```

## Each VPS

Install the updated script as root at `/usr/local/sbin/outpost` with mode 755. Make sure sudo and OpenSSH are installed. On a fresh host, as root, replace the example source address with the controller's Tailscale IPv4 address. Paste only its single ed25519 public key at the prompt. Use a dedicated fleet account with no other keys or sudo rights.

```sh
useradd -m -s /bin/sh fleet
install -d -m 755 -o root -g root /home/fleet
install -d -m 700 -o root -g root /home/fleet/.ssh
read -r -p 'Controller public key: ' pub
printf 'restrict,from="100.90.10.10",command="sudo -n /usr/local/sbin/outpost fleet" %s\n' "$pub" > /home/fleet/.ssh/authorized_keys
chmod 755 /home/fleet/.ssh
chmod 644 /home/fleet/.ssh/authorized_keys
printf '%s\n' 'fleet ALL=(root) NOPASSWD: /usr/local/sbin/outpost fleet' > /etc/sudoers.d/vps-fleet.tmp
chmod 440 /etc/sudoers.d/vps-fleet.tmp
visudo -cf /etc/sudoers.d/vps-fleet.tmp && mv /etc/sudoers.d/vps-fleet.tmp /etc/sudoers.d/vps-fleet
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

Keep the SSH directory and key root-owned. The forced command reads a single JSON request. The account can read status, add a user, revoke a user except the last one, and restart the proxy with refreshed configuration. Anyone with the controller key can perform these actions on every enrolled host. No profile secrets are returned. To remove this access, delete the dedicated authorized key and sudoers entry.

## Connect and run

The console runs in the foreground. To keep it running after logout, create `/etc/systemd/system/outpost-dashboard.service` on the controller, adjusting the account and paths, then run `sudo systemctl enable --now outpost-dashboard`.

```ini
[Unit]
Description=Outpost dashboard
After=network-online.target tailscaled.service
[Service]
User=controller
WorkingDirectory=/home/controller/outpost
ExecStart=/usr/bin/python3 /home/controller/linux-server-setup/dashboard/server.py
Restart=on-failure
[Install]
WantedBy=multi-user.target
```

From the controller account, verify the host key fingerprint against the one printed at the VPS console before accepting it. Repeat for each host.

```sh
echo '{"action":"status"}' | ssh -F /dev/null -i fleet-key -p 2222 fleet@100.90.10.11
python3 /path/to/dashboard/server.py
```

From your workstation, use SSH forwarding over Tailscale. Keep the local and remote ports identical for the browser origin check.

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 controller@controller-tailnet-name
```

Open http://127.0.0.1:8765 and sign in as `admin` with the password from `dashboard.pass`. Use a private browser session and close it to clear cached Basic credentials. This is a single-operator console. Keep the password, inventory and key outside the repository. The controller logs change requests and completions to stderr. No database or metrics history is required.

Search by shared public IP or network mode. Open **Manage** to see public and local mappings, unallocated forwards, IPv6 address presence, configured UDP, and tailnet state. Conflicts compare public endpoint, transport and port among reporting nodes. TCP and UDP may reuse a number. A shared IP alone is not an error. Missing nodes, DNS aliases and actual provider forwarding are outside this check. Update older nodes for mapping data. Edit allocations locally through Outpost to keep SSH and firewall changes outside dashboard privileges.

The dashboard refreshes every minute while open. Refreshing pauses while a server's details are open. Checking means the server has not answered yet. Offline means SSH or the command failed, or the reply was not valid, which can also indicate a key mismatch, a timeout or an outdated script. Degraded means a managed systemd unit isn't active, Tailscale isn't connected, or two servers claim the same public port. The WARP field is configuration, not an egress test. Use the host's timed checks and an external receiver for unattended alerts. Proxy changes interrupt sessions. Confirm state after a timeout before repeating a change. Run `sudo outpost qr userN` on the corresponding VPS to obtain profiles.
