#!/usr/bin/env bash
# kura-edge guard (owner's, root): 8443/8446 answer only from tailscale0 and lo. The nginx edge cannot bind to
# tailscale0 the way Tailscale Serve did; this nft table restores that boundary. Installed by the owner on 2026-10-31
# with the nginx edge (29c39524); in Git since 2026-12-06 (kura #26). tests/test_edge_guard_in_repo.py keeps the
# canonical node's /etc copies equal to these files.
#
# The owner runs:   bash ~/kura/ops/install/edge-guard/install.sh
# It asks for sudo itself, writes only what differs, and loads the table again (no other rule is touched).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
changed=0
place() {   # place SRC DST: only when it differs
    if ! cmp -s "$1" "$2"; then
        sudo install -o root -g root -m 0644 "$1" "$2"
        echo "placed $2"
        changed=1
    fi
}
place "$here/kura-edge-guard.nft" /etc/kura-edge-guard.nft
place "$here/kura-edge-guard.service" /etc/systemd/system/kura-edge-guard.service
if [[ $changed -eq 1 ]]; then
    sudo systemctl daemon-reload
    sudo systemctl restart kura-edge-guard.service
fi
sudo systemctl enable kura-edge-guard.service >/dev/null
systemctl is-active kura-edge-guard.service
echo "same as the repository: $(cmp -s "$here/kura-edge-guard.nft" /etc/kura-edge-guard.nft && cmp -s "$here/kura-edge-guard.service" /etc/systemd/system/kura-edge-guard.service && echo yes || echo NO)"
