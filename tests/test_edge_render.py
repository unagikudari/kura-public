"""scripts/edge_render.py (#223): the ingress's host and port come from the canonical origin, the address from the
tailnet, and the rendered config is exactly the running one but for the certificate names and the header comment."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_s = importlib.util.spec_from_file_location("edge_render", ROOT / "scripts/edge_render.py")
E = importlib.util.module_from_spec(_s); _s.loader.exec_module(E)

DECL = {"canonical": {"host": "n1", "origin": "https://n1.example.ts.net:8443"}, "nodes": {"n1": {"edge": {}}, "n2": {}}}


def test_values_come_from_the_canonical_origin():
    assert E.edge_values(DECL, "n1", "100.1.2.3") == {"HOST": "n1.example.ts.net", "PORT": "8443", "ADDR4": "100.1.2.3"}
    with pytest.raises(SystemExit):
        E.edge_values(DECL, "n2", "100.1.2.3")                       # n2 holds no ingress


def test_rendered_config_has_no_placeholder_left_and_pins_the_host():
    conf = E.render(E.TEMPLATE.read_text(), {"HOST": "n1.example.ts.net", "PORT": "8443", "ADDR4": "100.1.2.3"})
    assert "listen 100.1.2.3:8443 ssl;" in conf and "listen 100.1.2.3:8443 quic reuseport;" in conf
    assert "proxy_set_header Host n1.example.ts.net:8443;" in conf and "server_name n1.example.ts.net;" in conf
    assert "h3=\":$server_port\"" in conf and "certs/host.crt" in conf
    for word in ("ADDR4", "HOST", "PORT"):
        assert word not in conf.replace("HTTP", "")


def test_units_name_no_node():
    for unit in ("kura-edge.service", "kura-edge-cert.service", "kura-edge-cert.timer"):
        text = (ROOT / "systemd/user" / unit).read_text()
        assert ".ts.net" not in text and "certs/primary" not in text
    assert "${KURA_EDGE_HOST}" in (ROOT / "systemd/user/kura-edge-cert.service").read_text()
