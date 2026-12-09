"""kura #26 (the lead 12-06): the edge guard (root's systemd unit and nft table, 8443/8446 only from tailscale0 and lo)
lives in Git under ops/install/edge-guard; on the node that has it installed, the installed copies equal these files —
a difference is red (someone changed /etc by hand, or the repository without installing)."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "ops" / "install" / "edge-guard"
PAIRS = [(HERE / "kura-edge-guard.nft", Path("/etc/kura-edge-guard.nft")),
         (HERE / "kura-edge-guard.service", Path("/etc/systemd/system/kura-edge-guard.service"))]


@pytest.mark.parametrize("repo,live", PAIRS, ids=lambda p: p.name if isinstance(p, Path) else str(p))
def test_the_installed_guard_is_the_repositorys(repo, live):
    if not live.exists():
        pytest.skip(f"{live} is not installed on this host")
    assert live.read_bytes() == repo.read_bytes(), (
        f"{live} differs from {repo.relative_to(ROOT)} — change the repository, then the owner runs "
        "bash ~/kura/ops/install/edge-guard/install.sh")


def test_the_guard_keeps_its_boundary():
    nft = (HERE / "kura-edge-guard.nft").read_text()
    assert 'iifname { "lo", "tailscale0" } accept' in nft
    assert "tcp dport { 8443, 8446 } drop" in nft and "udp dport { 8443, 8446 } drop" in nft
    unit = (HERE / "kura-edge-guard.service").read_text()
    assert "ExecStart=/usr/sbin/nft -f /etc/kura-edge-guard.nft" in unit
