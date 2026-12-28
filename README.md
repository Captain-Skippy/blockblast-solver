# Game 51 · Block Blast

By [CJ Horning](https://github.com/Captain-Skippy)

My best Block Blast score by hand is **1.2 million**. Over 12 weeks, I had Claude and other agents reverse engineer how the game picks pieces and test better ways to play while a solver ran on my phone.

On December 27, 2026, the same game had been running for 47 days on an unrooted Pixel. The [phone screenshot](docs/media/days/1227.png) shows **615,413,473,617,916 points**. The computer read the screen, sent drags over USB and reopened Classic to reset a difficulty timer and protect the combo.

[Watch Game 51](https://captain-skippy.github.io/blockblast-solver/) · [Run the code](https://captain-skippy.github.io/blockblast-solver/#code) · [Check the evidence](RESULTS.md)

![Game 51 grew to 615.41 trillion points in 47 days. My best by hand was 1.2 million.](media/record-progression.png)

### What you can use

Give the solver a screenshot or a text board. It returns the order and position for each piece, including any lines cleared. The trained weights are included.

- **Browser** · Drag through a screenshot from each day, [check 23,898 moves between two screenshots](https://captain-skippy.github.io/blockblast-solver/check.html) or watch five highlights at their recorded pace.
- **Python and C** · Get moves as JSON, compare planners, or replay a recorded position. Try the included example below.
- **Android automation** · The [reference controller](autoplay/README.md) was calibrated on one 1080 × 2400 Pixel. Other phones may require new screen coordinates, timing and recognition settings.

### Watch a replay

The homepage cycles through five short [highlights](docs/data/moments.json) at the recorded pace. Choose a clip to loop it, switch to 0.2× or step through its recorded placements. Open the [December 24 phone screenshot](https://captain-skippy.github.io/blockblast-solver/#score) and choose **Watch the next 54 moves** to follow the placements from that board. The replay uses the logged moves and timing. The opening colors match the screenshot and later colors are illustrative.

An optional [read-only adapter](tools/mirror.py) takes a Game 51 controller log path and prints a filtered JSON snapshot. It reads only the last MiB. It sends no commands to a phone. To enable the homepage’s **Watch live** button in a private deployment, serve this output from an uncached same-origin HTTPS endpoint and set the replay canvas’s `data-feed` attribute to that relative URL. Keep the log outside the web root. The static distribution has no connection to a phone.

With the feed enabled, the headline and chart update together every 15 seconds. Dragging to an earlier date keeps that day selected. The graph follows the phone again when you select **Now**.

The private preview can also display a recent, masked screenshot. The image caption gives its actual capture time. The screenshot can be older than the latest score. Setting `data-screen` to a same-origin path enables the image request while the latest point is visible. The endpoint must return a 1080 × 2400 PNG, `X-Screen-Time` in Unix seconds and `X-Screen-Score` from that image. Keep the capture service private and reject any screen you cannot verify as gameplay.

The live view buffers about seven seconds of completed trays. It pairs the most recent successful on-screen score reading with a count of trays completed in the last minute. It shows a pause when moves stop and marks failed requests as disconnected. Colors are illustrative.

### The last decision of Game 50

The old planner left 45 squares occupied. The next three pieces were impossible to place together. Replaying the decision with the new solver leaves 37 squares occupied and **16 ways to play those same three pieces**. The game might have dealt different pieces on a different board. You can [check the two boards](docs/data/game50.json) or run [the independent count](tests/test_game50.py).

[Step through the recorded moves](https://captain-skippy.github.io/blockblast-solver/#position) · [Phone screenshot](docs/media/game51-524T.png) · Screenshot edges are masked for privacy. Independent project, unaffiliated with Hungry Studio.

## Try it locally (CLI)

On Linux or macOS, use Python 3.10+, Make and a C compiler. Linux defaults to GCC with OpenMP. Use `make OPENMP=` for a compiler without OpenMP.

```sh
git clone https://github.com/Captain-Skippy/blockblast-solver
cd blockblast-solver
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
make                                   # builds blockblast/_engine.so (also built on first run)

python3 -m blockblast examples/board.txt --json
python3 -m blockblast tests/screens/red.png
python3 -m blockblast docs/media/game51-524T.png --hard --combo 3307450
```

On NixOS, the [development shell](shell.nix) supplies Python and its native libraries together. From the repository root, run `nix-shell --pure --run "make test"` to check the build. Use `nix-shell` to try the examples without a separate virtual environment.

The last command reads the December 24 screenshot. On the phone, the four-square bar and the L filled column six. Clearing that column made room for the five-square bar. The late-game search has a time budget, so a fresh solve can differ from the [logged play](docs/data/replay.json).

The output for the [example board](examples/board.txt) includes each placement.

```
1. Piece A (3x2): top-left corner at row 7, column 1
   # # # . . . . .
   # # # . . . . .
   # # # . . . . .
   . . . . # . . .
   . . . # # # # #
   . . . # # . . .
   A A A . . . . .
   A A A . . . . .
...
3. Piece C (3x3): top-left corner at row 4, column 1, clears 4 lines
```

For your own board, take a portrait screenshot of Classic with all three pieces visible. Wait for banners and line clears to finish. Check the detected squares and shapes before using the result.

No screenshot? Type the board as 8 rows of `#` and `.` followed by the pieces (see [examples/board.txt](examples/board.txt)).

| Option | What it does |
|---|---|
| `--hard` | Use the Game 51 late-game planner (C2 weights + 1-deal & 2-deal survival vetoes) |
| `--combo N` | Your current combo streak, if you want the plan to protect it |
| `--pieces 13,9,7` | Override the tray with piece ids (`--list-pieces` lists all shapes) |
| `--json` | Machine-readable output |

## How the engine plays

Most of the score comes from the **combo**. A clear during a streak pays roughly `20 × combo × line_bonus × multiplier`, and several moves without a clear can break the streak. When clears come at a steady pace, the score grows roughly with the **square** of the number of moves. The engine can keep nearly complete rows and columns in reserve and finish them one placement at a time. On this version the controller could also reopen Classic to protect the streak. It did so [before move six of the replay](https://captain-skippy.github.io/blockblast-solver/#position/2).

The [C engine](engine/blockblast.c) evaluates a tray in three stages.

1. **Exact tray enumeration.** Exhaustively searches every legal order and board placement of the 1–3 tray pieces under the exact line-clear and combo rules (runtime varies with board and hardware).
2. **Temporal-difference n-tuple evaluation.** Scores every end board with a ~273k-weight lookup network over rows, columns, adjacent row pairs, and 3×3 windows (`blockblast/data/friendly.json.gz` for normal play, `hard.json.gz` retrained `C2` weights for the hostile late game).
3. **1-deal & 2-deal survival vetoes (`--hard`).** On this phone the deals became harder near 94% of the existing best score. The planner checks promising boards against models of how pieces are dealt. It can override its first choice if another board has a lower estimated chance of an impossible next tray. For some boards it also samples one deal further. A zero estimate only describes the cases checked.

The [Python interface](blockblast/engine.py) calls the C library through `ctypes`.

```python
from blockblast import Solver

s = Solver('hard')
board = 0                                # empty board
plan = s.solve(board, [13, 9, 7])         # board: 64-bit int, bit 8*row + col
for m in plan.moves:
    print(m.piece, m.x, m.y)
print(s.last_veto())                      # risk_planner, risk_final, safe_boards
```

## The experiment

The [results](RESULTS.md) include the score readings, recorded moves and planner changes. The [chart and video scripts](media/README.md) use the same logs as the website.

## Check the release

Run `make test` for the solver, screenshot reader, Game 50 count and all 54 recorded placements. For the full offline suite including the controller, install pytest and run `python3 -m pytest -q`.

The site ships the WebAssembly build. To rebuild it with Emscripten, run `make wasm`. For a standalone offline copy run `python3 tools/standalone.py /tmp/blockblast.html`. With the [optional browser setup](media/README.md), run `node tests/browser.cjs /tmp/blockblast.html` to test the site with networking disabled.

## Android controller

[autoplay/](autoplay/) contains the reference controller used to play on an unrooted Android phone (watching screen frames over `scrcpy` and injecting drags through a small `/data/local/tmp` touch helper, without root or edits to the game's save).

Start with `python3 autoplay/run.py --print` for a dry run. Read the [setup instructions](autoplay/README.md) before trying it on a device. The phone-specific calibration is experimental.

## License

The project’s original code is under the [MIT license](LICENSE). Game screenshots document the experiment and are excluded from that license. Bundled Geist and Geist Mono web fonts in `docs/fonts/` are under the SIL Open Font License 1.1.
