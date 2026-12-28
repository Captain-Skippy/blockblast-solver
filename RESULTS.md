# Game 51 on the phone

The [December 27 screenshot](docs/media/days/1227.png) reads **615,413,473,617,916** beside the crown. The game started November 10. The [daily timeline](docs/data/days.json) includes one screen from each of 48 calendar dates. On November 10 and 11 the crown still showed the previous record, so the chart marks those two scores as estimates from the log.

## Checking four hours of play

The last board in this replay is the one in [my original post on X](https://x.com/cj_horning/status/2136709113262620964).

Compare the phone at [11:25 PM on December 23](docs/media/start-520.png) and [3:26 AM on December 24](docs/media/game51-524T.png), Eastern time. The [browser check](https://captain-skippy.github.io/blockblast-solver/check.html) reads the occupied squares from both images. It applies 23,898 recorded placements, clears completed rows and columns simultaneously and compares the board with the log at the start of each of 7,966 deals. It finishes with 14,008 lines cleared and all 64 squares matching the second image.

Try moving a piece to see where the boards diverge. The [Python test](tests/test_release.py) also checks the sequence independently. These checks establish that the moves connect the two boards. They cannot authenticate the screenshots, verify the points awarded or account for the rest of the run.

## Why the previous game mattered

On November 10 the phone lost a game worth about 5.16 trillion points. The last three pieces were a five-square bar, an L and a 3×3 square. By the time they appeared, the game was already lost.

### One decision earlier

On tray 4,541 of the final controller session, the planner had a choice. It placed three pieces without clearing a line, leaving 45 of 64 squares occupied. A different arrangement would have cleared a row, leaving 37 squares occupied. We kept the next three pieces fixed and counted every possible order and position, clearing completed rows and columns after each placement.

| Board after tray 4,541 | Most pieces that fit | Complete sequences |
|---|---:|---:|
| Recorded Game 50 | 2 of 3 | 0 |
| New solver replay | 3 of 3 | 16 |

The dealer can react to the board. This comparison shows how much room one decision bought against a known deal. We cannot know what the phone would actually have dealt next.

To reproduce this, run `make test` from the repository root. [The test](tests/test_game50.py) plays back the recorded moves, asks the current solver to choose from the same position, then counts the next tray independently of the engine. [The fixture](docs/data/game50.json) includes the board, combo state, piece IDs and original moves. Its score is the controller’s internal total before Game 50’s 3.94× multiplier. The interactive solver starts with simpler state and can show a different risk estimate.

## Why a long game scores so much

Every line clear increases a combo. Several placements without a clear can break it. The longer a streak lasts, the more the next clear pays. With a fairly steady frequency of clears, the score grows roughly as the square of the number of moves. Leaving a line almost complete can be more valuable than cashing it in right away.

![Game 51 on December 9 with a score of 230,436,344,305,976 and a single clear worth 935,378,282](media/game51-230T.png)

## The timeline

The pilot preceded the 51 numbered games. These milestones use scores shown by the phone. The chart interpolates between logged observations and uses estimates where the full score was unavailable.

| Date | Game | Screen score | Notes |
|---|---:|---:|---|
| Oct 10 | Pilot | 11,779,929 | Pilot run of the USB autoplayer (19 min) |
| Oct 10 | 9 | 90,998,600 | ~1.5 hours |
| Oct 14 | 32 | 27,223,895,917 | Exact tray search + TD n-tuple network (`r15`) |
| Oct 15 | 33 | 102,079,498,276 | Android closed the app under memory pressure after about 14 hours |
| Oct 16 | 35 | 131,712,704,961 | Automated app restarts (~20 h) |
| Oct 17 | 36 | 294,248,627,442 | ~25 h |
| Oct 19 | 38 | 706,244,416,526 | ~39 h |
| Oct 20 | 40 | 775,698,941,349 | ~27.5 h |
| Oct 22 | 42 | 1,188,664,895,563 | First trillion (~44 h, 21 h in hard mode) |
| Oct 24 | 43 | 1,644,447,686,340 | ~48 h |
| Oct 28 | 44 | 4,574,721,062,912 | ~106 h (~74 h in hard mode) |
| Oct 31 | 46 | 4,781,932,906,319 | ~73 hours with revised restart timing |
| Nov 5 | 48 | 5,150,561,916,292 | First score over five trillion in the timeline |
| Nov 7 | 49 | 5,325,546,920,063 | Retrained `C2` weights |
| Dec 9 | 51 | 230,436,344,305,976 | Mid-game screenshot above |
| Dec 17 | 51 | 364,622,179,417,630 | [Phone screenshot](docs/media/game51-364T.png) |
| Dec 24 | 51 | 524,512,616,958,111 | [Phone screenshot](docs/media/game51-524T.png) |
| Dec 27 | 51 | 615,413,473,617,916 | [Phone screenshot](docs/media/days/1227.png) |

At 3:26 AM Eastern on December 24, the score beside the crown matched the saved screen reading. The [replay](docs/data/replay.json) starts on that board and follows the next 54 placements. The [snapshot](docs/data/live.json) shows a combo of **3,307,450** and **1,777,701** late-game trays. My personal best playing by hand was **1.2 million**. Intermediate chart points use estimates from the log.

![The score in Game 51 from November 10 to December 27 on a linear scale, reaching 615.41 trillion.](media/record-progression.png)

## Game 51 highlights

The [highlight data](docs/data/moments.json) includes the starting grid, tray, moves and relative gesture times for each excerpt. These are selected bursts, not sustained rates. The 3.8-second December 3 sequence begins with 41 occupied squares. After eight moves 34 remain. The final five-square piece completes three rows and three columns at once, clearing all 39 squares. The November 11 sequence clears six lines twice with a single line in between.

## Between the fifth and sixth moves on December 24

The screenshot was taken before a planned app restart. After the game resumed, the controller played the first tray of the December 24 replay. The second tray had no clears. Just before the sixth placement, the controller returned to the menu and reopened Classic. This reset the count of moves since a clear while preserving the board and combo. It finished that tray with the same 3,307,451 combo it started with.

The second entry in [the replay](docs/data/replay.json) marks that visit with `menuBeforeMoves: [3]`. These are one-based move numbers within the tray. The [replay test](tests/test_release.py) checks the boards and combo totals with this step included. A fresh browser solve plans placements only.

## Why the planner changed

The [controller](autoplay/run.py) periodically reopened Classic to reset the session timer while keeping the board, combo and score.

Near 94% of the previous best, the harder deals persisted across menu visits. In Games 48–50 the final losing deal followed a decision where another board had lower modeled risk. The planner had been willing to accept that risk for a small increase in its evaluation.

On November 11 we added a separate survival check. The engine scores possible endings to the current tray, then checks promising candidates against models of the next deal. It can change its choice if another board avoids a trap. For some positions it also samples the next deal and searches the best replies to look for trouble two trays out. Zero observed failures in a model does not guarantee safety on the phone.

Game 51 reached the harder phase on November 12 with those checks active. One unusually long run cannot establish a lifetime failure rate or isolate how much each change helped.

## Keeping one game going

A computer watches screen frames over USB and sends touch gestures. The controller checks where pieces landed and can pause when it cannot recognize the state. It periodically restarts the app and checks that the game survived. A single game spans many app sessions.

We saw play slow as the app’s SQLite history grew. On this phone, near a 2 MiB row size, a restart could leave the history nearly empty while the board, score and combo survived. Throughput then recovered. This behavior depends on the app and Android version.

The phone was unrooted. The controller made no direct changes to the game save, score or random number generator. We studied the game’s behavior and implementation to model its dealer. The reference setup is specific to one phone, with network access for the game disabled. Results can vary by version and device.

This is an independent project with no affiliation with Hungry Studio.
