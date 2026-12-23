"""Make a color microVM video from a file or URL, or reopen a saved capture directory."""

import argparse
import base64
import fcntl
import gzip
import json
import math
import os
import re
import shutil
import struct
import subprocess as sp
import sys
import tempfile
from contextlib import closing
from fractions import Fraction
from pathlib import Path

import httpx
import numpy as np
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from .pixels import MARK, capture, plan, read_clip

ROOT = Path(__file__).resolve().parent
MOVIES = Path.home() / "Movies/Vers-Matrix"
BT709 = ["-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709"]
# RGB, host, summon/execution/teardown/round-trip microseconds, row-major cell.
PIXEL = struct.Struct("<3sB4IH")


def seconds(text):
    parts = text.split(":")
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts[:-1]):
        raise ValueError("expected seconds or HH:MM:SS")
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", parts[-1]):
        raise ValueError("expected a nonnegative time")
    if len(parts) > 1 and (
        float(parts[-1]) >= 60 or any(int(p) >= 60 for p in parts[1:-1])
    ):
        raise ValueError("invalid clock time")
    n = float(parts[-1]) + sum(
        int(p) * 60**i for i, p in enumerate(reversed(parts[:-1]), 1)
    )
    if not math.isfinite(n) or n < 0:
        raise ValueError("invalid time")
    return n


def download(url, folder, browser):
    opts = ["--cookies-from-browser", browser] if browser else []
    result = sp.check_output(
        [
            "yt-dlp",
            "--ignore-config",
            "--no-playlist",
            "--no-simulate",
            "--print",
            "after_move:%(.{filepath,title,artist,uploader})j",
            "-o",
            str(folder / "download.%(ext)s"),
            *opts,
            "--",
            url,
        ],
        text=True,
    )
    info = json.loads(result)
    return Path(info["filepath"]), info


def media_info(source):
    opts = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json"]
    return json.loads(sp.check_output([*opts, source]))


def probe(source, crop):
    info = media_info(source)
    video = next(
        (
            s
            for s in info["streams"]
            if s["codec_type"] == "video"
            and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if not video:
        raise ValueError("this file has no video stream")
    sar = video.get("sample_aspect_ratio", "1:1")
    rotated = any(d.get("rotation", 0) % 180 for d in video.get("side_data_list", []))
    w, h = video["width"], video["height"]
    if rotated:
        w, h = h, w
    if crop:
        width, height, x, y = crop
        if x + width > w or y + height > h:
            raise ValueError("crop lies outside the source video")
        w, h = width, height
    aspect = Fraction(w, h)
    if sar not in ("N/A", "0:1"):
        ratio = Fraction(sar.replace(":", "/"))
        aspect *= 1 / ratio if rotated else ratio
    tags = {k.lower(): v for k, v in info["format"].get("tags", {}).items()}
    return video["index"], aspect, tags


def crop_box(text):
    width, height, x, y = map(int, text.split(":"))
    if min(width, height) <= 0 or min(x, y) < 0:
        raise ValueError("invalid crop")
    return width, height, x, y


def grid(size, aspect):
    return (
        (size, max(1, round(size / aspect)))
        if aspect >= 1
        else (max(1, round(size * aspect)), size)
    )


def prepare(args, folder):
    with tempfile.TemporaryDirectory() as tmp:
        metadata = {}
        if args.source.startswith(("https://", "http://")):
            source, metadata = download(
                args.source, Path(tmp), args.cookies_from_browser
            )
        else:
            source = Path(args.source).expanduser().resolve(strict=True)
        stream, aspect, tags = probe(source, args.crop)
        title = args.title or metadata.get("title") or tags.get("title") or source.stem
        artist = (
            args.artist
            or metadata.get("artist")
            or tags.get("artist")
            or metadata.get("uploader")
        )
        w, h = grid(args.size, aspect)
        crop = (
            ("crop=" + ":".join(map(str, args.crop)) + ":exact=1,") if args.crop else ""
        )
        # The reference track is the playback clock. Keep the soundtrack going
        # under the ending, but never sample the extra video as input pixels.
        count = round(args.duration * args.fps)
        logo_frames = round(Fraction(13, 5) * args.fps)
        filters = (
            f"[0:{stream}]{crop}fps={args.fps}:start_time=0,trim=end_frame={count},split[p][v];"
            f"[p]scale={w}:{h}:flags=area:out_color_matrix=bt709:out_range=tv,"
            "setsar=1,format=yuv444p[planes];"
            f"[v]scale={max(2, round(360 * w / args.size) * 2)}:{max(2, round(360 * h / args.size) * 2)}:"
            "flags=lanczos:out_color_matrix=bt709:out_range=tv,setsar=1,format=yuv420p,"
            f"tpad=stop={logo_frames}:stop_mode=add[view]"
        )
        inputs = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-ss",
            str(args.start),
            "-t",
            str(float((count + logo_frames) / args.fps)),
            "-i",
            source,
        ]
        pixels = ["-map", "[planes]", "-color_range", "tv", folder / "frames.y4m"]
        preview = ["-map", "[view]", "-map", "0:a:0?", "-map_metadata", "-1"]
        audio = [
            "-af",
            "aresample=48000:async=1:first_pts=0,apad",
            "-shortest",
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-ac",
            "2",
        ]
        video = ["-c:v", "libx264", "-crf", "16", "-g", "12"]
        sp.run(
            [
                *inputs,
                "-filter_complex",
                filters,
                *pixels,
                *preview,
                *audio,
                *video,
                *BT709,
                folder / "source.mp4",
            ],
            check=True,
        )
    media = media_info(folder / "source.mp4")
    if not media["streams"] or media["streams"][0]["codec_type"] != "video":
        raise ValueError("no video at the selected time")
    summary = {
        "title": title,
        "count": int(media["streams"][0]["nb_frames"]) - logo_frames,
        "logo_frames": logo_frames,
        "changed_pixels": args.changed_pixels,
        "artist": artist or f"{float(args.fps):g} fps  ·  RGB",
        "audio": any(s["codec_type"] == "audio" for s in media["streams"]),
    }
    (folder / "clip.json").write_text(json.dumps(summary))
    return title


def live_frames(frames, first, workers, rate, key):
    if not any(len(f.cells) for f in frames[first:]):
        yield from capture(None, frames, first, workers, rate)
        return
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("set VERS_API_KEY in your environment to launch VMs")
    with httpx.Client(
        base_url="https://burst.vers.sh",
        headers={"Authorization": f"Bearer {key}"},
        timeout=30,
        trust_env=False,
        follow_redirects=False,
    ) as client:
        yield from capture(client, frames, first, workers, rate)


def data_uri(path, mime):
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def pack(frame, index, planned, hosts):
    """Bind each stored color to its frame, coordinate and guest receipt."""
    n = len(planned.cells)
    if (
        frame["frame"] != index
        or len(frame["pixels"]) != n
        or not re.fullmatch(f"{planned.kind}-[0-9a-f]+", frame["run"])
        or not math.isfinite(frame["work_ms"])
        or (frame["work_ms"] <= 0 if n else frame["work_ms"] != 0)
    ):
        raise ValueError(f"invalid capture frame {index}")
    if not n:
        return b""
    expected = planned.colors()
    records = bytearray()
    for cell, p in zip(planned.cells, frame["pixels"], strict=True):
        token = f"{frame['run']}-{index}-{cell}"
        rgb = bytes.fromhex(p["rgb"])
        times = [p[k] for k in ("summon_us", "exec_us", "vanish_us", "latency_us")]
        if (
            p["session_id"] != token
            or rgb != bytes(expected[cell])
            or not isinstance(p["backend_id"], str)
            or not p["backend_id"]
            or any(type(t) is not int or not 0 < t <= 0xFFFFFFFF for t in times)
        ):
            raise ValueError(f"bad {planned.kind.upper()} launch {token}")
        host = hosts.setdefault(p["backend_id"], len(hosts))
        if host > 255:
            raise ValueError("a replay can contain at most 256 distinct backends")
        returned_cell = int(p["session_id"].rsplit("-", 1)[1])
        records.extend(PIXEL.pack(rgb, host, *times, returned_cell))
    return records


def saved_count(folder, count):
    files = sorted(folder.glob("*.json.gz"))
    if len(files) > count or any(
        f.name != f"{index:06d}.json.gz" for index, f in enumerate(files)
    ):
        raise ValueError(
            "capture must contain a consecutive sequence of frames starting at 0"
        )
    return len(files)


def collect(folder, frames, first, stream):
    packed = bytearray()
    hosts, summary = {}, []
    # Check every saved frame before the first new request.
    with closing(stream):
        for i, planned in enumerate(frames):
            file = folder / f"{i:06d}.json.gz"
            if i < first:
                frame = json.loads(gzip.decompress(file.read_bytes()))
            else:
                frame = next(stream, None)
                if frame is None:
                    raise ValueError(f"missing frame {i}")
            packed.extend(pack(frame, i, planned, hosts))
            summary.append(
                {
                    "run": frame["run"],
                    "work": frame["work_ms"],
                    "end": len(packed) // PIXEL.size,
                }
            )
            if i >= first:
                tmp = file.with_suffix(".part")
                line = json.dumps(frame, separators=(",", ":")).encode()
                tmp.write_bytes(gzip.compress(line, compresslevel=1))
                tmp.replace(file)
                print(
                    f"Frame {i + 1}/{len(frames)}   {len(packed) // PIXEL.size:,} verified launches",
                    flush=True,
                )
        if next(stream, None) is not None:
            raise ValueError("unexpected extra capture frames")
    total = len(packed) // PIXEL.size
    elapsed = sum(f["work"] for f in summary)
    times = (
        np.ndarray(total, dtype="<u4", buffer=packed, offset=4, strides=(PIXEL.size,))
        if total
        else None
    )
    return {
        "hosts": list(hosts),
        "frames": summary,
        "total": total,
        "elapsed": elapsed,
        "median": float(np.median(times)) if total else None,
        "rate": total * 1000 / elapsed if total else 0,
        "receipts": base64.b64encode(gzip.compress(packed, 2, mtime=0)).decode(),
    }


def audio_graph(path, count):
    pcm = ["-vn", "-ac", "1", "-ar", "24000", "-f", "f32le", "-"]
    samples = sp.check_output(["ffmpeg", "-v", "error", "-i", path, *pcm])
    mono = np.frombuffer(samples, "<f4")
    peaks = np.array(
        [np.max(abs(part), initial=0) for part in np.array_split(mono, 288)]
    )
    wave = np.rint(100 * (peaks / max(peaks.max(), 1e-6)) ** 2.5).astype(int).tolist()
    bins = np.geomspace(9, 1800, 29).round().astype(int)
    bands = []
    for section in np.array_split(mono, count):
        fft = abs(np.fft.rfft(np.hanning(len(section)) * section, 4096))
        bands.append(np.log1p(np.maximum.reduceat(fft, bins)[:-1]))
    power = np.asarray(bands)
    return wave, np.rint(100 * power / (power.max(axis=0) + 0.001)).astype(int).tolist()


def replay(folder, clip, w, h, fps, frames, first, stream):
    video = folder / "source.mp4"
    count = len(frames)
    wave, spectrum = audio_graph(video, count) if clip["audio"] else ([], [])
    film = {
        **clip,
        "width": w,
        "height": h,
        "logo": {"start": clip["count"], "width": len(MARK[0]), "height": len(MARK)},
        "fps": float(fps),
        "count": count,
        "wave": wave,
        "spectrum": spectrum,
        **collect(folder, frames, first, stream),
    }
    template = (ROOT / "player.html").read_text()
    return (
        template.replace("VERS_BADGE", data_uri(ROOT / "vers.svg", "image/svg+xml"))
        .replace("VIDEO_TRACK", data_uri(video, "video/mp4"))
        .replace(
            "FILM_DATA",
            json.dumps(film, allow_nan=False, separators=(",", ":")).replace(
                "<", r"\u003c"
            ),
        )
    )


def wall_rect(page):
    box = page.locator("#wall").bounding_box()
    return tuple(2 * round(box[k] / 2) for k in ("width", "height", "x", "y"))


def grid_filter(page, fps, count):
    """Crop the same guest canvas for both shots, keeping the grid's aspect ratio."""
    width, height, x, y = wall_rect(page)
    video = f"crop={width}:{height}:{x}:{y}"
    cut = page.evaluate("logo.start")
    if cut == count:
        return video
    page.evaluate("render(logo.start,logo.start/fps)")
    w, h, left, top = wall_rect(page)
    return (
        f"split[body][mark];[body]trim=end_frame={cut},{video}[v];"
        f"[mark]trim=start_frame={cut},setpts=PTS-STARTPTS,crop={w}:{h}:{left}:{top},"
        f"scale={round(width * 0.8)}:{round(height * 0.8)}:force_original_aspect_ratio=decrease:flags=neighbor,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x08090b,setsar=1[l];"
        f"[v][l]concat=n=2:v=1:a=0,setpts=N/(({fps})*TB)"
    )


def encoder(folder, dest, fps, grid_view):
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-framerate", str(fps)]
    cmd += ["-f", "image2pipe", "-c:v", "png", "-i", "pipe:0", "-i"] + [
        folder / "source.mp4"
    ]
    encode = [
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-threads",
        "6",
        "-pix_fmt",
        "yuv420p",
    ]
    for name, vf, quality in [
        ("matrix-4k", "scale=iw:ih", 15),
        ("matrix", "scale=1920:1080:flags=lanczos", 17),
        ("grid", f"{grid_view},scale=iw:ih", 15),
    ]:
        cmd += ["-map", "0:v", "-map", "1:a?", "-vf"] + [
            vf + ":out_color_matrix=bt709:out_range=tv"
        ]
        cmd += [
            *encode,
            "-crf",
            str(quality),
            *BT709,
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            dest / f"{name}.mp4",
        ]
    return cmd


def export(browser, folder, dest, fps, count):
    page = browser.new_page(viewport={"width": 3840, "height": 2160}, offline=True)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto((dest / "replay.html").as_uri())
    page.evaluate("ready")
    page.add_style_tag(content="#play,#hint{display:none}")
    cmd = encoder(folder, dest, fps, grid_filter(page, fps, count))
    with sp.Popen(cmd, stdin=sp.PIPE) as proc:
        with proc.stdin:
            for i in range(count):
                page.evaluate("i=>present(i)", i)
                if errors:
                    raise RuntimeError(errors[0])
                proc.stdin.write(page.screenshot())
                if (i + 1) % 10 == 0 or i + 1 == count:
                    print(f"Export {i + 1}/{count}", flush=True)
        if proc.wait():
            raise RuntimeError("video encoding failed")


def process(folder, args, key):
    with (folder / "clip.json").open() as manifest:
        try:
            fcntl.flock(manifest, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                "This capture is already open in another vmvideo process"
            ) from exc
        run_project(folder, json.load(manifest), args, key)


def run_project(folder, clip, args, key):
    with (folder / "frames.y4m").open("rb") as f:
        w, h, fps, source = read_clip(f)
    output = folder.parent
    if len(source) != clip["count"]:
        raise ValueError("mismatched reference and matrix frame counts")
    changed = clip.get("changed_pixels", False)
    if args.changed_pixels and not changed:
        raise ValueError(
            "this capture uses every pixel. Start a new capture to change modes"
        )
    frames = plan(source, changed, clip.get("logo_frames", 0))
    count = len(frames)
    saved = saved_count(folder, count)
    launches = [len(f.cells) for f in frames]
    logo = sum(launches[len(source) :])
    total = sum(launches)
    mode = "changed pixels" if changed else "every pixel"
    print(
        f"{clip['title']} · {w} × {h} · {len(source)} frames at {float(fps):g} fps · {mode}\n"
        f"{total - logo:,} video + {logo} logo = {total:,} VMs"
    )
    if saved < count:
        remaining = sum(launches[saved:])
        print(
            f"{remaining:,} launches left · at least {remaining / args.rate:.1f}s "
            f"at {args.rate:,} VM/s, plus encoding"
        )
    if args.plan:
        return
    print(f"Output and resume directory: {output}", flush=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp, sync_playwright() as pw:
        dest = Path(tmp)
        browser = pw.chromium.launch(
            channel="chrome", headless=True, args=["--force-color-profile=srgb"]
        )
        try:
            stream = live_frames(frames, saved, args.workers, args.rate, key)
            html = replay(folder, clip, w, h, fps, frames, saved, stream)
            (dest / "replay.html").write_text(html)
            export(browser, folder, dest, fps, count)
        finally:
            browser.close()
        for item in dest.iterdir():
            item.replace(output / item.name)
    print(f"Saved {output / 'matrix.mp4'}")


def run(key):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", help="video file, quoted URL, or existing vmvideo output directory"
    )
    parser.add_argument(
        "--start", type=seconds, default=0, help="start in seconds or HH:MM:SS"
    )
    parser.add_argument(
        "--duration",
        type=seconds,
        default=1,
        help="clip length in seconds (default 1)",
    )
    parser.add_argument(
        "--size", type=int, default=16, help="pixels on the longer side (default 16)"
    )
    parser.add_argument(
        "--fps",
        type=Fraction,
        default=Fraction(4),
        help="frames per second (default 4)",
    )
    parser.add_argument(
        "--crop",
        metavar="W:H:X:Y",
        type=crop_box,
        help="crop the source before sampling",
    )
    parser.add_argument("--title")
    parser.add_argument("--artist")
    parser.add_argument(
        "--cookies-from-browser",
        metavar="BROWSER",
        help="ask yt-dlp to use your signed-in browser",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="new output directory (default under ~/Movies/Vers-Matrix)",
    )
    parser.add_argument(
        "--changed-pixels",
        action="store_true",
        help="launch only for pixels whose YUV samples changed, starting from black",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="prepare locally and estimate VM work without launching VMs",
    )
    parser.add_argument(
        "--rate", type=int, default=20, help="target launches per second (default 20)"
    )
    parser.add_argument(
        "--workers", type=int, default=8, help="maximum concurrent requests (default 8)"
    )
    args = parser.parse_args()
    if min(args.rate, args.workers) < 1:
        parser.error("workers and rate must be positive")
    if not (
        1 <= args.fps <= 60 and 2 <= args.size <= 256 and args.duration * args.fps >= 1
    ):
        parser.error("use 1–60 fps, a size of 2–256 and at least one frame")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        parser.error("install FFmpeg with ffprobe first")
    path = Path(args.source).expanduser()
    if not args.source.startswith(("https://", "http://")) and path.is_dir():
        folder = path.resolve() / "capture"
        if not (folder / "clip.json").is_file():
            parser.error(
                "expected a vmvideo output directory containing capture/clip.json"
            )
        process(folder, args, key)
        return
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        title = prepare(args, folder)
        if not args.plan:
            if args.output:
                output = args.output.expanduser().resolve()
                output.mkdir(parents=True)
            else:
                MOVIES.mkdir(parents=True, exist_ok=True)
                stem = re.sub(r"[^\w.-]+", "-", title).strip("-.")[:50] or "clip"
                output = Path(tempfile.mkdtemp(prefix=stem + "-", dir=MOVIES))
            folder = Path(shutil.copytree(folder, output / "capture"))
        process(folder, args, key)


def main():
    # Only the HTTP client needs this. Do not pass it to Chrome, FFmpeg or yt-dlp.
    key = os.environ.pop("VERS_API_KEY", None)
    try:
        run(key)
    except KeyboardInterrupt:
        sys.exit("Stopped. Pass the output directory to vmvideo to resume.")
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        EOFError,
        ZeroDivisionError,
        sp.SubprocessError,
        BrowserError,
    ) as e:
        sys.exit(f"vmvideo: {e}")
