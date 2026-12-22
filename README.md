# vmvideo

**One Linux microVM per pixel, per frame.** Every guest gets three YUV samples, runs a few lines of Python, and prints one RGB color. Play back the result with the original audio or pause on any pixel to inspect its session and timings.

The [Ninajirachi edit](#the-ninajirachi-edit) used 100 × 72 pixels across 160 frames. That's **1,152,000 launches** for about 14 seconds of playback.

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

The default takes one second at 4 fps with 16 pixels on the longer side. A 16:9 source gives 16 × 9 × 4 = 576 launches. Planning reads local media and never calls Burst. URL inputs still download during planning.

## Capture and play

Live capture uses your [Vers Burst](https://burst.vers.sh) account and can incur charges. Check the launch count first. Supply `VERS_API_KEY` through your environment. In Bash or Zsh, the following reads it without echoing it or putting it in shell history.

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
| `grid.mp4` | The pixel grid alone |
| `replay.html` | Self-contained interactive replay |
| `capture/` | Reference clip, YUV frames and compressed per-frame records |

Keep the capture directory to resume. Passing a completed output folder rebuilds all four exports offline without credentials. An interrupted run resumes at the first incomplete frame with fresh session IDs. Partially completed work on that frame may have been billed.

```sh
uv run vmvideo output --plan
uv run vmvideo output
```

## Choose a clip

```sh
uv run vmvideo input.mp4 --start 0:42 --duration 3 --size 48 --fps 8 --plan
```

- `--size` sets the longer side of the grid. The shorter side follows the display aspect ratio.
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

This is a large job. At the default rate, a fresh capture would take at least 16 hours. The original run used a worker close to the VM hosts. This release sends the same guest program over HTTPS from your machine.

## What the VMs do

FFmpeg crops and downsamples the clip to limited-range BT.709 YUV 4:4:4. Each pixel gets a new ephemeral [guest program](src/vmvideo/pixels.py), even when its color is identical to a neighbor. Each guest receives a session label and three sample values. The source video and audio stay on the rendering machine.

The client checks the session label, activation epoch, ephemeral mode, exit status, backend and timings. It independently checks every RGB result against the input planes before saving the frame. A failed POST is never retried automatically. The [player](src/vmvideo/player.html) draws its grid from the returned RGB values. The soundtrack, reference view, labels and encoding are local.

The API key is read at runtime and removed from the environment before starting subprocesses. Review exports before sharing. The replay embeds the reference clip, audio, labels, session IDs, backend identifiers and timing data. Keep local media, cookies, credentials and captures out of Git.

## Tests

```sh
uv run python -m unittest discover -s tests -v
```

The tests execute the guest arithmetic locally and simulate the Burst HTTP responses. They require no account and launch no VMs.
