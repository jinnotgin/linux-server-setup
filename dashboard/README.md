# Fleet console

A lightweight, loopback-only web dashboard for monitoring and managing your Outpost servers over Tailscale.

- **What it can do:** View server health, memory, disk, port mappings, and conflicts; add or revoke proxy users; reload Xray.
- **What it cannot do:** Read proxy credentials, run arbitrary commands, or change SSH/firewall/system configuration.
- **Requirements:** A trusted controller machine on your tailnet with Python 3.10+ and OpenSSH. Never expose the dashboard publicly.

### Try demo mode

Preview the interface with sample data (no servers or credentials needed):

```sh
python3 dashboard/server.py --demo
```

Then open `http://127.0.0.1:8765`.

---

## Setup

### 1. Prepare the controller

Create a dedicated unprivileged account on the controller (for example, `controller`). In a private working directory, generate an SSH key pair and a random dashboard password (at least 20 characters; both files must be mode `600`):

```sh
umask 077
ssh-keygen -t ed25519 -f fleet-key -N ''
openssl rand -hex 24 > dashboard.pass
cat fleet-key.pub
```

Create `fleet.json` in the same directory with each server's Tailscale IPv4 address (`100.64.0.0/10`) and **internal** SSH port:

```json
{
  "sg-edge-01": {"region": "Singapore", "ip": "100.90.10.11", "port": 2222}
}
```

> **Note:** Disable Tailscale SSH on managed servers whose OpenSSH listens on port `22`, otherwise Tailscale SSH intercepts the fleet SSH key.

#### Optional: include the controller itself

If the controller machine is also managed by Outpost, add it with `"local": true` (omit `ip` and `port`). The dashboard runs `outpost fleet` locally via `sudo` instead of SSH:

```json
{
  "this-server": {"region": "Home", "local": true},
  "sg-edge-01": {"region": "Singapore", "ip": "100.90.10.11", "port": 2222}
}
```

As root on the controller, permit only that exact command for the dashboard account (`controller`):

```sh
printf '%s\n' 'controller ALL=(root) NOPASSWD: /usr/local/sbin/outpost fleet' > /etc/sudoers.d/outpost-dashboard
chmod 440 /etc/sudoers.d/outpost-dashboard
visudo -cf /etc/sudoers.d/outpost-dashboard
```

### 2. Authorize the controller on each VPS

Run the following as root on each managed server (with Outpost already installed). Replace `100.90.10.10` with your **controller's** Tailscale IPv4 address and paste `fleet-key.pub` when prompted:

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

**Security notes:**

- Keep `/home/fleet/.ssh` and `authorized_keys` owned by `root` so the `fleet` account cannot alter its own restrictions.
- Anyone holding `fleet-key` can add or revoke proxy users across all registered servers, but cannot read proxy credentials.
- To revoke controller access on a VPS, delete the `fleet` user and `/etc/sudoers.d/vps-fleet`.

### 3. Verify SSH host keys

The dashboard runs SSH with `StrictHostKeyChecking=yes`, so you must verify and record each server's host key **first**. From the controller account, test each server and compare its fingerprint against the `ssh-keygen -lf` output from step 2:

```sh
echo '{"action":"status"}' | ssh -F /dev/null -i fleet-key -p 2222 fleet@100.90.10.11
```

A working server returns a single line of JSON status.

### 4. Start the dashboard and connect

Start the server manually from the controller's working directory:

```sh
python3 /path/to/dashboard/server.py
```

Optional flags: `--port` (default `8765`), `--inventory` (`fleet.json`), `--key` (`fleet-key`), `--password` (`dashboard.pass`).

#### Keep it running with systemd

To run the dashboard in the background, create `/etc/systemd/system/outpost-dashboard.service` on the controller (adjust user and paths):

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

Enable and start it:

```sh
sudo systemctl enable --now outpost-dashboard
```

#### Access from your workstation

Forward the port over SSH through Tailscale. **Use the same local and remote port number** so the browser's `Host` and `Origin` checks pass:

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 controller@controller-tailnet-name
```

Open `http://127.0.0.1:8765` and sign in with username `admin` and the password from `dashboard.pass`.

---

## Reading the status

| Status | Meaning |
|---|---|
| **Healthy** | Server responded, all managed services are up, Tailscale is running (if managed), and no public port conflicts were found |
| **Degraded** | A managed service is down, Tailscale is not connected, or two servers claim the same public IP and port |
| **Checking** | Status check is still in progress (slow servers do not block faster ones) |
| **Offline** | SSH failed or the reply was invalid; check `fleet-key`, `known_hosts`, Tailscale connectivity, and that Outpost is up to date |

**Good to know:**

- WARP status and port mappings show what is **configured**, not whether live traffic succeeds.
- If an action (add, revoke, or refresh) times out, refresh and check the server before retrying.
