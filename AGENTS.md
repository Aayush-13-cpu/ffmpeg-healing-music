# Healing music generator

ffmpeg synthesizes, mixes and masters everything; Python writes the score and the filtergraphs.
Setup and usage for people: `README.md`.

    python3 music.py analyze          # after changing references/: rebuilds standard.json
    python3 music.py make 528 [SEED]  # one original hour: render -> verify -> judges -> releases/
    python3 music.py make recipes/example.json   # same, with instructions
    python3 test_music.py             # run after every change to music.py or measure.py

| Path | What it is |
|---|---|
| `references/` | The user's tracks. Measured for style only, never sampled, never edited |
| `standard.json` | Allowed range per metric. Generated: edit `FIXED` / `TOLERANCE` in `measure.py`, not this file |
| `RUBRIC.md` | What the two judges (Codex and Claude) score, 1-10. They see the first of six movements. Approval = every score 7+ from both; after two attempts the best one is released and labelled |
| `output/HZ-SEED/attempt-N/` | Evidence for each attempt: score, report, spectrum, verdicts, mp3 |
| `releases/` | Finished hours (FLAC + MP3). All passed every gate; the log says if both judges approved |

## Improving it (the loop)

1. Read `failures` in `report-N.json` (N = movement) and `problems` in both `verdict-*.json` of the newest attempts.
2. Fix the cause in `music.py` (instrument, composer or layer level), not the one track.
3. Run the tests, then `make` with a fresh seed.

Rules:
- Never widen a gate or soften the rubric to get a pass. Change them only when they are shown to be wrong.
- The same model must not be both author of a change and its only judge; that is why there are two.
- No agent here can hear. The user's ear overrules every number and verdict.
- Avoid ffmpeg's `apad` (hangs in `amix` graphs) and `chorus` (clicks).
- Titles may name the frequency, since it is really there and measured. Do not claim it heals or treats anything.
