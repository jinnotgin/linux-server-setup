# Review, December 2026

Two code reviews (line-level, and security/dashboard/docs) and two manual test sessions on booted VMs covered the rename to Outpost. All confirmed defects below were fixed.

## Installer

- The proxy could not start on Ubuntu 22.04: its unit used `%d`, which systemd 249 does not support. Container tests never load the unit, so `tests/vm.sh` now boots real VMs.
- A certificate that did not match its key was accepted, breaking three protocols while the health check passed. Setup now rejects it.
- Upgrading OpenSSH while `sshd_config` contained an error took SSH down. Setup validates the existing config first and restarts sshd only when needed.
- Invalid admin details were rejected after swap and packages had changed. They are now checked first, and a run that fails after creating the account can be resumed.
- An open menu or idle dashboard connection blocked health checks and caused false alerts. Reads no longer lock, and prompts are answered before locking.
- A failed firewall or swap step could block later runs. An owner's `ufw limit` rule was replaced with a plain `allow`.
- After a reboot, Ubuntu 24.04 was reported unhealthy until the first SSH login.
- An interrupted revoke could later restore the credential.
- On a stock Ubuntu 24.04 image the first run failed while staging SSH, because upgrading OpenSSH removed `/run/sshd`.
- Package updates skipped new kernels. Setup now installs them and says when a reboot is needed.
- Xray recorded every user's destinations in the journal. Access logging is now off.
- Setup now waits for first-boot package updates and keeps local config files.

## Dashboard

- One malformed reply could blank the page or inject markup. Replies are now size-limited and validated.
- One slow server delayed all others. Slow servers now show as Checking.
- Labels, focus and contrast were improved for keyboard and screen reader use.

See the Tests section of the README for coverage and what remains untested.
