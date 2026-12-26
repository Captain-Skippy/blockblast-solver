# Autoplayer (experimental)

This reference implementation comes from the record runs. It runs on a computer (Linux, macOS should work)
and plays Block Blast on an Android phone connected over USB. **It has only ever run on one phone,
with a 1080x2400 screen.** Screen positions, colors and timings are tuned to that phone, so on
anything else expect to adapt `supervise.py` (screen classification), `fast_play.py` (drag
coordinates) and `app_restart.py` (menu taps). It is shared as-is, for reading and tinkering.

Use a dedicated test phone. During automatic restarts the launcher temporarily changes
[Android's SQLite defaults](sqlite_mode.py). Other apps that open databases during that
window can pick up the same settings. To keep the device defaults, remove
`'--sqlite-mode', 'wal'` from `LIVE_FLAGS` in [run.py](run.py).

## What it does

- **Sees** the screen as a video stream (the scrcpy server), and reads the board, tray and score
  from frames.
- **Plans** each tray with the engine in `../engine`, switching to the Game 51 hard-mode planner
  (`C2` weights + 1-deal & 2-deal survival vetoes) when the dealer turns hostile.
- **Moves** pieces through a small touch helper (`input-helper/`) that runs on the phone from
  `/data/local/tmp` through adb's shell. No app install, no root.
- **Keeps the game alive**: it goes Settings → Home → Classic about every 72 seconds to reset the
  game's dealer timer, checks after every drag that the piece landed, restarts the app at safe moments
  (memory use, app age, 2 MiB SQLite save-history resets) and proves the board, score and combo came
  back exactly. It starts a new game after a game over.
- **Protects the combo** by reopening Classic before a move could break the streak. On this version
  that clears the counter for moves without a clear while preserving the board, score and combo.
  See `combo_guard2_required` and `after_reentry` in `fast_play.py`.
- **Holds** instead of guessing: on any screen it cannot prove is safe, it writes
  `SUPERVISOR_HOLD.json` or `COMBO_HOLD` in the game folder and stops sending input.

## Setup

1. Install Tesseract with English language data. Check that `tesseract --list-langs` includes `eng`.
   Build the engine with `make` in the repo root. For a dry run without a phone, use
   `python3 autoplay/run.py --print`. This unpacks the weights and prints the command without starting play.
2. `adb` on your PATH, USB debugging on, the phone connected (`adb devices` shows it).
3. The scrcpy server, version 5.0.1: download `scrcpy-server-v5.0.1` from
   <https://github.com/Genymobile/scrcpy/releases> and set `BB_SCRCPY_SERVER` to its path.
4. `ffmpeg` and `pip install numpy pillow`.
5. Block the game's network access. The automatic restarts refuse to run without this, so ads and
   server config changes can't interrupt a game:
   ```sh
   adb shell cmd connectivity set-chain3-enabled true
   adb shell cmd connectivity set-package-networking-enabled false com.block.juggle
   ```
   A phone reboot clears it.
6. Open Block Blast in Classic mode with a game on screen.

## Run

```sh
python3 autoplay/run.py --base ~/blockblast-runs     # plays until --hours (default 168) or STOP
touch ~/blockblast-runs/STOP                         # stop after the current controller exits
```

Each game gets a `game-NN` folder with a per-tray log (`trays.jsonl`), checkpoints and screenshots.
Keep your run folder private. Raw screenshots and logs can contain device or player identifiers.

Optional: `BB_NOTIFY_CMD` is a command run with a message as its last argument whenever the bot holds,
for example a script that sends you a push notification. `BB_SERIAL` picks the phone if several are
connected. The `--serial` argument overrides that environment variable for the helper and supervisor.
The default score reader is limited to 12 digits. The experimental wide reader can be selected with
`BB_WIDE_SCORE_READER=1`. Validate digit and board detection on your own device before relying on it.

## Files

| File | Role |
|---|---|
| `run.py` | Launcher with the record settings |
| `supervise.py` | Long-running loop: classifies the screen, runs the controller, handles game over and holds |
| `fast_play.py` | The controller: perception, planning, drags, re-entries, verification |
| `bbpy.py` | ctypes wrapper for the engine |
| `video.py`, `input_transport.py`, `precise_drag.py` | Screen stream and touch input |
| `live_vision.py`, `live_bevel.py`, `tray_*.py`, `score_observation.py`, `wide_score.py`, `restart_identity.py` | Reading the board, tray and score (fixed to 1080x2400) |
| `app_restart.py`, `history_restart.py`, `sqlite_mode.py` | Safe app restarts |
| `combo_safety.py`, `hold_resolution.py`, `late_landing.py`, `duptrap.py`, `adaptive_cadence.py` | Guards found necessary in long runs |
| `input-helper/` | The phone-side touch helper (Java source, prebuilt dex, `build.sh`) |
| `tests/` | The subset of the original tests that runs without recorded phone screenshots |

Comments in the code refer to experiments and games by number. They are the original development
notes and were left in.
