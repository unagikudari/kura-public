"""The wd14 worker runs a shared content-head backbone once per image, with the same numbers.

2026-11-29: desk spent 35% of its wall time in content heads, re-running one frozen SwinV2
backbone (and its resize) for every head. Heads on one backbone object and one preprocessing
now share the image's features; anything else is computed as before.
"""
import pytest

torch = pytest.importorskip("torch")
from PIL import Image  # noqa: E402

from tagger import nodec_autotag_worker as w  # noqa: E402
from tagger.content_preprocessing import spec  # noqa: E402


class Counting(torch.nn.Module):
    def __init__(self, seed):
        super().__init__()
        torch.manual_seed(seed)
        self.net = torch.nn.Sequential(torch.nn.Flatten(), torch.nn.Linear(3 * 16 * 16, 8))
        self.calls = 0

    def forward(self, x):
        self.calls += 1
        return self.net(x)


class Head(torch.nn.Module):
    def __init__(self, backbone, seed, size=16):
        super().__init__()
        torch.manual_seed(seed)
        self.backbone, self.head = backbone, torch.nn.Linear(8, 1)
        self.preprocessing = spec(size, (0.5, 0.5, 0.5), (0.5, 0.5, 0.5))

    def forward(self, x):
        return self.head(self.backbone(x)).squeeze(-1)


@pytest.fixture
def image():
    return Image.new("RGB", (40, 30), (120, 30, 200))


def test_heads_on_one_backbone_share_one_forward_and_score_as_before(image, monkeypatch):
    monkeypatch.setattr(w, "DEVICE", "cpu")
    shared, other = Counting(0), Counting(1)
    heads = [Head(shared, 2), Head(shared, 3), Head(shared, 4), Head(other, 5)]
    alone = [w._content_head_prob(image, h) for h in heads]
    shared.calls = other.calls = 0
    features = {}
    together = [w._content_head_prob(image, h, features) for h in heads]
    assert together == alone
    assert (shared.calls, other.calls) == (1, 1)


def test_another_preprocessing_on_the_same_backbone_is_not_shared(image, monkeypatch):
    monkeypatch.setattr(w, "DEVICE", "cpu")
    backbone = Counting(0)
    a, b = Head(backbone, 1), Head(backbone, 2)
    b.preprocessing = spec(16, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225))
    expected = [w._content_head_prob(image, h) for h in (a, b)]
    backbone.calls = 0
    features = {}
    assert [w._content_head_prob(image, h, features) for h in (a, b)] == expected
    assert backbone.calls == 2


def test_a_model_without_backbone_and_head_runs_whole(image, monkeypatch):
    monkeypatch.setattr(w, "DEVICE", "cpu")

    class Whole(torch.nn.Module):
        preprocessing = spec(16, (0.5, 0.5, 0.5), (0.5, 0.5, 0.5))

        def __init__(self):
            super().__init__()
            self.net = torch.nn.Sequential(torch.nn.Flatten(), torch.nn.Linear(3 * 16 * 16, 1))

        def forward(self, x):
            return self.net(x).squeeze(-1)

    m = Whole()
    features = {}
    assert w._content_head_prob(image, m, features) == w._content_head_prob(image, m)
    assert features == {}
