#!/bin/sh
# Sign only committed bytes. No private key is needed to verify the tag or installer.
set -eu
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git show HEAD:setup.py > "$tmp/setup.py"
version=$(sed -n 's/^RELEASE = \([1-9][0-9]*\)$/\1/p' "$tmp/setup.py")
test -n "$version"
tag="v$version"
sed -n 's/^RELEASE_KEY = "\(ssh-ed25519 [^"]*\)"$/outpost \1/p' "$tmp/setup.py" > "$tmp/signers"
verify_installer() {
    ssh-keygen -Y verify -f "$tmp/signers" -I outpost -n outpost-release \
        -s "$tmp/setup.py.sig" < "$tmp/setup.py"
}
case "${1:-}" in
    sign)
        test -z "$(git status --porcelain)" || { echo "Commit changes before signing." >&2; exit 1; }
        key="$HOME/.config/outpost/release"
        ssh-keygen -Y sign -f "$key" -n outpost-release "$tmp/setup.py"
        verify_installer
        signature=$(base64 < "$tmp/setup.py.sig" | tr -d '\n')
        git -c gpg.format=ssh -c user.signingkey="$key" tag -s "$tag" \
            -m "Outpost $tag" -m "Installer-Signature: $signature"
        echo "Signed $tag. Publish with git push --atomic origin HEAD:main refs/tags/$tag"
        ;;
    verify)
        test "$2" = "$tag"
        test "$(git rev-parse "refs/tags/$tag^{commit}")" = "$(git rev-parse HEAD)"
        git -c gpg.ssh.allowedSignersFile="$tmp/signers" verify-tag "$tag"
        git cat-file tag "$tag" | sed -n 's/^Installer-Signature: //p' | base64 -d > "$tmp/setup.py.sig"
        verify_installer
        mkdir -p "$3"
        cp "$tmp/setup.py" "$tmp/setup.py.sig" "$3/"
        ;;
    *) echo "Usage: sh release.sh sign | verify TAG OUTPUT_DIRECTORY" >&2; exit 2 ;;
esac
