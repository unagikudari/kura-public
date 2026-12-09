"""Only the image formats Kura serves are ever decoded (PSIRT #82, CVE-2026-124851).

Pillow 13.0.0 bundles libzstd 1.5.7; an upload judged an image by its extension was opened with every Pillow
plugin, so a ZSTD-compressed TIFF reached the vulnerable decompressor. Every Image.open on stored or uploaded bytes
goes through open_image, which tries these formats only (the collector already limits uploads the same way).
"""
from PIL import Image

ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")


def open_image(fp, mode="r"):
    return Image.open(fp, mode, formats=ALLOWED_FORMATS)
