#!/usr/bin/env python3
"""Original healing music, made and mixed by ffmpeg. Nothing reaches releases/ without meeting the standard.

  python3 music.py analyze          measure references/ -> standard.json, analysis/
  python3 music.py make HZ [SEED]   one-hour track: invent, render, verify, have Codex and Claude judge, release
  python3 music.py make SONG.json   same, with instructions: {"hz": 528, "seed": 1, "mode": "minor",
                                    "layers": {"felt": {"lufs": -19, "send": 0}}}   (only hz is required)
"""
import hashlib, itertools, json, math, os, random, shutil, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import measure as m
from measure import NAMES, SR

ROOT = Path(__file__).resolve().parent
CACHE, OUTPUT, RELEASES, ANALYSIS = (ROOT / d for d in ("cache", "output", "releases", "analysis"))
STANDARD, SCHEMA = ROOT / "standard.json", ROOT / "verdict.schema.json"
F32 = ["-c:a", "pcm_f32le", "-ar", str(SR)]
MODES = {"major": [0, 2, 4, 5, 7, 9, 11], "lydian": [0, 2, 4, 6, 7, 9, 11], "mixolydian": [0, 2, 4, 5, 7, 9, 10],
         "dorian": [0, 2, 3, 5, 7, 9, 10], "minor": [0, 2, 3, 5, 7, 8, 10]}
BEAT = 6  # binaural difference in Hz (theta)
ATTEMPTS = 2  # then the best one is released, labelled with its scores
MOVEMENTS, UNIT = 6, 600  # one continuous hour, composed as six ten-minute movements in one key; nothing repeats
HOUR = MOVEMENTS * UNIT
LEAD_IN = 15  # each movement is rendered from 15 s early, past any reverb or echo, so the parts join sample for sample
RENDERED = LEAD_IN + UNIT + 2
STEADY = 60  # held tones are a 60 s sample repeated, so each of their frequencies is a multiple of 1/60 Hz


def ffmpeg(*args, data=None):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-y", *map(str, args)], input=data or b"", capture_output=True, timeout=900)
    if r.returncode:
        raise RuntimeError(f"ffmpeg failed:\n{r.stderr.decode(errors='replace')[-3000:]}")


# ---------------------------------------------------------------- instruments (aevalsrc expressions)
# In every one, L and R share their main voice and phase, so the mix survives a mono phone speaker.

def wave(f, amp, phase, vibrato=""):
    return f"{amp:.5f}*sin({2 * math.pi * f:.6f}*t+{phase:.3f}{vibrato})"


def bloom(attack, release, dur, fade):
    """Rise, then sink by `fade` nepers over the note: chords that breathe instead of sitting flat."""
    return (f"pow(sin(PI/2*min(1,t/{attack:.3f})*min(1,({dur:.3f}-t)/{release:.3f})),2)"
            f"*exp(-{fade / dur:.5f}*max(0,t-{attack:.3f}))")


def pad(f, dur, rng):
    """Strings/choir-like: a steady voice plus one that wanders around it, with harmonics that breathe independently.
    The wandering is synthesized because ffmpeg's `chorus` filter steps its delay and clicks."""
    phase, shared = [rng.uniform(0, 6.28) for _ in range(7)], rng.uniform(.5, .8)
    channels = []
    for cents in (-5, 5):
        parts, rate, drift = [], rng.uniform(.25, .45), rng.uniform(0, 6.28)
        for n in range(1, 7):
            vibrato = f"+{2.4 * n:.2f}*sin({2 * math.pi * rate:.4f}*t+{drift:.2f})"
            voices = (wave(f * n, n ** -1.4, phase[n], f"+{.8 * n:.2f}*sin({2 * math.pi * shared:.4f}*t)") + "+"
                      + wave(f * n * 2 ** (cents / 1200), n ** -1.4 * min(1, .45 + .13 * n), phase[n], vibrato))
            parts.append(f"({voices})*(1+{wave(rng.uniform(.04, .13), .12 * min(n, 5), rng.uniform(0, 6.28))})")
        channels.append(f"0.12*{bloom(min(3.2, dur * .24), dur * .4, dur, 1.7)}*({'+'.join(parts)})")
    return channels


def bass(f, dur, rng):
    """Deep, round, nearly mono, with a slow pulse inside each note."""
    return [f"0.3*(1+{wave(rng.uniform(.5, .7), .22, 0)})*{bloom(1, min(3.5, dur * .25), dur, 1.7)}*({wave(f, 1, 0)}+{wave(f * 2 ** (c / 1200), .2, 0)}"
            f"+{wave(f * 2, .22, 1)}+{wave(f * 3, .06, 2)})" for c in (-3, 3)]


def whole(hz):
    """Nearest frequency that completes whole cycles in STEADY seconds."""
    return round(hz * STEADY) / STEADY


def pedal(f, dur, rng):
    """The one note held through every chord. Seamless when repeated every STEADY seconds."""
    return ["0.3*(" + "+".join(
        f"({wave(whole(f * n), a, n)}+{wave(whole(f * n * 2 ** (cents / 1200)), a * .4, n)})"
        f"*(1+{wave(rng.choice((2, 3, 4, 5)) / STEADY, .3, rng.uniform(0, 6.28))})"
        for n, a in ((1, 1), (2, .16), (3, .05))) + ")" for cents in (-4, 4)]


def bowl(f, dur, rng):
    """Singing bowl: each partial is a close pair, so it beats. Partials sit on fifth and major third."""
    phase = rng.uniform(0, 6.28)
    channels = []
    for swirl in (-.4, .4):
        parts = []
        for ratio, amp, tau, beat in ((1, 1, 8, .35), (2.99, .4, 4.5, .6), (5.03, .14, 2.2, .9), (8.02, .04, 1, 1.4)):
            pair = "+".join(wave(f * ratio + s * beat / 2, amp, phase + s * swirl) for s in (-1, 1))
            parts.append(f"exp(-t/{tau})*({pair})")
        channels.append(f"0.2*(1-exp(-t*45))*min(1,({dur:.3f}-t)/2)*({'+'.join(parts)})")
    return channels


def felt(f, dur, rng):
    """Felt piano/harp: slightly inharmonic, upper partials die first."""
    speed = math.sqrt(f / 300)
    phase = [rng.uniform(0, 6.28) for _ in range(6)]
    return [f"0.3*(1-exp(-t*80))*min(1,({dur:.3f}-t)/.5)*(" + "+".join(
        f"exp(-t*{speed * (.1 + .4 * n):.4f})*"
        + wave(f * n * math.sqrt(1 + .0004 * n * n) * 2 ** (cents / 1200), n ** -2, phase[n])
        for n in range(1, 6)) + ")" for cents in (-.4, .4)]


def binaural(f, dur, rng):
    return [wave(whole(f), .2, 0), wave(whole(f) + BEAT, .2, 0)]


def cached(key, inputs):
    """Render once; a retry that only changes the mix reuses every note."""
    out = CACHE / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".wav")
    if not out.exists():
        tmp = out.with_suffix(".tmp.wav")
        ffmpeg(*inputs, *F32, tmp)
        tmp.rename(out)
    return out


def sample(instrument, f, dur):
    exprs = instrument(f, dur, random.Random(f"{f:.4f}"))
    src = f"aevalsrc=exprs='{'|'.join(exprs)}':c=stereo:s={SR}:d={dur:.3f}"
    return cached(src, ["-f", "lavfi", "-i", src])


# ---------------------------------------------------------------- composition

def name(midi):
    return f"{NAMES[midi % 12]}{midi // 12 - 1}"


def clash(a, b):
    return abs(a - b) in (1, 13)


def invent(hz, seed, mode=None, layers=None):
    """A new piece in which `hz` is exactly a note of the key and belongs to every chord."""
    rng = random.Random(f"{hz}-{seed}")
    note = round(69 + 12 * math.log2(hz / 440))
    while True:
        key, degree = mode or rng.choice(list(MODES)), rng.choice((0, 2, 4))
        scale = MODES[key]
        # Roots with a perfect fifth that contain the held note as 1, 9, 3, 5 or 7, but never as the 9 of a
        # minor chord, where it would rub against the third.
        roots = [r for r in range(7) if (scale[(r + 4) % 7] - scale[r]) % 12 == 7
                 and (held := (scale[degree] - scale[r]) % 12) in (0, 2, 3, 4, 7, 10, 11)
                 and not (held == 2 and (scale[(r + 2) % 7] - scale[r]) % 12 == 3)]
        length = rng.choice((4, 4, 5))
        options = [c for c in itertools.product(roots, repeat=length) if 0 in c and len(set(c)) >= 4
                   and all(a != b and (scale[a] - scale[b]) % 12 != 6 for a, b in zip(c, c[1:] + c[:1]))]
        if len(options) > 5:
            break
    cycles = rng.choice((16, 17, 18) if length == 4 else (15, 16, 17))
    bar = UNIT / (cycles * length)  # 7..9.4 s per chord
    slots = rng.choice((4, 5, 6))
    movements = []
    for _ in range(MOVEMENTS):
        contour = [0]
        while len(contour) < 4:  # a shape that always moves and never just zigzags between two notes
            step = contour[-1] + rng.choice((-2, -1, 1, 2))
            if step not in contour:
                contour.append(step)
        movements.append({"progressions": rng.sample(options, 3), "contour": contour, "pattern": sorted(rng.sample(range(slots), 3))})
    echo = round(1500 * bar / slots)
    recipe = {
        "hz": hz, "seed": seed, "a4": hz / 2 ** ((note - 69) / 12), "tonic": NAMES[(note - scale[degree]) % 12],
        "mode": key, "pedal_midi": 55 + (note - 55) % 12, "bar": bar, "cycles": cycles, "slots": slots,
        "movements": movements,
        "reverb_seconds": round(rng.uniform(5, 7), 1), "reverb_damping_hz": rng.randrange(1600, 2600, 100),
        # lufs = loudness of the layer in the mix, send = reverb level relative to it
        "layers": {
            "bass": {"lufs": -20, "send": -20, "fx": "lowpass=f=300"},
            "pad": {"lufs": -20, "send": -6, "fx": "highpass=f=110,lowpass=f=1000:p=1,lowpass=f=2400"},
            "pedal": {"lufs": -27, "send": -6, "fx": "lowpass=f=2500"},
            "felt": {"lufs": -20.5, "send": -3, "fx": f"highpass=f=250,lowpass=f=1700,aecho=0.9:0.7:{echo}:0.22"},
            "bowl": {"lufs": -28, "send": -3, "fx": "anull"},
            "shimmer": {"lufs": -40, "send": 2, "fx": "highpass=f=600,lowpass=f=1600"},
            "air": {"lufs": -41, "fx": "highpass=f=60,lowpass=f=700:p=1"},
            "binaural": {"lufs": -43, "fx": "anull"},
        },
    }
    for layer, changes in (layers or {}).items():
        recipe["layers"][layer] |= changes
    return recipe


def voicing(classes, third, previous, held, floor, used):
    """Four open voices without rubs, moving as little as possible; the held note is left to the pedal."""
    notes = [n for n in range(max(48, floor), max(48, floor) + 25) if n % 12 in classes and n % 12 != held % 12 and not clash(n, held)]
    options = [v for v in itertools.combinations(notes, 4)
               if v[1] - v[0] >= 5 and v[2] - v[1] >= 3 and v[3] - v[2] >= 3 and third in {n % 12 for n in (*v, held)}
               and len({n % 12 for n in v}) >= 2 and not any(clash(a, b) for a, b in itertools.combinations(v, 2))]
    # An already used voicing costs extra, so a returning chord comes back in a new position.
    return min(options, key=lambda v: sum(abs(a - b) for a, b in zip(v, previous)) + 5 * used.count(v)
               - 2 * len({n % 12 for n in v}))


def lead_plan(rng, length, cycles):
    """Lead notes per bar and the role of each cycle: two waves with a quiet bridge between them."""
    first, bridge, second = round(cycles * .28), round(cycles * .5), round(cycles * .78)
    plan, roles = [], []
    for c in range(cycles):
        if c in (0, bridge):
            role, options = "hint", ((0, 0, 1, 2), (0, 1, 0, 2))
        elif c in (first, second):
            role, options = "peak", ((4, 3, 2, 4), (3, 4, 1, 4), (4, 2, 4, 2))
        elif c == cycles - 1:
            role, options = "close", ((3, 2, 1, 0), (2, 1, 2, 0))
        else:
            role, options = "build" if c in (first - 1, second - 1) else "sing", (
                (3, 2, 1, 3), (3, 3, 0, 3), (3, 1, 3, 2), (3, 2, 3, 0), (3, 0, 3, 2), (3, 4, 2, 1))
        plan += [*rng.choice(options), *(2,) * (length - 4)]
        roles.append(role)
    return plan, roles, bridge


def compose(recipe):
    """Return ({layer: [(instrument, hz, seconds, start, gain, pan)]}, readable score lines) for the whole hour."""
    rng = random.Random(recipe["seed"])
    scale, tonic, held, bar = MODES[recipe["mode"]], NAMES.index(recipe["tonic"]), recipe["pedal_midi"], recipe["bar"]
    length, cycles, slots = len(recipe["movements"][0]["progressions"][0]), recipe["cycles"], recipe["slots"]
    freq = lambda midi: recipe["a4"] * 2 ** ((midi - 69) / 12)
    score = {layer: [] for layer in recipe["layers"] if layer != "air"}
    sheet, voices, used, previous_note, hits = [], (50, 57, 62, 67), [], 0, []

    for number, i in itertools.product(range(MOVEMENTS), range(length * cycles)):
        if i == 0:
            movement, (plan, roles, bridge) = recipe["movements"][number], lead_plan(rng, length, cycles)
        start, c, k = number * UNIT + i * bar, i // length, i % length
        role = roles[c]
        r = movement["progressions"][(0, 0, 1, 0, 2, 2, 1)[c % 7]][k]
        arc = .8 - .2 * math.cos(4 * math.pi * i / (length * cycles))  # two waves that end where they began
        one, three, five, seven, nine = ((tonic + scale[(r + d) % 7]) % 12 for d in (0, 2, 4, 6, 1))
        classes = {one, three, five, seven} | ({nine} if (nine - one) % 12 == 2 else set())
        low = 29 + (one - 29) % 12  # F1..E2
        voices = voicing(classes, three, voices, held, low + 17, used[-3 * length:])
        used.append(voices)
        # The upper bass lets go early: overlapping neighbours there would cluster under the pad.
        score["bass"] += [(bass, freq(low), bar + 3.5, start, arc, 0), (bass, freq(low + 12), bar + 1.2, start, .55 * arc, 0)]
        # Voices enter one after another, so chords melt into each other instead of switching.
        score["pad"] += [(pad, freq(v), bar * 1.75, start + e * bar, arc * .92 ** j, p)
                         for j, (v, e, p) in enumerate(zip(voices, (.04, .16, 0, .1), (-.2, .2, -.12, .12)))]

        free = lambda notes: [n for n in notes if n % 12 in classes and not any(clash(n, v) for v in (*voices, held))]
        texture = []
        if role != "close" and (high := free(range(81, 93))):
            texture.append("shimmer")
            score["shimmer"].append((pad, freq(rng.choice(high)), bar * 1.75, start, arc, rng.choice((-.4, .4))))
        if role in ("build", "peak"):  # strings double the two upper pad voices an octave up for the fullest parts
            texture.append("strings")
            score["pad"] += [(pad, freq(v + 12), bar * 1.75, start + .2 * bar, .3 * arc, p) for v, p in zip(voices[2:], (-.4, .4))
                             if not any(clash(v + 12, w) for w in (*voices, held))]
        if k == 0:
            # The bowl's fifth partial is a major third, so over a minor chord it prefers the third. It rings on, so
            # its note must not rub against this chord's pad or the one still fading.
            texture.append("bowl")
            strikes = [one, five, three] if (three - one) % 12 == 4 else [three, five, one]
            ringing = (*voices, held, *(used[-2] if len(used) > 1 else ()))
            if strike := next((48 + p for p in strikes if not any(clash(48 + p, v) for v in ringing)), None):
                score["bowl"].append((bowl, freq(strike), 14, start, arc, rng.choice((-.3, .3))))

        # Lead: bar 1 of a cycle states the motif (backwards after the bridge), bar 2 answers it lower,
        # bar 3 inverts it, the rest fall to a close.
        ladder, count = free(range(70, 89)), plan[i]
        contour = movement["contour"] if c < bridge else movement["contour"][::-1]
        centre = 77 + {"peak": 4, "build": 2, "sing": rng.choice((-1, 0, 1)), "hint": -1, "close": -2}[role]
        shape = [2.5 * (s - sum(contour) / 4) for s in contour]
        shape = (shape, [s - 3 for s in shape], [-s for s in shape], [3, 1, -1.5, -4], [2, -1, -3, -5])[k]
        before, notes = hits, []
        for h in range(count):
            wanted = centre + shape[h] + (rng.choice((-2, 0, 0, 2)) if c > 1 and h else 0)
            # The last note is still ringing: no semitone against it, and leaps past a fifth or a tritone cost extra.
            leap = lambda n: abs(n - previous_note) if previous_note else 0
            notes.append(min((n for n in ladder if n not in (previous_note, *notes[-2:])),
                             key=lambda n: abs(n - wanted) + 9 * (leap(n) == 1) + 4 * (leap(n) == 6) + 2 * max(0, leap(n) - 7)))
            previous_note = notes[-1]
        while hits == before or len(hits) != count:  # same rhythm only when the motif returns
            hits = movement["pattern"] if k == 0 and count == 3 and c % 3 == 1 else sorted(rng.sample(range(slots), count))
            if not count or (k == 0 and c % 3 == 1):
                break
        for j, (n, h) in enumerate(zip(notes, hits)):
            score["felt"].append((felt, freq(n), 9, start + h * bar / slots + rng.uniform(.01, .05),
                                  arc * (1 if j == 0 else rng.uniform(.65, .88)), rng.uniform(-.35, .35)))
        quality = ("maj" if (seven - one) % 12 == 11 else "dom") if (three - one) % 12 == 4 else "min"
        sheet.append(f"{start:6.1f}s {role:5} {NAMES[one]}{quality}7  bass {name(low)}+{name(low + 12)}  pad {' '.join(map(name, voices))}"
                     f"  lead {' '.join(f'{name(n)}@{h * bar / slots:.1f}' for n, h in zip(notes, hits)) or '-'}"
                     f"  {'+'.join(texture)}")

    for start in range(0, HOUR, STEADY):
        score["pedal"].append((pedal, freq(held), STEADY, start, 1, 0))
        if abs(freq(held) - recipe["hz"]) > 1:  # the named frequency itself, quieter the higher (more piercing) it is
            score["pedal"].append((pedal, recipe["hz"], STEADY, start, min(.35, 110 / recipe["hz"]), 0))
        score["binaural"].append((binaural, freq(held - 12), STEADY, start, 1, 0))
    head = (f"{recipe['tonic']} {recipe['mode']}, A4={recipe['a4']:.2f} Hz, {bar:.2f}s per chord, {HOUR}s in {MOVEMENTS} movements, "
            f"held note {name(held)} = {freq(held):.2f} Hz, named frequency {recipe['hz']} Hz. "
            "Lead notes are name@seconds after the chord starts.")
    return score, [head, *sheet]


# ---------------------------------------------------------------- render

def place(events, origin):
    """Add the notes onto a silent timeline that begins at `origin`. No reference audio ever enters this path."""
    track, notes = np.zeros((RENDERED * SR, 2), np.float32), {}
    for inst, f, dur, start, gain, pan in events:
        if start + dur <= origin or start >= origin + RENDERED:
            continue
        if (inst, f, dur) not in notes:
            notes[inst, f, dur] = m.decode(sample(inst, f, dur))
        at = round(start * SR) - origin * SR
        note, at = notes[inst, f, dur][max(0, -at):], max(0, at)
        note = note[:len(track) - at]
        track[at:at + len(note)] += note * np.float32([gain * (1 - pan), gain * (1 + pan)])
    return track


def air(seed):
    """A continuous soft bed filling the space between the notes, with a slow drift that never lines up with the chords."""
    join = 5 * SR
    noise = "".join(f"anoisesrc=c=pink:r={SR}:a=.3:d={UNIT + 5}:seed={seed + i}[n{i}];" for i in (0, 1))
    graph = (f"{noise}[n0][n1]join=inputs=2:channel_layout=stereo,"
             f"volume='.75+.25*sin(2*PI*t*47/{UNIT})*sin(2*PI*t*19/{UNIT})':eval=frame")
    bed = m.decode(cached(graph, ["-filter_complex", graph])).copy()
    ramp = np.sin(np.linspace(0, np.pi / 2, join, dtype=np.float32))[:, None]
    bed[:join] = bed[:join] * ramp + bed[UNIT * SR:UNIT * SR + join] * ramp[::-1]  # its end now flows into its start
    bed = bed[:UNIT * SR]
    return np.concatenate([bed[-LEAD_IN * SR:], bed, bed[:(RENDERED - LEAD_IN - UNIT) * SR]])


def reverb_ir(seconds, damping):
    """Synthetic hall: noise whose highs decay faster than its lows."""
    graph = (f"anoisesrc=c=white:r={SR}:d={seconds}:seed=11[a];anoisesrc=c=white:r={SR}:d={seconds}:seed=29[b];"
             f"[a][b]join=inputs=2:channel_layout=stereo,highpass=f=140,asplit[l][h];"
             f"[l]lowpass=f={damping},aeval='val(ch)*exp(-6.9*t/{seconds})':c=same[lo];"
             f"[h]highpass=f={damping},lowpass=f=9000,aeval='val(ch)*exp(-17*t/{seconds})':c=same[hi];"
             f"[lo][hi]amix=inputs=2:normalize=0,aeval='val(ch)*(1-exp(-t*40))':c=same,adelay=25:all=1,"
             "pan=stereo|c0=c0+.25*c1|c1=c1+.25*c0")  # partly correlated, so the tail survives mono
    return cached(graph, ["-filter_complex", graph])


def match_eq(bands, standard):
    """Mastering EQ: the dB per band that brings the mix inside the standard, at most 6 dB either way."""
    gain = dict.fromkeys(bands, 0.0)
    for _ in range(80):  # bands are shares of one total, so moving one moves all: iterate until settled
        total = 10 * math.log10(sum(10 ** ((bands[k] + gain[k]) / 10) for k in bands))
        for k in bands:
            now, (lo, hi) = bands[k] + gain[k] - total, standard[k]
            gain[k] = min(6, max(-6, gain[k] + .5 * (min(max(now, lo + 1.2), hi - 1.2) - now)))
    entries = [f"entry({edge:.0f},{gain[k]:.2f})" for k, (a, b) in m.BANDS.items() for edge in (a * 1.15, b / 1.15)]
    return f"firequalizer=gain_entry='{';'.join(entries)}':delay=.12:zero_phase=on", gain


def render(recipe, standard, out, part=0, desk=None):
    """Render one movement. The first one sets the `desk` (layer gains, EQ, master gain); the others reuse it unchanged."""
    CACHE.mkdir(exist_ok=True)
    stems = out / "stems"
    stems.mkdir(parents=True)
    score, sheet = compose(recipe)
    layers, origin, final = recipe["layers"], part * UNIT - LEAD_IN, out / f"movement-{part + 1}.wav"

    def build(layer):
        track = air(recipe["seed"]) if layer == "air" else place(score[layer], origin)
        path = stems / f"{layer}.wav"
        ffmpeg("-f", "f32le", "-ar", SR, "-ac", 2, "-i", "-", "-af", layers[layer]["fx"], *F32, path, data=memoryview(track).cast("B"))
        return path

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        list(pool.map(lambda n: sample(*n), {e[:3] for events in score.values() for e in events
                                             if e[3] < origin + RENDERED and e[3] + e[2] > origin}))
        paths = list(pool.map(build, layers))
        if not desk:  # every layer is gained to its loudness target, so recipe levels mean what they say
            levels = [x["lufs"] for x in pool.map(m.loudness, paths)]
            if min(levels) <= -70:
                raise RuntimeError(f"a layer is silent: {dict(zip(layers, levels))}")
            desk = {"gains": [layers[layer]["lufs"] - level for layer, level in zip(layers, levels)]}

    inputs, graph, dry, wet = [], [], "", ""
    for i, (cfg, path, gain) in enumerate(zip(layers.values(), paths, desk["gains"])):
        inputs += ["-i", path]
        graph.append(f"[{i}:a]volume={gain:.2f}dB" + (f",asplit[d{i}][s{i}]" if "send" in cfg else f"[d{i}]"))
        dry += f"[d{i}]"
        if "send" in cfg:
            graph.append(f"[s{i}]volume={cfg['send']}dB[w{i}]")
            wet += f"[w{i}]"
    inputs += ["-i", reverb_ir(recipe["reverb_seconds"], recipe["reverb_damping_hz"])]
    # A darker IR packs its energy into the notes' range; `trim` makes "send" the real wet/dry ratio (measured).
    trim = math.sqrt(recipe["reverb_damping_hz"] / 14000)
    graph.append(f"{wet}amix=inputs={wet.count('[')}:normalize=0[send];"
                 f"[send][{len(paths)}:a]afir=gtype=none:irnorm=2,volume={trim:.4f}[rev];"
                 f"{dry}[rev]amix=inputs={len(paths) + 1}:normalize=0,highpass=f=28[o]")
    mix, eqd = stems / "mix.wav", stems / "eq.wav"
    ffmpeg(*inputs, "-filter_complex", ";".join(graph), "-map", "[o]", "-t", RENDERED, *F32, mix)
    if "eq" not in desk:
        desk["eq"], moves = match_eq(m.balance(mix), standard)
    ffmpeg("-i", mix, "-af", desk["eq"], "-t", RENDERED, *F32, eqd)
    if "master" not in desk:
        desk["master"] = sum(standard["lufs"]) / 2 - m.loudness(eqd)["lufs"]
    # Limit at 192 kHz so the ceiling holds for true (inter-sample) peaks.
    ffmpeg("-i", eqd, "-af", f"volume={desk['master']:.2f}dB,aresample=192000,alimiter=limit=.8414:level=false:attack=5:"
           f"release=250:latency=true,aresample={SR}:osf=s32", "-c:a", "pcm_s24le", final)
    shutil.rmtree(stems)
    if part == 0:
        ffmpeg("-ss", LEAD_IN, "-i", final, "-c:a", "libmp3lame", "-b:a", "192k", out / "preview.mp3")
        (out / "recipe.json").write_text(json.dumps(recipe, indent=1))
        (out / "score.txt").write_text("\n".join([*sheet, f"mastering EQ dB: { {k: round(v, 1) for k, v in moves.items()} }"]))
        m.picture(final, out / "spectrum.png", LEAD_IN, UNIT)
        m.picture(final, out / "excerpt.png", LEAD_IN + UNIT // 5, 120)  # same time scale as the reference pictures
    return final, desk


def assemble(parts, title):
    """Join the movements, which overlap identically, and write the hour as FLAC and MP3."""
    RELEASES.mkdir(exist_ok=True)
    flac, mp3 = RELEASES / f"{title}.flac", RELEASES / f"{title}.mp3"
    fades = ["-af", f"afade=t=in:d=6:curve=hsin,afade=t=out:st={HOUR - 40}:d=40:curve=hsin"]
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "s24le", "-ar", str(SR), "-ac", "2", "-i", "-",
                          *fades, "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", str(flac),
                          *fades, "-c:a", "libmp3lame", "-b:a", "320k", str(mp3)], stdin=subprocess.PIPE)
    for part in parts:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(part), "-f", "s24le", "-"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, check=True).stdout
        p.stdin.write(memoryview(raw)[LEAD_IN * SR * 6:(LEAD_IN + UNIT) * SR * 6])  # 6 bytes per 24-bit stereo sample
    p.stdin.close()
    if p.wait():
        raise RuntimeError("ffmpeg could not write the hour")
    return flac


# ---------------------------------------------------------------- verify (numbers) and validate (judges)

def outside(stats, standard):
    return [f"{k} = {stats[k]}, must be {lo} .. {hi}" for k, (lo, hi) in standard.items() if k in stats and not lo <= stats[k] <= hi]


def verify(recipe, standard, out, part=0):
    """Gate one movement against the standard. Returns the failures; an empty list is a pass."""
    final = out / f"movement-{part + 1}.wav"
    stats, fingerprint = m.measure(final, LEAD_IN, UNIT), m.chroma(final, LEAD_IN, UNIT)
    stats["named_tone_hz"], stats["named_tone_db"] = m.tone(final, recipe["hz"])
    if part:
        stats["seam_db"] = m.seam(out / f"movement-{part}.wav", LEAD_IN + UNIT, final, LEAD_IN)
    stats["tuning_error_hz"] = round(abs(stats["a4_hz"] - recipe["a4"]), 2)
    stats["tone_error_hz"] = round(abs(stats["named_tone_hz"] - recipe["hz"]), 2)
    others = [np.load(p) for p in (*ANALYSIS.glob("*.npy"), *RELEASES.glob("*.npy"))]
    parts = [fingerprint[:, i:i + 150] for i in range(0, 450, 150)]
    stats["similarity"] = max(m.similarity(part, other) for part in parts for other in others)
    np.save(out / f"fingerprint-{part + 1}.npy", fingerprint)
    failures = outside(stats, standard)
    (out / f"report-{part + 1}.json").write_text(json.dumps({"failures": failures, **stats}, indent=1))
    return failures


def ask(judge, prompt, images, out):
    """One independent verdict, asked twice at most. A judge that could not judge raises: silence is not approval."""
    try:
        return ask_once(judge, prompt, images, out)
    except (subprocess.TimeoutExpired, RuntimeError) as error:
        print(f"  {judge} gave no verdict, asking again: {str(error)[-200:]}", flush=True)
        return ask_once(judge, prompt, images, out)


def ask_once(judge, prompt, images, out):
    answer = out / f"verdict-{judge}.json"
    if judge == "codex":
        cmd = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-C", str(ROOT),
               "--output-schema", str(SCHEMA), "-o", str(answer)]
        for image in images:
            cmd += ["-i", str(image)]
        r = subprocess.run([*cmd, "-"], input=prompt, capture_output=True, text=True, timeout=240)
    else:
        r = subprocess.run(["claude", "-p", "--tools", "Read", "--allowedTools", "Read", "--no-session-persistence",
                            "--output-format", "json", "--json-schema", SCHEMA.read_text()],
                           input=prompt, capture_output=True, text=True, timeout=240, cwd=ROOT)
        if not r.returncode:
            answer.write_text(json.dumps(json.loads(r.stdout)["structured_output"], indent=1))
    if r.returncode:
        raise RuntimeError(f"{judge} could not judge: {(r.stderr or r.stdout)[-1500:]}")
    return json.loads(answer.read_text())


def validate(out):
    """Codex and Claude judge the same evidence separately. Returns {judge: verdict}."""
    references = sorted(ANALYSIS.glob("*.png"))
    sheet, recipe = (out / "score.txt").read_text().splitlines(), json.loads((out / "recipe.json").read_text())
    images = [out / "excerpt.png", out / "spectrum.png", *references]
    prompt = "\n\n".join([
        (ROOT / "RUBRIC.md").read_text(),
        f"## Candidate\nFolder: {out}\nFirst image, 120 s at the same scale as the references: {images[0]}\n"
        f"Second image, the whole first movement: {images[1]}\nReference spectra (the other images, 120 s each):\n"
        + "\n".join(map(str, references)),
        "## Score, first movement\n" + "\n".join(sheet[:1 + round(UNIT / recipe["bar"])]),
        "## Layers\n" + json.dumps(recipe["layers"]),
        "## Measured\n" + (out / "report-1.json").read_text(), "## Standard (allowed ranges)\n" + STANDARD.read_text()])
    with ThreadPoolExecutor(2) as pool:
        return dict(zip(("codex", "claude"), pool.map(lambda j: ask(j, prompt, images, out), ("codex", "claude"))))


def approved(verdict):
    return verdict["verdict"] == "approve" and min(verdict["scores"].values()) >= 7


def make(request):
    hz, seed = request["hz"], request.setdefault("seed", 1)
    if not 100 <= hz <= 1200:
        raise SystemExit("hz must be 100..1200: it has to be a playable note")
    if not STANDARD.exists():
        raise SystemExit("no standard.json: run `python3 music.py analyze` first")
    standard, title = json.loads(STANDARD.read_text()), f"{hz:g}hz-{seed}"
    work = OUTPUT / title
    if work.exists():
        raise SystemExit(f"{work} exists: use another seed")
    shutil.rmtree(CACHE, ignore_errors=True)

    recipe, best = invent(**request), None
    for attempt in range(1, ATTEMPTS + 1):  # judge the first movement before spending time on the other five
        out = work / f"attempt-{attempt}"
        print(f"[{attempt}/{ATTEMPTS}] {recipe['tonic']} {recipe['mode']}, seed {recipe['seed']}", flush=True)
        _, desk = render(recipe, standard, out)
        failures = verify(recipe, standard, out)
        print("  verify:", "pass" if not failures else "; ".join(failures), flush=True)
        changes = []
        if not failures:
            verdicts = validate(out)
            for judge, v in verdicts.items():
                print(f"  {judge}: {v['verdict']} {v['scores']} {' | '.join(v['problems'])}", flush=True)
            passed = all(map(approved, verdicts.values()))
            points = sum(sum(v["scores"].values()) for v in verdicts.values())
            if not best or (passed, points) > best[:2]:
                best = passed, points, json.loads(json.dumps(recipe)), desk, out
            if passed:
                break
            changes = [c for v in verdicts.values() if not approved(v) for c in v["adjust"]]
        if changes:  # same piece, remixed the way the judges asked
            for c in changes:
                layer = recipe["layers"][c["layer"]]
                layer["lufs"] += min(3, max(-3, c["lufs_change"]))
                if "send" in layer:
                    layer["send"] += min(3, max(-3, c["send_change"]))
        else:  # nothing to turn up or down: the idea itself failed, so write a new one
            recipe = invent(**{**request, "seed": recipe["seed"] + 1000})
    if not best:
        print(f"NOT RELEASED: no attempt met the measured standard. See {work}")
        return False

    passed, points, recipe, desk, out = best
    for part in range(1, MOVEMENTS):
        render(recipe, standard, out, part, desk)
        failures = verify(recipe, standard, out, part)
        print(f"  movement {part + 1}/{MOVEMENTS}:", "pass" if not failures else "; ".join(failures), flush=True)
        if failures:
            print(f"NOT RELEASED. See {out}")
            return False
    parts = [out / f"movement-{part + 1}.wav" for part in range(MOVEMENTS)]
    hour = assemble(parts, title)
    stats = m.whole_file(hour)
    if failures := outside(stats, standard):
        raise RuntimeError(f"the finished hour failed, do not publish {hour}: {failures}")
    for part in range(MOVEMENTS):
        shutil.copy(out / f"fingerprint-{part + 1}.npy", RELEASES / f"{title}-{part + 1}.npy")
    for part in work.glob("*/movement-*.wav"):
        part.unlink()
    label = "approved by both judges" if passed else "NOT approved by both judges, best of the attempts"
    print(f"RELEASED {hour} (+ mp3), {label}, {points}/100 points, {stats}")
    return True


def read_request(args):
    """`528`, `528 7` or `song.json`."""
    if not args[0].endswith(".json"):
        return {"hz": float(args[0]), "seed": int(args[1]) if len(args) > 1 else 1}
    request = json.loads(Path(args[0]).read_text())
    layers = invent(528, 1)["layers"]
    if unknown := set(request) - {"hz", "seed", "mode", "layers"} | set(request.get("layers", {})) - set(layers):
        raise SystemExit(f"{args[0]}: unknown {sorted(unknown)}. Layers: {', '.join(layers)}")
    if "hz" not in request or request.get("mode", "minor") not in MODES:
        raise SystemExit(f"{args[0]}: needs hz; mode, if given, is one of {', '.join(MODES)}")
    return request


def analyze():
    files = sorted(p for p in (ROOT / "references").iterdir() if not p.name.startswith("."))
    if not files:
        raise SystemExit("references/ is empty: put your tracks there first")
    ANALYSIS.mkdir(exist_ok=True)
    stats = {}
    for i, p in enumerate(files, 1):
        print("studying", p.name, flush=True)
        start = min(120, m.seconds(p) / 4)  # past the intro
        stats[p.name] = m.measure(p, start, 600)
        np.save(ANALYSIS / f"reference-{i}.npy", m.chroma(p, start, 600))
        m.picture(p, ANALYSIS / f"reference-{i}.png", start, 120)
    (ANALYSIS / "references.json").write_text(json.dumps(stats, indent=1))
    STANDARD.write_text(json.dumps(m.standard(list(stats.values())), indent=1))
    print(STANDARD.read_text())


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["analyze"]:
        analyze()
    elif args[:1] == ["make"] and len(args) in (2, 3):
        sys.exit(not make(read_request(args[1:])))
    else:
        raise SystemExit(__doc__)
