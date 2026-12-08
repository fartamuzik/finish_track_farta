"""Shared audio helpers: I/O, loudness, spectra, dynamics, true peak."""
from math import gcd

from pathlib import Path

import numpy as np
import pyloudnorm as pyln
import soundfile as sf
from scipy import signal

SR = 44100

# 1/3-octave band centres used everywhere for tonal balance (25 Hz .. 16 kHz)
BAND_CENTRES = np.array([25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630,
                         800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000,
                         12500, 16000], dtype=float)
BAND_EDGES = np.column_stack([BAND_CENTRES / 2 ** (1 / 6), BAND_CENTRES * 2 ** (1 / 6)])

# Coarse bands for human-readable reports
REPORT_BANDS = [
    ("саб 20–60 Гц", 20, 60), ("бас 60–120 Гц", 60, 120), ("низ-середина 120–250 Гц", 120, 250),
    ("гул 250–500 Гц", 250, 500), ("середина 0.5–1 кГц", 500, 1000), ("середина 1–2 кГц", 1000, 2000),
    ("присутствие 2–4 кГц", 2000, 4000), ("яркость 4–8 кГц", 4000, 8000), ("воздух 8–16 кГц", 8000, 16000),
]


def load(path, sr=SR):
    """Load any audio file as float32 stereo array of shape (2, n) at `sr`."""
    try:
        x, fs = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:  # m4a / aac / opus and other formats libsndfile can't read: decode with ffmpeg
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "decoded.wav"
            r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-c:a", "pcm_f32le", str(tmp)],
                               capture_output=True)
            if r.returncode != 0:
                raise RuntimeError(f"не могу прочитать файл {Path(path).name}")
            x, fs = sf.read(str(tmp), dtype="float32", always_2d=True)
    x = x.T
    if x.shape[0] == 1:
        x = np.vstack([x, x])
    elif x.shape[0] > 2:
        x = x[:2]
    if fs != sr:
        g = gcd(int(fs), int(sr))
        x = signal.resample_poly(x, sr // g, int(fs) // g, axis=1).astype(np.float32)
    return np.ascontiguousarray(x)


def save(path, x, sr=SR, subtype="PCM_24"):
    sf.write(str(path), np.asarray(x, dtype=np.float32).T, sr, subtype=subtype)


def db(v, floor=1e-12):
    return 20 * np.log10(np.maximum(np.abs(v), floor))


def undb(v):
    return 10 ** (np.asarray(v) / 20)


_meters = {}


def lufs(x, sr=SR):
    """Integrated loudness (BS.1770, gated). Returns -inf for silence."""
    if x.shape[1] < int(0.5 * sr) or np.max(np.abs(x)) < 1e-6:
        return float("-inf")
    m = _meters.setdefault(sr, pyln.Meter(sr))
    with np.errstate(divide="ignore"):
        v = m.integrated_loudness(x.T.astype(np.float64))
    return float(v)


def true_peak_db(x, os=4):
    up = signal.resample_poly(x, os, 1, axis=1)
    return float(db(np.max(np.abs(up))))


def band_db(x, sr=SR):
    """Tonal balance: energy per 1/3-octave band in dB (mid channel, Welch PSD)."""
    mid = 0.5 * (x[0] + x[1])
    f, p = signal.welch(mid, fs=sr, nperseg=16384, noverlap=8192)
    df = f[1] - f[0]
    out = np.empty(len(BAND_CENTRES))
    for i, (lo, hi) in enumerate(BAND_EDGES):
        sel = (f >= lo) & (f < hi)
        out[i] = 10 * np.log10(np.sum(p[sel]) * df + 1e-20)
    return out


def tonal_shape(x, sr=SR):
    """Band levels after normalising the signal to -23 LUFS, so shapes are comparable."""
    L = lufs(x, sr)
    if not np.isfinite(L):
        return np.full(len(BAND_CENTRES), -120.0)
    return band_db(x * undb(-23 - L), sr)


def report_bands_db(x, sr=SR):
    mid = 0.5 * (x[0] + x[1])
    L = lufs(x, sr)
    if np.isfinite(L):
        mid = mid * undb(-23 - L)
    f, p = signal.welch(mid, fs=sr, nperseg=16384, noverlap=8192)
    df = f[1] - f[0]
    return np.array([10 * np.log10(np.sum(p[(f >= lo) & (f < hi)]) * df + 1e-20)
                     for _, lo, hi in REPORT_BANDS])


def punch_db(x, sr=SR, frame_s=0.4):
    """Median short-term crest factor (peak/RMS) over active frames: how much hits stick out."""
    mono = np.max(np.abs(x), axis=0)
    sq = 0.5 * (x[0] ** 2 + x[1] ** 2)
    n = int(frame_s * sr)
    k = len(mono) // n
    if k < 2:
        return float("nan")
    pk = mono[: k * n].reshape(k, n).max(axis=1)
    rms = np.sqrt(sq[: k * n].reshape(k, n).mean(axis=1))
    active = rms > undb(db(rms.max()) - 30)
    if active.sum() < 2:
        return float("nan")
    return float(np.median(db(pk[active]) - db(rms[active])))


def stereo_width(x, sr=SR, lo=None, hi=None):
    """Side/Mid energy ratio in dB (−inf = mono). Optional band limits."""
    m = 0.5 * (x[0] + x[1])
    s = 0.5 * (x[0] - x[1])
    if lo or hi:
        sos = signal.butter(4, [lo or 20, hi or 20000], btype="band", fs=sr, output="sos")
        m, s = signal.sosfilt(sos, m), signal.sosfilt(sos, s)
    return float(10 * np.log10((np.sum(s ** 2) + 1e-20) / (np.sum(m ** 2) + 1e-20)))


def pad_to(x, n):
    if x.shape[1] >= n:
        return x[:, :n]
    return np.pad(x, ((0, 0), (0, n - x.shape[1])))


def hf_cutoff(x, sr=SR, drop_db=40.0):
    """Frequency where a lossy file's spectrum falls off a cliff (YouTube/MP3 ~16 kHz), else None."""
    f, p = signal.welch(0.5 * (x[0] + x[1]), fs=sr, nperseg=8192)
    pdb = 10 * np.log10(p + 1e-20)
    ref = np.median(pdb[(f > 2000) & (f < 8000)])
    for fc in np.arange(11000, min(20500, sr / 2 - 500), 250):
        hi = pdb[(f > fc) & (f < min(fc + 2000, sr / 2))]
        if len(hi) and np.mean(hi) < ref - drop_db:
            return float(fc)
    return None
