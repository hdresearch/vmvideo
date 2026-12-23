"""Replay Bad Apple!! on Vers and project the same work from Rally's public timings."""

import argparse
import base64
import gzip
import hashlib
import heapq
import json
import math
import os
import random
import sys
import time
import webbrowser
from pathlib import Path

import httpx

from .pixels import PIXEL

REPLAY = "https://burst.vers.sh/bad-apple/frames.js"
RALLY = "https://burst.vers.sh/rally/fighters"
REPLAY_SHA256 = "f70e488a3b137e51e1e8fd9eb46667f8ce35c0c3dc5c2cd05cdae40f3e3353b0"
PROVIDERS = {"e2b": "E2B", "modal": "Modal", "daytona": "Daytona", "fly": "Fly.io"}
WORKERS = 56
SEED = 1
MAX_AGE_S = 600
WIDTH, HEIGHT, FPS, FRAMES = 96, 72, 15, 300
LAUNCHES = 361643


def decode_replay(payload):
    """Parse the pinned data as JSON. Never execute downloaded JavaScript."""
    if hashlib.sha256(payload).hexdigest() != REPLAY_SHA256:
        raise ValueError(
            "Bad Apple replay fingerprint changed. Check the published capture."
        )
    film = json.loads(
        payload.decode().removeprefix("const film = ").rstrip().removesuffix(";")
    )
    raw = gzip.decompress(base64.b64decode(film["receipts"], validate=True))
    if len(raw) != LAUNCHES * PIXEL.size or len(film["frames"]) != FRAMES:
        raise ValueError("incomplete Bad Apple replay")
    grid = bytearray(WIDTH * HEIGHT * 3)
    pictures = bytearray()
    counts, times = [], []
    start = 0
    for frame in film["frames"]:
        end = frame["end"]
        if not start <= end <= LAUNCHES:
            raise ValueError("invalid frame boundary")
        for rgb, *_, cell in PIXEL.iter_unpack(
            raw[start * PIXEL.size : end * PIXEL.size]
        ):
            grid[3 * cell : 3 * cell + 3] = rgb
        pictures.extend(grid)
        counts.append(end - start)
        times.append(frame["work"])
        start = end
    if start != LAUNCHES:
        raise ValueError("missing pixel receipts")
    return counts, times, pictures


def project(counts, latencies, workers=WORKERS):
    """Model work-conserving workers and a barrier after each frame."""
    if (
        workers < 1
        or not latencies
        or any(not math.isfinite(t) or t <= 0 for t in latencies)
    ):
        raise ValueError("expected workers and positive finite cold timings")
    choose = random.Random(SEED).choice
    times = []
    for jobs in counts:
        if not jobs:
            times.append(0.0)
            continue
        available = [0.0] * min(jobs, workers)
        for _ in range(jobs):
            heapq.heapreplace(available, available[0] + choose(latencies))
        times.append(round(max(available), 6))
    return times


def fresh_samples(fighter, now):
    """Copy only successful, fresh cold latencies and timestamps, never provider IDs or errors."""
    out = []
    for sample in fighter.get("samples", []):
        ms, ts = sample.get("cold_ms"), sample.get("ts")
        if (
            sample.get("ok") is True
            and sample.get("id") == fighter["id"]
            and type(ms) in (int, float)
            and type(ts) in (int, float)
            and math.isfinite(ms)
            and ms > 0
            and 0 <= now - ts <= MAX_AGE_S
        ):
            out.append({"ts": ts, "cold_ms": ms})
    return out


def race(counts, measured, rally, now):
    if not rally.get("ok") or not isinstance(rally.get("fighters"), list):
        raise ValueError("Rally did not return a sample snapshot")
    fighters = {f["id"]: f for f in rally["fighters"]}
    lanes = [{"id": "vers", "name": "Vers", "kind": "measured", "frame_ms": measured}]
    for key, name in PROVIDERS.items():
        samples = fresh_samples(fighters.get(key, {}), now)
        times = project(counts, [s["cold_ms"] for s in samples]) if samples else []
        lanes.append(
            {
                "id": key,
                "name": name,
                "kind": "projected" if times else "unavailable",
                "samples": samples,
                "frame_ms": times,
            }
        )
    for lane in lanes:
        times = lane["frame_ms"]
        lane["finish_ms"] = math.fsum(times) if times else None
    return {
        "benchmark": "bad-apple-bench/v1",
        "source": REPLAY,
        "sha256": REPLAY_SHA256,
        "rally": RALLY,
        "as_of": now,
        "max_age_s": MAX_AGE_S,
        "seed": SEED,
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
        "workers": WORKERS,
        "changes": counts,
        "lanes": lanes,
    }


def report(data, pictures):
    template = Path(__file__).with_name("bench.html").read_text()
    badge = base64.b64encode(Path(__file__).with_name("vers.svg").read_bytes()).decode()
    template = template.replace("VERS_LOGO", badge)
    grids = base64.b64encode(gzip.compress(pictures, compresslevel=3, mtime=0)).decode()
    return template.replace("GRID_DATA", grids).replace(
        "RACE_DATA",
        json.dumps(data, allow_nan=False, separators=(",", ":")).replace(
            "<", r"\u003c"
        ),
    )


def fetch():
    # Public reads only. No API credentials, browser cookies or on-demand probes.
    with httpx.Client(timeout=30, trust_env=False) as client:
        payload = client.get(REPLAY).raise_for_status().content
        counts, measured, pictures = decode_replay(payload)
        rally = client.get(RALLY).raise_for_status().json()
    return race(counts, measured, rally, time.time()), pictures


def main():
    # This command needs no credentials, including when starting a browser.
    os.environ.pop("VERS_API_KEY", None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("bad-apple-bench.html"),
        help="standalone race report (default bad-apple-bench.html)",
    )
    parser.add_argument(
        "--open", action="store_true", help="open the report in your browser"
    )
    args = parser.parse_args()
    path = args.output.expanduser().resolve()
    if path.suffix.lower() != ".html":
        parser.error("choose an .html file for the report")
    try:
        data, pictures = fetch()
        path.write_text(report(data, pictures), encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
        sys.exit(f"bad-apple-bench: {exc}")
    print(f"Bad Apple!! · {FRAMES} frames · {LAUNCHES:,} changes · {WORKERS} workers")
    for lane in data["lanes"]:
        result = lane["finish_ms"]
        elapsed = f"{result / 1000:,.3f} s" if result else "no fresh samples"
        print(f"{lane['name']:<10} {lane['kind']:<12} {elapsed}")
    print(f"Projections use sampled sandbox start + first Python response.\n{path}")
    if args.open:
        webbrowser.open(path.as_uri())


if __name__ == "__main__":
    main()
