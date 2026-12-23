"""Small synthetic traces exercise the real replay reader and race model offline."""

import base64
import gzip
import hashlib
import json
import unittest
from unittest.mock import patch

import httpx

from vmvideo import bench
from vmvideo.pixels import PIXEL


def rally():
    sample = {
        "id": "modal",
        "ok": True,
        "ts": 995,
        "cold_ms": 1500,
        "warm_ms": 17,
        "sandbox_id": "private-sample-id",
    }
    return {
        "ok": True,
        "fighters": [
            {
                "id": "vers",
                "samples": [{"id": "vers", "ts": 995, "ok": True, "cold_ms": 0.1}],
            },
            {
                "id": "modal",
                "samples": [
                    sample,
                    {**sample, "ts": 399},
                    {**sample, "ok": False},
                    {**sample, "id": "e2b"},
                    {**sample, "cold_ms": 0},
                    {**sample, "cold_ms": float("nan")},
                ],
            },
            {"id": "e2b", "samples": [], "last_error": {"error": "private-error"}},
        ],
    }


class RaceTests(unittest.TestCase):
    def test_frame_barriers_and_partial_batches(self):
        # Two workers. The single-job frame cannot borrow an idle worker
        # from the last batch of the frame before it.
        self.assertEqual(bench.project([0, 3, 1, 2], [5], 2), [0, 10, 5, 5])
        self.assertEqual(bench.project([56, 57, 0, 1], [10]), [10, 20, 0, 10])

    def test_draws_use_the_distribution_and_next_free_slot(self):
        # Seed 1 draws 1, 10, 1, 5. One worker finishes the three short jobs
        # while the other is still waiting on its first one.
        times = bench.project([4], [1, 5, 10], 2)
        self.assertEqual(times, [10])
        self.assertEqual(times, bench.project([4], [1, 5, 10], 2))
        for values in ([], [0], [1, -1], [float("inf")]):
            with self.assertRaises(ValueError):
                bench.project([1], values)

    def test_recorded_times_and_fresh_cold_projections_stay_separate(self):
        data = bench.race([1, 0, 57], [2, 0.005, 20], rally(), 1000)
        lanes = {lane["id"]: lane for lane in data["lanes"]}
        self.assertEqual(lanes["vers"]["kind"], "measured")
        self.assertEqual(lanes["vers"]["finish_ms"], 22.005)
        self.assertEqual(lanes["modal"]["samples"], [{"ts": 995, "cold_ms": 1500}])
        self.assertEqual(lanes["modal"]["frame_ms"], [1500, 0, 3000])
        self.assertEqual(lanes["modal"]["kind"], "projected")
        self.assertEqual(lanes["e2b"]["kind"], "unavailable")
        self.assertIsNone(lanes["fly"]["finish_ms"])
        self.assertNotIn("private-", json.dumps(data))
        with self.assertRaises(ValueError):
            bench.race([], [], {"ok": False}, 1000)

    def test_changed_script_rejected_before_parsing(self):
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            bench.decode_replay(b"alert('unexpected script')")

    def test_two_public_reads_and_no_credentials(self):
        raw = PIXEL.pack(b"abc", 0, 1, 2, 3, 4, 1) + PIXEL.pack(
            b"def", 0, 2, 3, 4, 5, 0
        )
        film = {
            "frames": [
                {"end": 1, "work": 11},
                {"end": 1, "work": 0.1},
                {"end": 2, "work": 10},
            ],
            "receipts": base64.b64encode(gzip.compress(raw)).decode(),
        }
        source = ("const film = " + json.dumps(film) + ";\n").encode()
        requests = []

        def handle(req):
            requests.append((req.method, str(req.url)))
            self.assertNotIn("authorization", req.headers)
            self.assertNotIn("cookie", req.headers)
            if str(req.url) == bench.REPLAY:
                return httpx.Response(200, content=source)
            return httpx.Response(200, json={"ok": True, "fighters": []})

        client = httpx.Client
        with (
            patch.multiple(
                bench,
                REPLAY_SHA256=hashlib.sha256(source).hexdigest(),
                WIDTH=2,
                HEIGHT=1,
                FRAMES=3,
                LAUNCHES=2,
            ),
            patch(
                "vmvideo.bench.httpx.Client",
                side_effect=lambda **kw: client(
                    transport=httpx.MockTransport(handle), **kw
                ),
            ),
        ):
            data, pictures = bench.fetch()
        self.assertEqual(requests, [("GET", bench.REPLAY), ("GET", bench.RALLY)])
        self.assertEqual(data["changes"], [1, 0, 1])
        self.assertEqual(pictures, b"\0\0\0abc" * 2 + b"defabc")
        html = bench.report(data, pictures)
        for key in ("GRID_DATA", "RACE_DATA", "VERS_LOGO"):
            self.assertNotIn(key, html)
