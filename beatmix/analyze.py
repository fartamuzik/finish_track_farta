"""Measure a reference: overall loudness/tone/dynamics + the balance of its drums/bass/other/vocals."""
import re
from pathlib import Path

import numpy as np

from common import (SR, hf_cutoff, load, lufs, punch_db, report_bands_db, stereo_width, tonal_shape,
                    true_peak_db)
from fx import decay_time

GROUPS = ["drums", "bass", "other", "vocals"]
_STEM_KEYS = {
    "drums": ["drum", "барабан", "ударн"],
    "bass": ["bass", "бас"],
    "vocals": ["vocal", "voc", "вокал", "голос"],
    "other": ["other", "прочее", "остальн", "instrumental", "инструментал"],
}


def describe(x, sr=SR):
    return {
        "lufs": lufs(x, sr),
        "true_peak": true_peak_db(x),
        "punch": punch_db(x, sr),
        "width": stereo_width(x, sr),
        "width_low": stereo_width(x, sr, 20, 120),
        "shape": tonal_shape(x, sr).tolist(),
        "bands": report_bands_db(x, sr).tolist(),
        "decay": decay_time(x),  # насколько «мокрая» партия: время затухания нот, с (None — не понять)
    }


def load_ref_stems(folder):
    """Pick up stems already split in UVR (any naming containing Drums/Bass/Other/Vocals)."""
    found = {}
    for p in sorted(Path(folder).iterdir()):
        if p.suffix.lower() not in (".wav", ".flac", ".mp3", ".aiff", ".aif", ".ogg"):
            continue
        name = p.stem.lower()
        for g, keys in _STEM_KEYS.items():
            if g not in found and any(k in name for k in keys):
                found[g] = load(p)
                break
    return found


def analyze_reference(ref_path, work_dir, ref_stems_dir=None, log=print, cache_dir=None):
    work_dir = Path(work_dir)
    mix = load(ref_path)
    stems = load_ref_stems(ref_stems_dir) if ref_stems_dir else {}
    if len(stems) < 3:
        from separate import separate
        log(f"  делю референс на стемы (HTDemucs)… {Path(ref_path).name}")
        base = Path(cache_dir) if cache_dir else work_dir / "ref_stems"
        sep_dir = base / re.sub(r"[^\w.-]+", "_", Path(ref_path).stem)
        sep = separate(ref_path, sep_dir)
        for g in GROUPS:
            stems.setdefault(g, sep[g])
    info = {"file": str(ref_path), "mix": describe(mix), "stems": {}, "cutoff_hz": hf_cutoff(mix)}
    Lmix = info["mix"]["lufs"]
    for g in GROUPS:
        if g not in stems:
            continue
        d = describe(stems[g][:, : mix.shape[1]])
        d["rel"] = d["lufs"] - Lmix
        # A stem 30 dB under the mix is just separation bleed: treat the part as absent
        d["present"] = bool(np.isfinite(d["rel"]) and d["rel"] > -30)
        info["stems"][g] = d
    return info


def merge_references(infos):
    """Average several references into one target (balance in dB, shapes in dB)."""
    if len(infos) == 1:
        return infos[0]
    cuts = [i["cutoff_hz"] for i in infos if i.get("cutoff_hz")]
    out = {"file": [i["file"] for i in infos], "mix": {}, "stems": {}, "cutoff_hz": min(cuts) if cuts else None}
    for k in ("lufs", "true_peak", "punch", "width", "width_low"):
        out["mix"][k] = float(np.nanmean([i["mix"][k] for i in infos]))
    for k in ("shape", "bands"):
        out["mix"][k] = np.mean([i["mix"][k] for i in infos], axis=0).tolist()
    for g in GROUPS:
        have = [i["stems"][g] for i in infos if g in i["stems"] and i["stems"][g]["present"]]
        if not have:
            continue
        d = {"present": True}
        for k in ("lufs", "rel", "punch", "width", "width_low"):
            d[k] = float(np.nanmean([h[k] for h in have]))
        for k in ("shape", "bands"):
            d[k] = np.mean([h[k] for h in have], axis=0).tolist()
        dec = [h.get("decay") for h in have if h.get("decay") is not None]
        d["decay"] = float(np.median(dec)) if dec else None
        out["stems"][g] = d
    return out
