"""The intake reads how a picked image was made from the PNG itself (#296): kura-comfy's record first, else the graph."""
import json
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import comfy_output_intake as intake  # noqa: E402


def _png(path, **text):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    body = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    for k, v in text.items():
        body += chunk(b"tEXt", k.encode() + b"\0" + v.encode("latin1"))
    path.write_bytes(body + chunk(b"IEND", b""))
    return path


GRAPH = {"1": {"class_type": "PresetPick_anima", "inputs": {
            "chara": "Es | es", "style": "Sekali | sekali_p_artist", "concept": "(なし)", "prompt": "", "seed": 42}},
         "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x", "images": ["1", 0]}}}


def test_kura_comfys_record_wins(tmp_path):
    made = {"model": "anima.safetensors", "prompt": "1girl", "preset": "kura-comfy 0.20.9 PresetPick_anima chara=es",
            "seed": 7, "loras": ["a.safetensors:0.8"], "note": "not a PNG field"}
    p = _png(tmp_path / "a.png", prompt=json.dumps(GRAPH), kura_generation=json.dumps(made))
    assert intake.generation_of(p) == {k: made[k] for k in ("model", "prompt", "preset", "seed", "loras")}


def test_an_older_image_gives_what_its_graph_holds(tmp_path):
    p = _png(tmp_path / "b.png", prompt=json.dumps(GRAPH), kura_lora_age=json.dumps({"z.safetensors": {}, "a.safetensors": {}}))
    assert intake.generation_of(p) == {"preset": "PresetPick_anima chara=es style=sekali_p_artist", "seed": 42,
                                       "loras": ["a.safetensors", "z.safetensors"]}


def test_a_plain_graph_gives_model_seed_and_loras(tmp_path):
    g = {"1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "m.safetensors"}},
         "2": {"class_type": "LoraLoader", "inputs": {"lora_name": "l.safetensors", "strength_model": 0.6}},
         "3": {"class_type": "KSampler", "inputs": {"seed": 5}}}
    assert intake.generation_of(_png(tmp_path / "c.png", prompt=json.dumps(g))) == {
        "model": "m.safetensors", "loras": ["l.safetensors:0.6"], "seed": 5}


def test_a_file_that_says_nothing_has_no_record(tmp_path):
    assert intake.generation_of(_png(tmp_path / "d.png")) is None
    (tmp_path / "e.jpg").write_bytes(b"\xff\xd8\xff")
    assert intake.generation_of(tmp_path / "e.jpg") is None
    assert intake.generation_of(_png(tmp_path / "f.png", prompt="not json")) is None


def test_a_name_with_spaces_is_still_a_readable_source():
    assert intake.source_of("desk", "IMG 0001|a%.jpg") == "comfyui://desk/IMG%200001%7Ca%25.jpg"
    assert intake.source_of("desk", "写真/a(1).png") == "comfyui://desk/写真/a(1).png"
