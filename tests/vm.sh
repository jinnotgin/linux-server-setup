#!/bin/sh
# Run the installer on a real booted VM (needs Lima). The VM is always deleted.
# Usage: tests/vm.sh [ubuntu-22.04|ubuntu-24.04|debian-12|TEMPLATE] [MEMORY_GIB]
set -eu
cd "$(dirname "$0")/.."
template=${1:-debian-12}
vm=outpost-test-$$
trap 'limactl delete --force "$vm" >/dev/null 2>&1' EXIT
trap 'exit 1' INT TERM HUP
limactl start --tty=false --name "$vm" --plain --containerd none --cpus 1 --memory "${2:-0.5}" --disk 6 "template://$template"
inside() { limactl shell --workdir / "$vm" sudo "$@"; }
for f in setup.py tests/live.py; do limactl copy "$f" "$vm:/tmp/$(basename "$f")"; done
inside install -d -m 700 /root/outpost-test
inside install -m 755 /tmp/setup.py /usr/local/sbin/outpost
inside install -m 755 /tmp/setup.py /root/outpost-test/setup.py
inside install -m 755 /tmp/live.py /root/outpost-test/live.py
inside python3 -B /root/outpost-test/live.py install
limactl stop "$vm"
limactl start --tty=false "$vm"
inside python3 -B /root/outpost-test/live.py after-reboot
