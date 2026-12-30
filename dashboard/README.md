# Fleet console

Shows every server in one place. Run it on a trusted machine in your tailnet with Python 3.10+ and OpenSSH, and never expose it publicly. To try it with sample data, run `python3 dashboard/server.py --demo` and open http://127.0.0.1:8765.

## Controller setup

Use a dedicated unprivileged account. In its private working directory run

```sh
umask 077
ssh-keygen -t ed25519 -f fleet-key -N ''
openssl rand -hex 24 > dashboard.pass
cat fleet-key.pub
```

Create `fleet.json` in that directory with each server's Tailscale IPv4 address and **internal** SSH port. Tailscale SSH must be off on servers that use port 22, or it intercepts the key.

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

As root, with Outpost already installed, replace the example address with the controller's Tailscale IPv4 address and paste its public key at the prompt.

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

Keep these files owned by root. Anyone holding the controller key can add or revoke proxy users on every server, but cannot read credentials. To remove access, delete the `fleet` account and its sudoers file.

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

Open http://127.0.0.1:8765 and sign in as `admin` with the password from `dashboard.pass`.

## Reading the status

- **Degraded:** a managed service is down, Tailscale isn't connected, or two servers claim the same public port.
- **Offline:** SSH failed or the reply was invalid. Check the key, the host key and that Outpost is up to date.
- WARP and port mappings show what is configured, not whether traffic gets through.
- If a change times out, check the server before repeating it.
