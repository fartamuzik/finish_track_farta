"""Reference finder: index a library of reference tracks once, then get the closest ones for a beat.

  python find_ref.py index  LIBRARY_DIR                       # builds/updates LIBRARY_DIR/_refindex.json
  python find_ref.py search LIBRARY_DIR BEAT.wav [--top 3] [--genre trap]

Sub-folders of the library are genres (e.g. LIBRARY/trap, LIBRARY/drill). Inside a genre the
ranking uses what matters for a mix reference: tempo, arrangement/tonal character (coarse bands),
busyness (onset rate) and dynamics. Fine EQ is ignored on purpose, so an unmixed beat is not
matched to references that share its mix problems.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import SR, load, lufs, punch_db, stereo_width, undb  # noqa: E402

AUDIO_EXT = (".wav", ".flac", ".mp3", ".aif", ".aiff", ".ogg", ".m4a")
COARSE = [("саб", 20, 60), ("низ", 60, 250), ("середина", 250, 2000), ("верх-середина", 2000, 6000),
          ("воздух", 6000, 16000)]
WEIGHTS = {"tempo": 0.35, "tone": 0.35, "busy": 0.15, "dyn": 0.15}


def coarse_bands(x):
    L = lufs(x)
    mid = 0.5 * (x[0] + x[1]) * (undb(-23 - L) if np.isfinite(L) else 1)
    f, p = signal.welch(mid, fs=SR, nperseg=16384, noverlap=8192)
    df = f[1] - f[0]
    return [float(10 * np.log10(np.sum(p[(f >= lo) & (f < hi)]) * df + 1e-20)) for _, lo, hi in COARSE]


def tempo_and_busy(x):
    import librosa
    mono = librosa.resample(x.mean(axis=0)[: 120 * SR], orig_sr=SR, target_sr=22050)
    env = librosa.onset.onset_strength(y=mono, sr=22050)
    t, _ = librosa.beat.beat_track(onset_envelope=env, sr=22050)
    on = librosa.onset.onset_detect(onset_envelope=env, sr=22050)
    return float(np.atleast_1d(t)[0]), float(len(on) / (len(mono) / 22050))


def features(path):
    x = load(path)
    bpm, busy = tempo_and_busy(x)
    return {"bpm": bpm, "busy": busy, "bands": coarse_bands(x), "punch": punch_db(x),
            "width": stereo_width(x), "lufs": lufs(x), "dur": x.shape[1] / SR}


def index(lib):
    lib = Path(lib)
    idx_p = lib / "_refindex.json"
    meta = json.load(open(idx_p)) if idx_p.exists() else []
    meta = [m for m in meta if (lib / m["path"]).exists()]
    known = {(m["path"], m["mtime"]) for m in meta}
    added = 0
    for p in sorted(lib.rglob("*")):
        if p.suffix.lower() not in AUDIO_EXT or "_stems" in p.relative_to(lib).parts:
            continue
        rel = p.relative_to(lib)
        key = (str(rel), int(p.stat().st_mtime))
        if key in known:
            continue
        meta = [m for m in meta if m["path"] != str(rel)]
        print(f"  индексирую {rel}")
        f = features(p)
        f.update({"path": str(rel), "mtime": key[1], "genre": rel.parts[0] if len(rel.parts) > 1 else ""})
        meta.append(f)
        added += 1
    json.dump(meta, open(idx_p, "w"), ensure_ascii=False, indent=1)
    print(f"В индексе {len(meta)} треков (новых: {added}).")
    return meta


def tempo_sim(a, b):
    d = min(abs(a - k * b) / a for k in (0.5, 1.0, 2.0))
    return max(0.0, 1 - d / 0.12)


def score(q, m):
    tone_rms = float(np.sqrt(np.mean((np.array(q["bands"]) - np.array(m["bands"])) ** 2)))
    parts = {
        "tempo": tempo_sim(q["bpm"], m["bpm"]),
        "tone": float(np.exp(-tone_rms / 4)),
        "busy": float(np.exp(-abs(np.log2((q["busy"] + 0.1) / (m["busy"] + 0.1))) / 0.5)),
        "dyn": float(np.exp(-abs(q["punch"] - m["punch"]) / 3)) if np.isfinite(q["punch"]) else 0.5,
    }
    return sum(WEIGHTS[k] * v for k, v in parts.items()), parts, tone_rms


def search(lib, beat, top=3, genre=None):
    lib = Path(lib)
    meta = json.load(open(lib / "_refindex.json"))
    if genre:
        meta = [m for m in meta if m["genre"].lower() == genre.lower()]
    q = features(beat)
    res = []
    for m in meta:
        s, parts, tone_rms = score(q, m)
        res.append({"path": m["path"], "genre": m["genre"], "score": round(s, 3), "bpm": round(m["bpm"]),
                    "tone_diff_db": round(tone_rms, 1), "parts": {k: round(v, 2) for k, v in parts.items()}})
    res.sort(key=lambda r: -r["score"])
    if not genre and res:  # suggest the genre whose best matches score highest
        by_g = {}
        for r in res[:10]:
            by_g[r["genre"]] = by_g.get(r["genre"], 0) + r["score"]
        guess = max(by_g, key=by_g.get)
    else:
        guess = genre
    return {"beat_bpm": round(q["bpm"]), "genre_guess": guess, "results": res[:top]}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("index")
    a.add_argument("library")
    b = sub.add_parser("search")
    b.add_argument("library")
    b.add_argument("beat")
    b.add_argument("--top", type=int, default=3)
    b.add_argument("--genre")
    args = ap.parse_args()
    if args.cmd == "index":
        index(args.library)
        return
    out = search(args.library, args.beat, args.top, args.genre)
    print(f"Темп бита ≈ {out['beat_bpm']} BPM; жанр по библиотеке: {out['genre_guess'] or '—'}")
    for i, r in enumerate(out["results"], 1):
        print(f"{i}. {r['path']} — балл {r['score']:.2f} (темп {r['bpm']} BPM, характер звука отличается "
              f"на {r['tone_diff_db']} дБ)")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
