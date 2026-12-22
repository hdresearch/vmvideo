"""One independent, stateless Burst RPC per pixel, including repeated colors."""

import concurrent.futures
import secrets
import time
from collections import deque
from fractions import Fraction

import httpx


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
    if min(width, height, fps) <= 0:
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
        raise ValueError(f"unverified RGB launch {token}")
    return {
        "session_id": token,
        "rgb": color,
        "backend_id": headers["X-Vers-Backend"],
        "summon_us": r["summon_us"],
        "exec_us": r["exec_us"],
        "vanish_us": r["vanish_us"],
        "latency_us": latency,
    }


def launch(client, token, y, u, v):
    """Never retry an ambiguous POST. A lost response can still mean a launch."""
    payload = {
        "code": guest_code(token, y, u, v),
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
    run = "rgb-" + secrets.token_hex(8)
    ready = 0
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for index in range(first, len(frames)):
            data = frames[index]
            n = len(data) // 3
            tick = time.monotonic()
            pending, pixels = deque(), []
            for i in range(n):
                if len(pending) == workers:
                    pixels.append(pending.popleft().result())
                wait = ready - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                ready = time.monotonic() + 1 / rate
                token = f"{run}-{index}-{i}"
                pending.append(
                    pool.submit(
                        launch, client, token, data[i], data[i + n], data[i + 2 * n]
                    )
                )
            pixels.extend(job.result() for job in pending)
            yield {
                "run": run,
                "frame": index,
                "work_ms": (time.monotonic() - tick) * 1000,
                "pixels": pixels,
            }
