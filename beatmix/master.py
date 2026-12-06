"""Mastering: Matchering against the reference, plus a gentler variant with our own limiter."""
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.ndimage import minimum_filter1d

from common import SR, db, load, lufs, save, tonal_shape, undb


def limiter(x, ceiling_db=-1.0, lookahead_ms=5.0, release_ms=80.0, block=16, os=4):
    """Look-ahead peak limiter driven by 4x-oversampled peaks (true-peak aware)."""
    up = signal.resample_poly(x, os, 1, axis=1)
    pk = np.max(np.abs(up), axis=0)
    n = x.shape[1]
    pk = np.pad(pk, (0, max(0, n * os - len(pk))))[: n * os].reshape(n, os).max(axis=1)
    nb = int(np.ceil(n / block))
    pk = np.pad(pk, (0, nb * block - n)).reshape(nb, block).max(axis=1)
    g = np.minimum(1.0, undb(ceiling_db) / np.maximum(pk, 1e-9))
    la = max(1, int(lookahead_ms * SR / 1000 / block))
    g = minimum_filter1d(g, size=2 * la + 1, mode="nearest")
    rel = np.exp(-1.0 / (release_ms * SR / 1000 / block))
    env = np.empty_like(g)
    e = 1.0
    for i, v in enumerate(g):
        e = v if v < e else rel * e + (1 - rel) * v
        env[i] = e
    env = np.convolve(np.pad(env, la, mode="edge"), np.ones(la) / la, mode="same")[la:-la]
    gain = np.interp(np.arange(n), np.arange(nb) * block + block / 2, env)
    y = x * gain[None, :]
    c = undb(ceiling_db)
    return np.clip(y, -c, c).astype(np.float32), float(db(gain.min()))


def soft_clip(x, ceiling_db, knee=0.7, os=4):
    """Oversampled soft clipper: rounds off only the tallest peaks (kick/snare hits) instead of
    letting the limiter duck the whole mix around them -> keeps drums dense and punchy."""
    c = undb(ceiling_db)
    a = knee * c
    up = signal.resample_poly(x, os, 1, axis=1)
    ax = np.abs(up)
    over = ax > a
    up[over] = np.sign(up[over]) * (a + (c - a) * np.tanh((ax[over] - a) / (c - a)))
    return signal.resample_poly(up, 1, os, axis=1)[:, : x.shape[1]].astype(np.float32)


def to_loudness(x, target_lufs, ceiling_db=-1.0, iters=8, clip_headroom_db=None):
    """Raise level into the limiter until integrated loudness hits the target.
    With clip_headroom_db, a soft clipper set that many dB above the limiter ceiling takes the
    biggest peaks first."""
    g = target_lufs - lufs(x)
    y, gr = x, 0.0
    for _ in range(iters):
        z = x * undb(g)
        if clip_headroom_db is not None:
            z = soft_clip(z, ceiling_db + clip_headroom_db)
        y, gr = limiter(z, ceiling_db)
        err = target_lufs - lufs(y)
        if abs(err) < 0.15:
            break
        g += err
    return y, gr


def restore_air(master_x, pre_x, cutoff_hz):
    """Reference was band-limited (lossy): Matchering would copy its missing top end.
    Keep the master below the cutoff and take the beat's own content above it, level-matched
    at the band just under the cutoff."""
    fc = cutoff_hz * 0.9
    sos = signal.butter(4, fc, btype="lowpass", fs=SR, output="sos")
    n = min(master_x.shape[1], pre_x.shape[1])
    m, p = master_x[:, :n], pre_x[:, :n]
    m_low = signal.sosfiltfilt(sos, m, axis=1)
    p_high = p - signal.sosfiltfilt(sos, p, axis=1)
    band = signal.butter(4, [fc * 0.6, fc * 0.85], btype="band", fs=SR, output="sos")
    gm = np.sqrt(np.mean(signal.sosfiltfilt(band, m, axis=1) ** 2))
    gp = np.sqrt(np.mean(signal.sosfiltfilt(band, p, axis=1) ** 2)) + 1e-12
    return (m_low + p_high * (gm / gp)).astype(np.float32), float(db(gm / gp))


def master(premaster_path, ref_path, out_dir, ref_lufs, quieter_by=1.5, log=print, cutoff_hz=None):
    import matchering as mg
    out_dir = Path(out_dir)
    a = out_dir / "master_matchering.wav"
    raw = out_dir / "_matchering_nolimit.wav"
    log("  Matchering…")
    mg.log(None)
    mg.process(target=str(premaster_path), reference=str(ref_path),
               results=[mg.pcm24(str(a)), mg.Result(str(raw), "FLOAT", use_limiter=False, normalize=False)])
    # Matchering normalises to 0 dBFS sample peak, which can overshoot after conversion to MP3/AAC:
    # catch inter-sample peaks at -1 dBTP with the limiter (only a fraction of a dB on most material)
    am = load(a)
    x = load(raw)
    if cutoff_hz:
        pre = load(premaster_path)
        am, _ = restore_air(am, pre, cutoff_hz)
        x, _ = restore_air(x, pre, cutoff_hz)
    am, a_gr = limiter(am, -1.0)
    save(a, am)
    # only back off when the reference is really loud; quiet references are matched as they are
    target = ref_lufs - quieter_by if ref_lufs > -12 else ref_lufs
    b, gr = to_loudness(x, target)
    bpath = out_dir / "master_soft.wav"
    save(bpath, b)
    raw.unlink(missing_ok=True)
    return {"matchering": str(a), "soft": str(bpath), "soft_target_lufs": round(target, 1),
            "soft_max_gain_reduction_db": round(gr, 1),
            "matchering_tp_fix_db": round(a_gr, 1)}


def master_own(pre, ref_info, target_lufs, cutoff_hz=None):
    """Our own gentle chain: broad tonal nudge toward the reference (no top-end boosts with lossy
    refs), light glue compression, then the true-peak limiter up to the target loudness."""
    from pedalboard import Compressor
    from automix import _frames_db, apply_eq, eq_curve
    curve = eq_curve(tonal_shape(pre), ref_info["mix"]["shape"], "master", cutoff_hz=cutoff_hz)
    x = apply_eq(pre, curve)
    thr = float(np.percentile(_frames_db(x), 85))
    x = Compressor(threshold_db=thr, ratio=1.5, attack_ms=30.0, release_ms=200.0)(x, SR)
    y, gr = to_loudness(x.astype(np.float32), target_lufs, clip_headroom_db=2.0)
    return y, {"eq_db": [round(float(v), 2) for v in curve], "glue_threshold_db": round(thr, 1),
               "limiter_max_gr_db": round(gr, 1)}
