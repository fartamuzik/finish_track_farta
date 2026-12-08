"""Split a reference track into drums / bass / other / vocals with HTDemucs (CPU is fine)."""
import json
from pathlib import Path

import numpy as np
import torch

from common import SR, load, save

MODEL_DIR = Path(__file__).resolve().parent / "models" / "htdemucs"
_model = None


def get_model(model_dir=MODEL_DIR):
    global _model
    if _model is None:
        from demucs.htdemucs import HTDemucs
        from safetensors.torch import load_file
        cfg = json.load(open(Path(model_dir) / "htdemucs_config.json"))["kwargs"]
        m = HTDemucs(**cfg, segment=7.8)
        sd = load_file(str(Path(model_dir) / "htdemucs.safetensors"))
        sd = {k[6:] if k.startswith("state.") else k: v for k, v in sd.items()}
        m.load_state_dict(sd, strict=True)
        m.eval()
        _model = m
    return _model


def separate(path, out_dir, threads=None):
    """Return dict stem -> (2, n) array; caches WAVs in out_dir."""
    out_dir = Path(out_dir)
    names = ["drums", "bass", "other", "vocals"]
    if all((out_dir / f"{n}.wav").exists() for n in names):
        return {n: load(out_dir / f"{n}.wav") for n in names}
    from demucs.apply import apply_model
    if threads:
        torch.set_num_threads(threads)
    x = load(path, SR)
    model = get_model()
    wav = torch.from_numpy(x)
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    with torch.no_grad():
        import random
        random.seed(0)  # shifts=1 сдвигает звук на случайную величину — фиксируем, чтобы пересведение
        torch.manual_seed(0)  # с правками разбирало бит так же, как в первый раз
        est = apply_model(model, ((wav - mean) / std)[None], split=True, overlap=0.25, shifts=1,
                          segment=7.8)[0]
    est = est * std + mean
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {}
    for i, n in enumerate(model.sources):
        res[n] = est[i].numpy().astype(np.float32)
        save(out_dir / f"{n}.wav", res[n])
    return res
