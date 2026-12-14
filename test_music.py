"""python3 test_music.py  - checks the composer and the gates without rendering a track."""
import itertools, math

import numpy as np

import measure as m, music

for hz in (174, 285, 396, 417, 432, 528, 639, 741, 852, 963, 999):
    for seed in range(8):
        r = music.invent(hz, seed)
        assert 427 < r["a4"] < 453
        steps = 12 * math.log2(hz / r["a4"])
        assert abs(steps - round(steps)) < 1e-6, "the named frequency must be exactly a note"
        score, sheet = music.compose(r)
        assert all(score.values()), f"empty layer {hz} {seed}"
        midi = lambda f: round(69 + 12 * math.log2(f / r["a4"]))
        for start, group in itertools.groupby(score["pad"], key=lambda e: int(e[3] / r["bar"] + 1e-6)):
            notes = [midi(e[1]) for e in group] + [r["pedal_midi"]]
            assert len(notes) in (5, 6, 7) and not any(music.clash(a, b) for a, b in itertools.combinations(notes, 2)), "\n".join(sheet)
        for e in score["bowl"]:
            assert not any(abs(e[3] - p[3]) < r["bar"] * .5 and music.clash(midi(e[1]), midi(p[1])) for p in score["pad"]), "bowl rubs"
        lead = [e[1] for e in score["felt"] ]
        assert all(a != b for a, b in zip(lead, lead[1:])), "the lead got stuck on one note"
        assert all(e[3] < music.HOUR for events in score.values() for e in events)
        assert music.compose(r) == (score, sheet), "same recipe must give the same piece"

# Movements share no melody: the hour must not be ten minutes repeated.
score, _ = music.compose(music.invent(528, 1))
tunes = [[e[1] for e in score["felt"] if n * music.UNIT <= e[3] < (n + 1) * music.UNIT] for n in range(music.MOVEMENTS)]
assert len({tuple(t[:40]) for t in tunes}) == music.MOVEMENTS

# EQ pulls an unbalanced mix inside the standard.
std = {k: [-12, -6] for k in m.BANDS}
bands = dict(zip(m.BANDS, (-14, -3, -6, -8, -9, -13, -12)))
_, gain = music.match_eq(bands, std)
total = 10 * math.log10(sum(10 ** ((bands[k] + gain[k]) / 10) for k in bands))
assert all(-12 <= bands[k] + gain[k] - total <= -6 for k in bands)

# A progression matches itself in another key and at another time, and not an unrelated one.
rng = np.random.default_rng(1)
a, b = np.repeat(rng.random((12, 8)), 8, 1), np.repeat(rng.random((12, 8)), 8, 1)
assert m.similarity(a[:, 10:50], np.roll(a, 5, 0)) > .99 and m.similarity(a[:, 10:50], b) < .6

# A click 50 dB below full scale is caught inside music-like sound; the same sound without it is clean.
t = np.arange(5 * m.SR) / m.SR
smooth = .2 * np.sin(2 * np.pi * 220 * t) * np.minimum(1, t)
clicked = smooth.copy()
clicked[3 * m.SR] += .00316
assert m.clicks(smooth) == 0 and m.clicks(clicked) == 1

ok = {"verdict": "approve", "scores": {"harmony": 8, "sound": 7}}
assert music.approved(ok) and not music.approved({**ok, "scores": {"harmony": 9, "sound": 6}}) and not music.approved({**ok, "verdict": "reject"})
print("ok")
