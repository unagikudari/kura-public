"""kuralead 2026-12-04: the content heads share one frozen backbone, so the full pipeline computes it once per image
and applies each head's linear layer — the same numbers as model(x), 11 backbone passes become one."""
import io

import pytest

torch = pytest.importorskip("torch")
from PIL import Image  # noqa: E402

from tagger import infer  # noqa: E402


class _Counting(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.lin = torch.nn.Linear(3 * 8 * 8, 4)
        self.calls = 0

    def forward(self, x):
        self.calls += 1
        return self.lin(x.flatten(1))


class _Head(torch.nn.Module):
    def __init__(self, backbone, seed):
        super().__init__()
        torch.manual_seed(seed)
        self.backbone, self.head = backbone, torch.nn.Linear(4, 1)

    def forward(self, x):
        return self.head(self.backbone(x)).squeeze(-1)


def _png(color):
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, "PNG")
    return out.getvalue()


def test_one_backbone_pass_per_image_and_the_same_numbers(monkeypatch):
    import tagger.content_preprocessing as cp
    to_tensor = lambda img: torch.tensor(list(img.convert("RGB").getdata()), dtype=torch.float32).T.reshape(3, 8, 8) / 255
    monkeypatch.setattr(cp, "for_model", lambda m: {"size": [8, 8]})
    monkeypatch.setattr(cp, "transform", lambda spec: to_tensor)
    monkeypatch.setattr(cp, "fingerprint", lambda spec: "p")
    backbone = _Counting()
    heads = [_Head(backbone, s) for s in (1, 2, 3)]
    for color in ((200, 10, 10), (10, 200, 10)):
        image = _png(color)
        x = to_tensor(Image.open(io.BytesIO(image))).unsqueeze(0)
        before = backbone.calls
        got = [infer._run_content_head(image, h) for h in heads]
        assert backbone.calls == before + 1                       # once for all three heads
        with torch.no_grad():
            want = [float(torch.sigmoid(h(x))[0]) for h in heads]
        assert got == pytest.approx(want, abs=0)
