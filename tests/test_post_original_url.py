"""#309 (B), the lead 12-06: contentUrl is the viewing copy for every type and originalUrl the retained original —
the PDF card's Open, downloads and datasets use originalUrl, so a document's first-page view never stands in for it."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_post_detail_tag_origin import _post  # noqa: E402

from api.routers import posts as P  # noqa: E402


def test_the_post_names_both_the_viewing_copy_and_the_original(monkeypatch):
    monkeypatch.setattr(P, "_security_hash", lambda pid: "0123456789abcdef")
    doc = _post()
    doc.type, doc.mime_type, doc.post_id = "document", "application/pdf", 7
    out = P._serialize_post(doc, None, {}, None, {})
    assert out.contentUrl == "/api/post/7/content?v=1"
    assert out.originalUrl == f"{P.DATA_URL.rstrip('/')}/posts/7_{P._security_hash(7)}.pdf"


def test_the_pdf_card_opens_the_original():
    page = (Path(__file__).resolve().parents[1] / "web/src/routes/post/[id]/+page.svelte").read_text()
    assert 'class="pdf-open" href={mediaUrl(p.originalUrl || p.contentUrl)}' in page


def test_a_node_without_the_filename_salt_still_serialises(monkeypatch):
    def no_salt(_):
        raise RuntimeError("KURA_FS_NAME_SALT is not set")
    monkeypatch.setattr(P, "_security_hash", no_salt)
    assert P._serialize_post(_post(), None, {}, None, {}).originalUrl == ""


def test_the_extension_is_the_originals_not_the_viewing_mime(monkeypatch, tmp_path):
    """A worker 12-06: post 1219044 says image/webp (its viewing copy) but its original is the .png on disk."""
    monkeypatch.setattr(P, "_security_hash", lambda pid: "0123456789abcdef")
    monkeypatch.setattr(P, "DATA_DIR", tmp_path)
    (tmp_path / "posts").mkdir()
    (tmp_path / "posts" / "8_0123456789abcdef.png").symlink_to(tmp_path / "elsewhere.png")   # an archived link
    post = _post()
    post.post_id, post.mime_type = 8, "image/webp"
    assert P._serialize_post(post, None, {}, None, {}).originalUrl.endswith("/posts/8_0123456789abcdef.png")


def test_the_pdf_card_names_a_locked_pdf():
    """#309: post 450882 is a password-protected PDF — the card says so instead of a bare 'PDF'."""
    page = (Path(__file__).resolve().parents[1] / "web/src/routes/post/[id]/+page.svelte").read_text()
    assert "{p.originalProblem === 'encrypted' ? pm.pdfLocked : 'PDF'}" in page
