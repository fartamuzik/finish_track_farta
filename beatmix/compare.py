"""Quick A/B numbers: what the ear complains about first (spiky highs, thin drums, missing sub).

  python compare.py "мой бит из FL.wav" "master -10.5 LUFS.wav" [референс.mp3 ...]

All levels are relative to each file's own loudness, so files of different loudness compare fairly.
"""
import sys
from pathlib import Path

import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import SR, db, load, lufs  # noqa: E402


def band(x, lo, hi):
    sos = signal.butter(4, [lo, hi], "band", fs=SR, output="sos")
    return signal.sosfiltfilt(sos, x.mean(axis=0))


def crest(y, fr=0.4):
    n = int(fr * SR)
    k = len(y) // n
    f = y[: k * n].reshape(k, n)
    pk, rms = np.abs(f).max(axis=1), np.sqrt((f ** 2).mean(axis=1))
    a = rms > rms.max() * 10 ** (-30 / 20)
    return float(np.median(db(pk[a]) - db(rms[a])))


def rel(y, x):
    return float(10 * np.log10(np.mean(y ** 2) + 1e-20) - lufs(x))


def metrics(x):
    kk, sn, hf, sub = band(x, 40, 100), band(x, 150, 300), band(x, 6000, 13500), band(x, 25, 55)
    return {"LUFS": lufs(x), "верх 6–14к": rel(hf, x), "бочка": rel(kk, x), "удар бочки": crest(kk),
            "снейр": rel(sn, x), "саб": rel(sub, x)}


def main():
    rows = [(Path(p).name, metrics(load(p))) for p in sys.argv[1:]]
    keys = list(rows[0][1])
    w = max(len(n) for n, _ in rows) + 2
    print("".ljust(w) + "".join(k.rjust(12) for k in keys))
    for n, m in rows:
        print(n.ljust(w) + "".join(f"{m[k]:12.1f}" for k in keys))
    print("\nВерх выше на 2+ дБ, чем в твоём бите → будет «стрелять»; удар бочки ниже на 1+ дБ → "
          "ударные жиже; саб — сколько низа в миксе.")


if __name__ == "__main__":
    main()
