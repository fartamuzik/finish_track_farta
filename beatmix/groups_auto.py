"""Work out what each exported track is (drums / kick / bass / melody / vocals) when FL names are
generic ("Insert 10", "3-Й (1)"): split the sum of all tracks with HTDemucs and see which stem
each track ends up in. Names that clearly say what they are (Kick, 808, Hats…) still win."""
import json
from pathlib import Path

import numpy as np

from automix import AUDIO_EXT, KEYWORDS, KICK, SKIP, audible_span, name_labels, trim_tail
from common import BAND_CENTRES, band_db, load, pad_to, save, undb


def _by_name(stem):
    import re
    n = stem.lower()
    tokens = set(re.split(r"[^0-9a-zа-яё]+", n))
    if any(k in n for k in SKIP):
        return "skip"
    if any(k in n for k in KICK):
        return "kick"
    for g, keys in KEYWORDS:
        for k in keys:
            if (len(k) <= 3 and any(t.startswith(k) for t in tokens)) or (len(k) > 3 and k in n):
                return g
    return None


def low_share(x, fc=150):
    e = undb(band_db(x)) ** 2
    return float(e[BAND_CENTRES < fc].sum() / (e.sum() + 1e-20))


def auto_groups(stems_dir, work_dir, log=print, skip=()):
    from separate import separate
    stems_dir, work_dir = Path(stems_dir), Path(work_dir)
    files = [p for p in sorted(stems_dir.iterdir()) if p.suffix.lower() in AUDIO_EXT and p.name not in skip]
    labels = name_labels([p.name for p in files])
    tracks, result, by_name_skipped = {}, {n: "skip" for n in skip}, {}
    for p in files:
        named = _by_name(labels[p.name])
        x = trim_tail(load(p))
        if np.max(np.abs(x)) < 1e-5:
            result[p.name] = "skip"
            continue
        if named == "skip":
            result[p.name] = "skip"
            by_name_skipped[p.name] = x
            continue
        tracks[p.name] = (x, named)
    if not tracks and by_name_skipped:  # все названия «похожи на микс» — значит, это не про них; берём по звуку
        log("  все названия похожи на готовый микс — определяю дорожки по звуку")
        tracks = {name: (x, None) for name, x in by_name_skipped.items()}
    if not tracks:
        raise RuntimeError("в присланном нет дорожек со звуком (все файлы — тишина)")
    n = max(x.shape[1] for x, _ in tracks.values())
    beat = sum(pad_to(x, n) for x, _ in tracks.values())
    a, b = audible_span(beat)  # лишняя тишина из экспорта FL — не разбирать её нейросетью
    beat, n0 = beat[:, a:b], n
    n = b - a
    sep_dir = work_dir / "_beat_stems"
    beat_path = work_dir / "_beat_sum.wav"
    save(beat_path, beat * (0.9 / max(1e-9, np.abs(beat).max())))
    log("  разбираю бит на стемы, чтобы понять, какая дорожка что такое…")
    stems = separate(beat_path, sep_dir)
    S = {g: pad_to(v, n).mean(axis=0) for g, v in stems.items()}
    scale = 0.9 / max(1e-9, np.abs(beat).max())
    info = {}
    for name, (x, named) in tracks.items():
        t = pad_to(x, n0)[:, a:b].mean(axis=0) * scale
        e = float(np.dot(t, t)) + 1e-20
        share = {g: float(np.dot(t, s) / e) for g, s in S.items()}
        g = max(share, key=share.get)
        if share[g] < 0.15:  # nothing clear (FX, very quiet layers): treat as music
            g = "other"
        if g == "vocals" and share["other"] > share["vocals"] - 0.15:
            g = "other"  # vocal chops / sung samples in a beat belong to the music
        if named:
            g = named
        elif g == "drums" and low_share(x) > 0.5:
            g = "kick"
        result[name] = g
        info[name] = {k: round(v, 2) for k, v in share.items()}
    with open(work_dir / "groups_auto.json", "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    with open(work_dir / "groups_auto_details.json", "w") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    return result
