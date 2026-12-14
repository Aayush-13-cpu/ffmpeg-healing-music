# Healing music generator

Generates original one-hour ambient tracks around a frequency you choose (432, 528, 741 ...). ffmpeg makes every
sound and does the mixing and mastering; Python writes the score. Each track is measured against a standard taken
from reference tracks, then judged by two AI models (Codex and Claude) before it is released.

## Setup

You need:

- Linux or macOS (built on Ubuntu), 8 GB of RAM and about 5 GB of free disk
- `ffmpeg` and `ffprobe`, version 7 (built on 7.1)
- Python 3 (built on 3.13)
- [Codex CLI](https://github.com/openai/codex) and [Claude Code](https://claude.com/claude-code), both logged in.
  `make` stops with an error if either one cannot answer. Every run uses a little of your quota on both.

```sh
git clone https://github.com/Aayush-13-cpu/ffmpeg-healing-music.git && cd ffmpeg-healing-music
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 test_music.py        # must print: ok
codex login status           # must say you are logged in
claude -p "say ok"           # must answer
```

## Make a track

```sh
python3 music.py make 528        # any frequency from 100 to 1200 Hz
python3 music.py make 528 7      # another piece: change the seed number
python3 music.py make recipes/example.json   # with instructions
```

It takes about 25 minutes. The result is `releases/528hz-7.flac` and `.mp3`, exactly one hour long. The same
frequency and seed always give the same piece, and a seed that was already used is refused: pick a new one.

Instructions are a small JSON file. Only `hz` is required:

```json
{
 "hz": 432,
 "seed": 1,
 "mode": "minor",
 "layers": {"felt": {"lufs": -19}, "air": {"lufs": -38}}
}
```

- `mode`: `major`, `minor`, `dorian`, `lydian` or `mixolydian`
- `lufs`: how loud a layer is. Closer to 0 is louder; 3 is a clear change
- `send`: how much reverb it gets, in dB
- `fx`: the layer's ffmpeg audio filters, if you want to replace them

| Layer | What you hear |
|---|---|
| `bass` | deep note under each chord |
| `pad` | slow warm chords |
| `pedal` | the one note held through the whole track, tuned to your frequency |
| `felt` | the soft piano-like melody |
| `bowl` | singing bowl |
| `shimmer` | faint high notes |
| `air` | soft noise bed |
| `binaural` | quiet tone 6 Hz apart between left and right (headphones) |

## How it works

1. **Invent**: picks a key in which your frequency is exactly a note, chord progressions that all contain that note,
   and a different melody for each of the six ten-minute movements.
2. **Render**: ffmpeg synthesizes each note once, then adds effects, reverb, mix, EQ and limiter.
3. **Verify**: measures loudness, tone balance, movement, clicks, tuning and similarity against `standard.json`.
   Anything outside the allowed range fails.
4. **Validate**: Codex and Claude each score the first movement using `RUBRIC.md`, without seeing each other's answer.
5. **Release**: after at most two attempts, the best one is rendered to a full hour. The last line printed says
   whether both judges approved it.

| File | What it is |
|---|---|
| `music.py` | composer, instruments, mixing, judging, release |
| `measure.py` | all measurements and the standard |
| `test_music.py` | quick checks, no rendering (about 15 seconds) |
| `standard.json`, `analysis/` | the standard and the reference measurements it comes from |
| `RUBRIC.md`, `verdict.schema.json` | what the judges are asked and the form of their answer |
| `AGENTS.md`, `CLAUDE.md` | rules for AI agents; Codex and Claude Code load them when started in this folder |

Not in the repo: the tracks in `references/` (other people's music), `output/`, `releases/` and `cache/`. You do not
need the reference tracks to make music. Run `analyze` only if you put your own tracks in `references/`: it replaces
the standard.

## Change it

| You want to change | Look in `music.py` at |
|---|---|
| how an instrument sounds | `pad`, `bass`, `pedal`, `bowl`, `felt` |
| default loudness, reverb and effects | the `layers` at the end of `invent` |
| chords and voicings | `invent`, `voicing` |
| the melody | `lead_plan`, and the lead part of `compose` |
| track length | `MOVEMENTS` (ten minutes each), and `seconds` in `FIXED` in `measure.py` and in `standard.json` |

Read `AGENTS.md` first: it has the working loop and the rules, for people too. The main ones are to run the tests
after every change, never loosen the standard just to get a pass, and trust your ears over the scores.

For every attempt, `output/<track>/attempt-N/` holds the score, measurements, spectrum pictures, both verdicts and an
mp3 of the first movement. Start there when something sounds wrong.

Known weak spots, from the judges' last reviews: some chord changes move all pad voices in parallel or jump too far,
and a ringing melody note sometimes rubs against the next chord. Good first tasks.

## Problems

- **`... exists: use another seed`**: that piece was already made. Use another number, or delete its `output/` folder.
- **`codex could not judge` / `claude could not judge`**: log in to that tool, or wait for your quota to reset.
- **`NOT RELEASED`**: a measurement was out of range. The lines above it say which one. Try another seed.
