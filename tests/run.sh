#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
image=$(docker build -q --build-arg BASE="${BASE:-debian:bookworm-slim}" -f tests/Dockerfile .)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"; docker image rm "$image" >/dev/null 2>&1 || true' EXIT
arch=$(docker run --rm "$image" dpkg --print-architecture)
read_build() {
  python3 -B -c "import setup; print(setup.BUILDS['$arch'][$1])"
}
version=$(python3 -B -c 'import setup; print(setup.VERSION)')
curl -fsSL "https://github.com/XTLS/Xray-core/releases/download/v$version/Xray-linux-$(read_build 0).zip" -o "$tmp/x.zip"
echo "$(read_build 1)  $tmp/x.zip" | shasum -a256 -c -
unzip -p "$tmp/x.zip" xray > "$tmp/x"
cp setup.py tests/mock.py tests/traffic.py "$tmp/"
tar -cf "$tmp/test.tar" -C "$tmp" x setup.py mock.py traffic.py
for mb in 128 256 512; do
  echo "Testing ${mb} MiB"
  docker run --rm -i --memory="${mb}m" --memory-swap="${mb}m" --sysctl net.ipv4.ip_local_reserved_ports=35022-35027 -e GOMEMLIMIT=32MiB "$image" sh -ec 'tar -xf -; chmod +x /x; python3 -B /mock.py' < "$tmp/test.tar"
done
