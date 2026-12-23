# vmvideo

**One Linux microVM per pixel, per frame by default.** Each video guest gets three YUV samples, runs a few lines of Python, and prints one RGB color. Pass `--changed-pixels` to reuse unchanged pixels. Every new video ends with 63 more VMs drawing the Vers logo.

The [Ninajirachi edit](#the-ninajirachi-edit) used 100 × 72 pixels across 160 frames. That's **1,152,000 launches** for about 14 seconds of playback.

## Bad Apple!! Bench

Watch Vers, E2B, Modal, Daytona and Fly.io race through the same 20 seconds of [Bad Apple!!](https://www.youtube.com/watch?v=0n3jW9vlH70) with one fresh sandbox per changed pixel. **Vers replays a measured capture. The other four lanes are projections from recent [Rally samples](https://burst.vers.sh/rally/).**

With [uv](https://docs.astral.sh/uv/) and Git installed, run this from any directory.

```sh
uvx --from git+https://github.com/hdresearch/vmvideo bad-apple-bench --open
```

From a checkout, run `uv run bad-apple-bench --open`. The command reads two public files and writes `bad-apple-bench.html`. It launches no VMs and needs no API key, FFmpeg or Playwright browser download. Omit `--open` to generate the report on a server. Use `-o race.html` to choose a filename.

The clock stops at the Vers finish. **Full race** plays the whole timeline at 1,024×. Scrub to compare completed frames or select **Save data** to export the sample timestamps, per-frame launch counts, durations and model settings as JSON. A saved report works offline. Run the command again for a new snapshot.

### How the race works

- **Workload.** The [public replay](https://burst.vers.sh/bad-apple/) contains 361,643 changed pixels across 300 frames at 96 × 72 and 15 fps. The [reader](src/vmvideo/bench.py) checks its SHA-256 fingerprint and reconstructs each frame from RGB receipts. All five lanes display those same pixels.
- **Recorded time.** Vers took 43.409 seconds of frame work on two hosts with 56 workers near the router. This includes scheduling, guest execution, round trips and teardown. Preparation, encoding, audio and the end card are excluded.
- **Projected time.** The [Rally feed](https://burst.vers.sh/rally/fighters) exposes up to six recent samples per provider. Each sample measures time from requesting a new sandbox to receiving the first Python result. For each changed pixel the model draws a successful sample with replacement, using Python's `Random(1)` per lane. The next free worker takes the job. All 56 workers must finish before the next frame begins. Empty frames take zero projected time. A lane without a successful sample in the last ten minutes is marked unavailable.

These single-request samples come from provider APIs. The model assumes they hold at 56-way concurrency and adds no cost for contention, quotas, failed calls or cleanup. The projections do not measure sustained provider throughput. [Inspect the model](src/vmvideo/bench.py) and [the player](src/vmvideo/bench.html).

## Start with a local plan

Use macOS or Linux, [uv](https://docs.astral.sh/uv/), Python 3.11+, and FFmpeg with ffprobe and libx264. Google Chrome handles the final render. For video URLs, install yt-dlp as well.

```sh
git clone https://github.com/hdresearch/vmvideo.git
cd vmvideo
uv run vmvideo input.mp4 --plan
```

No account is needed to plan a clip. To try it without a video file, generate a small test pattern.

```sh
ffmpeg -f lavfi -i testsrc2=size=320x180:rate=12:duration=2 -c:v libx264 sample.mp4
uv run vmvideo sample.mp4 --plan
```

The default takes one second at 4 fps with 16 pixels on the longer side. A 16:9 source uses 16 × 9 × 4 = 576 video launches plus 63 for the logo, or **639 total**. Planning reads local media and never calls Burst. URL inputs still download during planning.

## Launch only for changed pixels

Compare the plans on the same clip before deciding which mode to use.

```sh
uv run vmvideo input.mp4 --duration 20 --size 96 --fps 15 --plan
uv run vmvideo input.mp4 --duration 20 --size 96 --fps 15 --changed-pixels --plan
```

With `--changed-pixels`, the grid starts black. A new VM runs whenever Y, U or V changes at that coordinate, including a change back to black. An unchanged frame costs zero launches. Identical colors at different positions each get their own VM when they change. Animation and still backgrounds tend to save the most. Noise in live footage can change almost every pixel.

The replay shows the launch count for each frame. Select a held pixel to see the original session and the frame that produced it. An untouched black pixel has no receipt.

## Capture and play

Live capture uses your [Vers Burst](https://burst.vers.sh) account and can incur charges. Check the launch count first. Include `--changed-pixels` on the capture command if you used it in your plan. In Bash or Zsh, the following reads your key without echoing it or putting it in shell history.

```sh
read -rs VERS_API_KEY
export VERS_API_KEY
uv run vmvideo sample.mp4 --output output
unset VERS_API_KEY
```

Open `output/replay.html` locally in Chrome. Press Space to play, scrub to a frame, or click a pixel to see its color, session ID, backend and timings. Arrow keys move the selection.

| Output | Contents |
| --- | --- |
| `matrix.mp4` | 1080p dashboard with the reference clip and launch counts |
| `matrix-4k.mp4` | 4K dashboard |
| `grid.mp4` | The pixel grid and logo without the dashboard |
| `replay.html` | Self-contained interactive replay |
| `capture/` | Reference clip, YUV frames and compressed per-frame records |

Keep the capture directory to resume. The directory remembers the pixel mode and ending. Passing a completed output folder rebuilds all four exports offline without credentials. Captures made before the logo was added keep their original ending. An interrupted run resumes at the first incomplete frame with fresh session IDs. Partially completed work on that frame may have been billed.

```sh
uv run vmvideo output --plan
uv run vmvideo output
```

## Choose a clip

```sh
uv run vmvideo input.mp4 --start 0:42 --duration 3 --size 48 --fps 8 --plan
```

- `--size` sets the longer side of the grid. The shorter side follows the display aspect ratio.
- `--duration` sets the source video length. The ending adds about 2.6 seconds, rounded to whole frames. Audio continues under the logo if the source has more audio, then pads with silence.
- `--crop W:H:X:Y` removes borders before sampling. `--fps` accepts fractions.
- `--title` and `--artist` override the labels in the player.
- `--workers` limits concurrent requests to 8 by default. `--rate` targets 20 launches per second by default. Choose values within your account limits. Network latency affects throughput.
- `--output` selects a new directory. The default is a new folder under `~/Movies/Vers-Matrix`.
- For URLs, pass a quoted HTTP or HTTPS link in place of a file. Only use `--cookies-from-browser` when you want yt-dlp to access that browser's signed-in session.

Run `uv run vmvideo --help` for all options. Short clips work best because the replay holds every pixel record in memory.

## The Ninajirachi edit

[The edit script](examples/ninajirachi.py) cuts three excerpts from a local 1920 × 1080 copy of the official video with 48 kHz audio. At 136 BPM, five frames per beat gives 34/3 fps. The intermediate is lossless. Supply your own source media.

```sh
uv run python examples/ninajirachi.py input.webm edit.mkv
uv run vmvideo edit.mkv --size 100 --fps 34/3 --duration 14.118 --plan
```

This is a large job. A new capture in the default mode uses 1,152,063 launches including the logo and takes at least 16 hours at the default rate. The original run used a worker close to the VM hosts. This release sends the same guest program over HTTPS from your machine.

## What the VMs do

FFmpeg crops and downsamples the clip to limited-range BT.709 YUV 4:4:4. Each requested video pixel gets a fresh ephemeral [guest program](src/vmvideo/pixels.py) with a session label and three sample values. The source video and audio stay on the rendering machine.

The ending uses a 25 × 7 bitmap. Each of 63 guests finds one occupied cell by its order in the bitmap and returns its coordinate in the session label along with its RGB value. The player assembles the gold cells in a fixed sequence and holds the completed logo. Click any gold cell to inspect its receipt. The small header badge is a static SVG.

The client checks the session label, activation epoch, ephemeral mode, exit status, backend and timings. It independently checks every RGB result against the input planes before saving the frame. A failed POST is never retried automatically. The [player](src/vmvideo/player.html) draws its grid from the returned RGB values. The soundtrack, reference view, labels and encoding are local.

The API key is read at runtime and removed from the environment before starting subprocesses. Review exports before sharing. The replay embeds the reference clip, audio, labels, session IDs, backend identifiers and timing data. Keep local media, cookies, credentials and captures out of Git.

## Tests

```sh
uv run python -m unittest discover -s tests -v
```

The tests execute the guest arithmetic locally, simulate HTTP responses and exercise the race scheduler with synthetic traces. They require no account and launch no VMs.
