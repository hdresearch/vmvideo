"""Plan and launch one independent, stateless Burst RPC per requested cell."""

import concurrent.futures
import secrets
import struct
import time
from collections import deque
from dataclasses import dataclass
from fractions import Fraction

import httpx
import numpy as np

# RGB, host, summon/execution/teardown/round-trip microseconds, row-major cell.
PIXEL = struct.Struct("<3sB4IH")

# The occupied centers of the 8-unit grid in vers.svg.
MARK = (
    "##...##.##.##.####...###.",
    ".#...#..#.....#...#.#...#",
    ".##..#..#.....#...#.#....",
    "..#.#...####..#.##...###.",
    "..#.#...#.....#...#.....#",
    "...#....#.....#...#.#...#",
    "...#....#.###.#...#..###.",
)
GOLD = "f6d000"
LIT = [i for i, bit in enumerate("".join(MARK)) if bit == "#"]


def read_clip(stream):
    magic, *fields = stream.readline().split()
    tags = {f[:1]: f[1:] for f in fields}
    if (
        magic != b"YUV4MPEG2"
        or tags.get(b"C") != b"444"
        or b"XCOLORRANGE=LIMITED" not in fields
    ):
        raise ValueError("expected limited-range 8-bit 4:4:4 Y4M")
    width, height = int(tags[b"W"]), int(tags[b"H"])
    fps = Fraction(tags[b"F"].decode().replace(":", "/"))
    if min(width, height, fps) <= 0 or width * height > 65536:
        raise ValueError("invalid dimensions or frame rate")
    frames = []
    size = 3 * width * height
    while marker := stream.readline():
        data = stream.read(size)
        if marker != b"FRAME\n" or len(data) != size:
            raise ValueError(f"incomplete Y4M frame {len(frames)}")
        frames.append(data)
    if not frames:
        raise ValueError("no frames at this start time and duration")
    return width, height, fps, frames


def guest_code(token, y, u, v):
    # BT.709 limited-range Y'CbCr to full-range RGB in fixed point.
    return f"""y, u, v = {y} - 16, {u} - 128, {v} - 128
luma = 298*y + 128
rgb = (luma + 459*v, luma - 55*u - 136*v, luma + 541*u)
print({token!r}, bytes(min(255, max(0, x >> 8)) for x in rgb).hex())"""


@dataclass(frozen=True)
class VideoFrame:
    planes: np.ndarray
    cells: range | np.ndarray
    kind = "rgb"

    def program(self, label, cell):
        return guest_code(f"{label}-{cell}", *self.planes[:, cell])

    def colors(self):
        matrix = np.array([[298, 0, 459], [298, -55, -136], [298, 541, 0]])
        yuv = self.planes.astype(np.int32) - [[16], [128], [128]]
        return ((matrix @ yuv + 128) // 256).clip(0, 255).astype(np.uint8).T


@dataclass(frozen=True)
class LogoFrame:
    cells: list[int]
    kind = "logo"

    def program(self, label, cell):
        # The guest receives an ordinal. It must find the coordinate to complete
        # its session label, which the client checks against the requested cell.
        return f"""bitmap = {"".join(MARK)!r}
cell = [i for i, bit in enumerate(bitmap) if bit == '#'][{LIT.index(cell)}]
rgb = {{'#': {GOLD!r}, '.': '000000'}}[bitmap[cell]]
print({label!r} + '-' + str(cell), rgb)"""

    def colors(self):
        return {cell: bytes.fromhex(GOLD) for cell in self.cells}


def plan(frames, changed_pixels=False, logo_frames=0):
    """Use the same cell list for the cost estimate, capture and verification."""
    result = []
    previous = np.array([[16], [128], [128]], dtype=np.uint8)
    for data in frames:
        planes = np.frombuffer(data, np.uint8).reshape(3, -1)
        cells = range(planes.shape[1])
        if changed_pixels:
            cells = np.flatnonzero(np.any(planes != previous, axis=0)).astype(np.uint16)
            previous = planes
        result.append(VideoFrame(planes, cells))

    # Interleave strokes across the first fifth of the ending. The remaining
    # frames hold the completed mark without launching any more machines.
    order = [LIT[(i * 23 + 5) % len(LIT)] for i in range(len(LIT))]
    reveal = max(1, round(logo_frames / 5))
    for i in range(logo_frames):
        start = max(0, i - 1) * len(order) // reveal
        end = i * len(order) // reveal
        result.append(LogoFrame(order[start:end]))
    return result


def receipt(headers, body, token, latency):
    r = body.get("result") or {}
    prefix, _, color = r.get("output", "").strip().partition(" ")
    if not (
        body.get("ok") is True
        and r.get("exit_code") == 0
        and r.get("mode_label") == "EPHEMERAL"
        and r.get("activation_epoch") == 1
        and all(r.get(k, 0) > 0 for k in ("summon_us", "exec_us", "vanish_us"))
        and headers.get("X-Vers-Backend")
        and prefix == token
        and len(color) == 6
        and bytes.fromhex(color).hex() == color
    ):
        raise ValueError(f"unverified launch {token}")
    return {
        "session_id": prefix,
        "rgb": color,
        "backend_id": headers["X-Vers-Backend"],
        "summon_us": r["summon_us"],
        "exec_us": r["exec_us"],
        "vanish_us": r["vanish_us"],
        "latency_us": latency,
    }


def launch(client, token, code):
    """Never retry an ambiguous POST. A lost response can still mean a launch."""
    payload = {
        "code": code,
        "ephemeral": True,
        "create_if_missing": True,
        "hot_grace_ms": 0,
    }
    start = time.monotonic_ns()
    try:
        response = client.post(f"/v1/sessions/{token}/rpc", json=payload)
    except httpx.HTTPError:
        raise RuntimeError(f"Burst transport error for {token}") from None
    elapsed = (time.monotonic_ns() - start) // 1000
    if response.status_code != 200:
        # Do not copy service response bodies or headers into logs or captures.
        raise RuntimeError(f"Burst returned HTTP {response.status_code} for {token}")
    return receipt(response.headers, response.json(), token, elapsed)


def capture(client, frames, first, workers, rate):
    """Keep at most workers calls in flight, emitting complete frames in order."""
    run = secrets.token_hex(8)
    ready = 0
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for index in range(first, len(frames)):
            frame = frames[index]
            label = f"{frame.kind}-{run}-{index}"
            tick = time.monotonic()
            pending, pixels = deque(), []
            for cell in frame.cells:
                if len(pending) == workers:
                    pixels.append(pending.popleft().result())
                wait = ready - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                ready = time.monotonic() + 1 / rate
                token = f"{label}-{cell}"
                pending.append(
                    pool.submit(launch, client, token, frame.program(label, cell))
                )
            pixels.extend(job.result() for job in pending)
            yield {
                "run": f"{frame.kind}-{run}",
                "frame": index,
                "work_ms": (time.monotonic() - tick) * 1000 if pixels else 0,
                "pixels": pixels,
            }
