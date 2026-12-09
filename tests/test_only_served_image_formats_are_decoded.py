"""PSIRT #82 (CVE-2026-124851): uploaded or stored bytes are decoded only as JPEG/PNG/WEBP/GIF. A TIFF (which may
carry ZSTD compression and reach the bundled libzstd) is refused before any decoder runs."""
import io
import re
from pathlib import Path

import pytest
from PIL import Image, UnidentifiedImageError

from api.services.image_formats import ALLOWED_FORMATS, open_image


def _bytes(fmt):
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 10, 10)).save(buf, fmt)
    return buf.getvalue()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF"])
def test_served_formats_open(fmt):
    with open_image(io.BytesIO(_bytes(fmt))) as im:
        assert im.format == fmt


def test_a_tiff_is_refused():
    with pytest.raises(UnidentifiedImageError):
        open_image(io.BytesIO(_bytes("TIFF")))


def test_no_unrestricted_image_open_in_the_api():
    import subprocess
    repo = Path(__file__).resolve().parent.parent
    # tracked core files only: composed extension files are checked in their own repositories
    tracked = subprocess.run(["git", "-C", str(repo), "ls-files", "api/*.py", "api/**/*.py"],
                             capture_output=True, text=True, check=True).stdout.split()
    root = repo / "api"
    offenders = [f"{p.relative_to(root)}:{n}" for p in (repo / t for t in tracked) if p.name != "image_formats.py"
                 for n, line in enumerate(p.read_text().splitlines(), 1)
                 if re.search(r"\bImage\.open\(", line) and not line.lstrip().startswith("#")]
    assert not offenders, offenders
    assert ALLOWED_FORMATS == ("JPEG", "PNG", "WEBP", "GIF")
