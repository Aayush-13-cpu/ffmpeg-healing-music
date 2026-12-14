"""Measure tracks and set the standard. Deliberately knows nothing about how the music was made.

Style statistics only: no melody or audio is taken from a reference, so nothing can be copied from one.
"""
import re, subprocess

import numpy as np

SR = 48000
NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
BANDS = {"sub_20_60": (20, 60), "bass_60_150": (60, 150), "lowmid_150_400": (150, 400), "mid_400_1k": (400, 1000),
         "upmid_1k_3k": (1000, 3000), "high_3k_8k": (3000, 8000), "air_8k_16k": (8000, 16000)}


def window(start, seconds):
    return ["-ss", str(start)] + (["-t", str(seconds)] if seconds else [])


def decode(path, start=0, seconds=None, rate=SR, channels=2):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *window(start, seconds), "-i", str(path), "-map", "0:a:0",
                          "-ac", str(channels), "-ar", str(rate), "-f", "f32le", "-"],
                         stdout=subprocess.PIPE, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, channels)


def loudness(path, start=0, seconds=None):
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", *window(start, seconds), "-i", str(path), "-map", "0:a:0",
                          "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True, check=True).stderr
    tail = log[log.rindex("Summary:"):]
    get = lambda tag: float(re.search(tag + r":\s+(-?[\d.]+|-?inf)", tail).group(1))
    return {"lufs": get("I"), "lra": get("LRA"), "true_peak": get("Peak")}


def db(power):
    return round(float(10 * np.log10(power + 1e-12)), 1)


def spectra(x, n, hop):
    win = np.hanning(n)
    for i in range(0, max(1, len(x) - n + 1), hop):
        frame = x[i:i + n]
        yield np.abs(np.fft.rfft(win * np.pad(frame, (0, n - len(frame)))))


def count_events(flags, gap):
    """Number of separate runs of True, treating runs closer than `gap` frames as one."""
    hits = np.flatnonzero(flags)
    return int(len(hits) and 1 + (np.diff(hits) > gap).sum())


def chroma(path, start=0, seconds=None):
    """12 x T pitch-class energy, one column per second."""
    rate, n = 4000, 8192
    x = decode(path, start, seconds, rate, 1)[:, 0]
    f = np.fft.rfftfreq(n, 1 / rate)
    keep = (f > 60) & (f < 1000)
    pc = np.round(12 * np.log2(f[keep] / 440)).astype(int) % 12
    c = np.array([np.bincount(pc, s[keep], 12) for s in spectra(x, n, rate)]).T
    return c / (np.linalg.norm(c, axis=0) + 1e-9)


def similarity(a, b):
    """Best harmonic match of a against b over every time offset and all 12 transpositions. 1 = same progression."""
    if a.shape[1] > b.shape[1]:
        a, b = b, a
    a = a - a.mean(1, keepdims=True)
    best, width = 0, a.shape[1]
    for lag in range(b.shape[1] - width + 1):
        part = b[:, lag:lag + width]
        part = part - part.mean(1, keepdims=True)
        scale = np.linalg.norm(a) * np.linalg.norm(part) + 1e-9
        best = max(best, max((a * np.roll(part, k, 0)).sum() for k in range(12)) / scale)
    return round(float(best), 2)


def seconds(path):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                capture_output=True, text=True, check=True).stdout)


def mid_side_power(mid, side):
    n = 16384
    return np.fft.rfftfreq(n, 1 / SR), *(sum(s ** 2 for s in spectra(c, n, n)) for c in (mid, side))


def band_shares(f, power):
    """Each band in dB relative to the whole."""
    total = power[(f >= 20) & (f < 16000)].sum()
    return {k: db(power[(f >= a) & (f < b)].sum() / total) for k, (a, b) in BANDS.items()}


def balance(path):
    x = decode(path)
    f, mp, sp = mid_side_power(x.mean(1), (x[:, 0] - x[:, 1]) / 2)
    return band_shares(f, mp + sp)


# What the references may not define: engineering faults, honesty about the named frequency, and originality.
FIXED = {"true_peak": (-12, -1), "clicks": (0, 0), "clipped_samples": (0, 0), "balance_db": (0, 1), "end_peak_db": (-200, -55),
         "bass_width_db": (-200, -6), "width_db": (-10, -2), "seconds": (3600, 3600), "seam_db": (-200, -40),
         "tuning_error_hz": (0, .8), "tone_error_hz": (0, .3), "named_tone_db": (-36, 0), "similarity": (-1, .6)}
# How far outside the references' own spread still counts as their style.
TOLERANCE = {"lufs": 0, "lra": 1.5, "movement_db": 1.5, "bass_moves_per_min": 1, "lead_notes_per_min": 2,
             **dict.fromkeys(BANDS, 2)}


def standard(references):
    """{metric: [lowest, highest]} a release must meet."""
    style = {k: [round(min(r[k] for r in references) - t, 1), round(max(r[k] for r in references) + t, 1)]
             for k, t in TOLERANCE.items()}
    return {**style, **{k: list(v) for k, v in FIXED.items()}}


def clicks(mono):
    """Count 5 ms bursts of high frequency that tower over their surroundings and are loud enough to hear."""
    hf = np.diff(mono, 3)
    frames = (hf[:len(hf) // 240 * 240].reshape(-1, 240) ** 2).mean(1) + 1e-16
    local = np.concatenate([np.full(len(c), np.median(c)) for c in np.array_split(frames, max(1, len(frames) // 200))])
    return count_events((frames > 300 * local) & (frames > 3e-8), 4)  # 3e-8 = a one-sample click near -60 dBFS


def measure(path, start=0, seconds=None):
    x = decode(path, start, seconds).astype(np.float64)
    mid, side, minutes = x.mean(1), (x[:, 0] - x[:, 1]) / 2, len(x) / SR / 60
    out = loudness(path, start, seconds)

    f, mp, sp = mid_side_power(mid, side)
    out |= band_shares(f, mp + sp)
    low = (f >= 20) & (f < 120)
    out["width_db"], out["bass_width_db"] = db(sp.sum() / mp.sum()), db(sp[low].sum() / mp[low].sum())

    # Tuning: circular mean of every strong partial's offset from A440 equal temperament.
    n, cents, weight = 2 ** 17, [], []
    lo, hi = int(100 * n / SR), int(2000 * n / SR)
    for s in spectra(mid, n, n):
        k = np.arange(lo, hi)
        k = k[(s[k] > s[k - 1]) & (s[k] > s[k + 1]) & (s[k] > s[lo:hi].max() * .03)]
        a, b, c = (np.log(s[k + d] + 1e-12) for d in (-1, 0, 1))
        cents.append(1200 * np.log2((k + .5 * (a - c) / (a - 2 * b + c)) * SR / n / 440))
        weight.append(s[k])
    cents, weight = np.concatenate(cents), np.concatenate(weight)
    offset = np.angle((weight * np.exp(2j * np.pi * cents / 100)).sum()) * 100 / (2 * np.pi)
    classes = np.bincount((np.round((cents - offset) / 100).astype(int) + 9) % 12, weight, 12)
    out["a4_hz"] = round(440 * 2 ** (offset / 1200), 2)
    out["strongest_notes"] = [NAMES[i] for i in np.argsort(classes)[::-1][:7] if classes[i] > classes.max() * .05]

    # Lead: notes whose 600-2000 Hz level jumps 10 dB within 100 ms.
    n, hop = 2048, SR // 100
    f = np.fft.rfftfreq(n, 1 / SR)
    band = (f >= 600) & (f < 2000)
    e = 10 * np.log10(np.array([(s[band] ** 2).sum() for s in spectra(mid, n, hop)]) + 1e-12)
    out["lead_notes_per_min"] = round(count_events(e[10:] - e[:-10] > 10, 25) / minutes, 1)

    # Movement: how much the one-second level breathes, ignoring fades.
    level = np.array([db((c ** 2).mean()) for c in np.array_split(mid, max(1, len(mid) // SR))])
    body = level[len(level) // 10: len(level) - len(level) // 10]
    out["movement_db"] = round(float(np.percentile(body, 90) - np.percentile(body, 10)), 1)

    # Harmonic rhythm: changes of the strongest bass pitch class that hold for at least 2 s.
    rate, n = 2000, 4096
    f = np.fft.rfftfreq(n, 1 / rate)
    keep = np.flatnonzero((f > 38) & (f < 125))
    low = decode(path, start, seconds, rate, 1)[:, 0]
    track = [int(np.round(12 * np.log2(f[keep[s[keep].argmax()]] / 440))) % 12 for s in spectra(low, n, rate // 2)]
    held = [t for i, t in enumerate(track[2:], 2) if len(set(track[i - 2:i + 1])) == 1]
    out["bass_moves_per_min"] = round(sum(a != b for a, b in zip(held, held[1:])) / minutes, 1)

    # Faults.
    out["clicks"] = clicks(mid)
    out["clipped_samples"] = int((np.abs(x) >= .9999).sum())
    out["balance_db"] = round(abs(db((x[:, 0] ** 2).mean()) - db((x[:, 1] ** 2).mean())), 1)
    out["energy_shape_db"] = [db((c ** 2).mean()) for c in np.array_split(mid, 16)]
    return out


def whole_file(path):
    """Checks that only make sense on the finished hour."""
    length = seconds(path)
    end = np.abs(decode(path, length - 1)[-SR // 20:]).max()
    return {**loudness(path), "seconds": length, "end_peak_db": round(float(20 * np.log10(end + 1e-6)), 1)}


def seam(before, at, after, at_after):
    """How far apart two parts are where they are joined, in dB relative to the music. Very negative = inaudible."""
    a, b = decode(before, at, 1.5), decode(after, at_after, 1.5)
    return db(((a - b) ** 2).mean() / (a ** 2).mean())


def tone(path, hz):
    """(exact Hz of the steady peak nearest `hz`, its level in dB relative to the strongest steady partial)."""
    n = 2 ** 17
    s = np.median([s for s in spectra(decode(path).mean(1), n, n // 2)], 0)
    k = np.arange(int(hz * .985 * n / SR), int(hz * 1.015 * n / SR) + 1)
    k = k[s[k].argmax()]
    a, b, c = np.log(s[k - 1:k + 2] + 1e-12)
    return round(float((k + .5 * (a - c) / (a - 2 * b + c)) * SR / n), 2), round(float(20 * np.log10(s[k] / s.max())), 1)


def picture(path, out, start=0, seconds=None):
    """Log-frequency picture an agent can read note names from."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rate, n = 16000, 8192
    x = decode(path, start, seconds, rate, 1)[:, 0]
    grid, f = np.geomspace(36, 7500, 700), np.fft.rfftfreq(n, 1 / rate)
    image = np.array([np.interp(grid, f, s) for s in spectra(x, n, max(1600, len(x) // 2000))]).T
    image = 20 * np.log10(image / image.max() + 1e-6)
    fig, ax = plt.subplots(figsize=(17, 8))
    ax.imshow(image, aspect="auto", origin="lower", extent=[start, start + len(x) / rate, 0, 700], vmin=-75, vmax=0, cmap="magma")
    ticks = [55 * 2 ** i for i in range(8)]
    ax.set_yticks([np.interp(t, grid, range(700)) for t in ticks], [f"{t} (A{i + 1})" for i, t in enumerate(ticks)])
    ax.set_xlabel("seconds")
    fig.tight_layout()
    fig.savefig(out, dpi=70)
    plt.close(fig)
