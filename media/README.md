# Recreate the visuals

The homepage and share image show Game 51 from November 10 to December 27. The older score animation ends on December 24.

### Chart

From the repository root, in a Python environment with Pillow, fonttools and brotli installed, run `python3 media/make_chart.py`. It writes the same PNG here and in the website’s media folder.

### Score data

The [daily timeline](../docs/data/days.json) links 48 Eastern dates to [phone screenshots](../docs/media/days/). Each entry contains the month and day, capture time in Unix seconds and the score beside the crown. On November 10 and 11 the crown still showed the previous record. Those entries use an estimate from the move log and leave the screen score null. The chart uses a linear score scale.

The December 24 replay uses [games.json](../docs/data/games.json) and [live.json](../docs/data/live.json), frozen at the time of that screenshot. The history lists each game’s number, start time, final score in billions and samples of time and score. The daily rows contain dates, scores, trays, combos and a partial-day flag.

The research period spans September 11 through December 3, including pauses. The project records show 251 delegated assignments plus 91 others from the October archive. The count excludes work on the website. It includes interrupted assignments and retries with their own task IDs. The site rounds this down to over 300 tasks. It does not publish agent conversations or individual task records.

Keep the raw controller log outside the website. Run `python3 -m unittest discover -s tests -p test_release.py` to check the public data fields and screenshot masks before sharing an updated build.

### Phone captures

The [billion-point clear](../docs/media/days/billion.png) is a phone screenshot from December 17. The [time-lapse](../docs/media/days.mp4) advances by one date per screen. The narrow strips at the top and bottom are masked for privacy.

### Replays from the move log

The 14-second clip shows two [Game 51 highlights](../docs/data/moments.json) at their logged pace. On December 3 the solver took a board with 41 occupied squares to zero in nine placements. On November 11 it cleared 13 lines in nine placements. The score chart ends at the December 24 reading. All three dates are Eastern.

Each tray contains three `downMs` and `dragMs` values in play order. The first measures the offset from the first drag request in the clip, rounded to the nearest millisecond. The second gives the duration measured by the gesture helper. The two timers run from the first drag request to the end of the ninth gesture. Short holds separate the excerpts.

The film and website share [one renderer](../docs/replay.js). Both reconstruct boards and moves from the log. The motion between endpoints, the clear effect and the colors are illustrative. The longer [December 24 replay](../docs/data/replay.json) starts with the board and colors in [the phone screenshot](../docs/media/game51-524T.png).

Use Node.js 20 or newer, FFmpeg with libx264 and a Chromium browser. The video and browser test share this optional Playwright setup. Run these commands in the repository root. If you have Chromium, you can set `CHROME_BIN` to its path and skip the browser install.

```sh
npm install --no-save --no-package-lock playwright-core
npx playwright-core install chromium
node media/render.cjs | ffmpeg -v error -f image2pipe -framerate 60 -i - \
  -vf 'scale=out_color_matrix=bt709,format=yuv420p' -colorspace bt709 \
  -c:v libx264 -preset veryfast -crf 16 -g 120 -threads 2 \
  -profile:v high -level:v 4.2 -movflags +faststart -an -n Game-51.mp4
```

The result is a silent 14-second, 1080 × 1350 MP4 at 60 fps. All fonts, measurements and piece shapes come from the repository.

For the uninterrupted 54-move version, run the same pipeline with `node media/render.cjs --full` and change the output to `Game-51-1x.mp4`. It runs for 32 seconds at 1× with the original menu gap and a short hold at either end. Its score label marks the starting score.

### Website

After changing the website, rebuild the offline HTML and check it in a browser.

```sh
python3 tools/standalone.py /tmp/blockblast.html
node tests/browser.cjs /tmp/blockblast.html
```

The test opens all five highlights and all 18 December 24 trays, steps through the boards, checks the menu visit, solves locally, imports the three example screenshots and checks the score milestones, playback from the phone screenshot and links to the code.
