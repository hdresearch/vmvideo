"""The color worker must verify one new VM for each individual sample."""

import io
import subprocess
import sys
import unittest
from unittest.mock import Mock

import httpx

from vmvideo import pixels


class RGBTests(unittest.TestCase):
    def test_changes_are_local_to_a_cell_and_include_chroma_and_black(self):
        black = bytes([16, 16, 128, 128, 128, 128])
        white = bytes([235, 235, 128, 128, 128, 128])
        chroma = bytes([235, 235, 129, 128, 128, 129])
        left = bytes([235, 16, 129, 128, 128, 128])
        clip = [black, white, white, chroma, left, black, black]
        self.assertEqual([list(f.cells) for f in pixels.plan(clip)], [[0, 1]] * 7)
        plan = pixels.plan(clip, changed_pixels=True)
        self.assertEqual(
            [list(f.cells) for f in plan], [[], [0, 1], [], [0, 1], [1], [0], []]
        )
        self.assertEqual(list(pixels.plan([left], changed_pixels=True)[0].cells), [0])

    def test_logo_uses_one_vm_per_gold_cell_at_every_rate(self):
        expected = [
            y * 25 + x
            for y, row in enumerate(pixels.MARK)
            for x, bit in enumerate(row)
            if bit == "#"
        ]
        self.assertEqual(len(expected), 63)
        for length in (3, 10, 39, 156):
            for changed in (False, True):
                frames = pixels.plan([bytes(3)], changed, length)
                self.assertEqual(len(frames), length + 1)
                cells = [c for frame in frames[1:] for c in frame.cells]
                self.assertEqual(sorted(cells), expected)
                self.assertFalse(frames[-1].cells)

    def test_y4m(self):
        header = b"YUV4MPEG2 W2 H1 F12:1 Ip A1:1 C444 XCOLORRANGE=LIMITED\n"
        samples = bytes([16, 235, 128, 128, 128, 128])
        raw = header + b"FRAME\n" + samples
        self.assertEqual(pixels.read_clip(io.BytesIO(raw)), (2, 1, 12, [samples]))
        for bad in (
            header,
            raw[:-1],
            raw.replace(b"444", b"420"),
            raw.replace(b"LIMITED", b"FULL"),
        ):
            with self.assertRaises(ValueError):
                pixels.read_clip(io.BytesIO(bad))

    def test_first_frame_after_resume_and_repeated_pixels(self):
        calls = []

        def send(path, *, json):
            self.assertTrue(path.startswith("/v1/sessions/"))
            self.assertTrue(path.endswith("/rpc"))
            request = json
            self.assertIs(request["ephemeral"], True)
            self.assertEqual(request["hot_grace_ms"], 0)
            calls.append(path)
            # Execute only the fixed guest program generated from this test's byte samples.
            output = subprocess.check_output(
                [sys.executable, "-c", request["code"]], text=True
            )
            return httpx.Response(
                200, headers={"X-Vers-Backend": "unit"}, json=response(output)
            )

        router = Mock()
        router.post.side_effect = send
        data = bytes([16, 235, 128, 128, 128, 128])
        plan = pixels.plan([data] * 3)
        frames = list(pixels.capture(router, plan, first=1, workers=1, rate=1000))
        self.assertEqual([f["frame"] for f in frames], [1, 2])
        self.assertEqual(len(set(calls)), 4)
        for f in frames:
            self.assertEqual([p["rgb"] for p in f["pixels"]], ["000000", "ffffff"])
            for i, pixel in enumerate(f["pixels"]):
                self.assertEqual(pixel["session_id"], f"{f['run']}-{f['frame']}-{i}")

    def test_reject_stale_color_or_unverified_guest(self):
        for bad in (
            {"mode_label": "RESIDENT_HOT"},
            {"activation_epoch": 2},
            {"output": "other aaff21"},
            {"output": "sample ffffff000000"},
            {"output": "sample 00xx00"},
            {"exit_code": 1},
            {"summon_us": 0},
        ):
            body = response("sample 349abc")
            body["result"].update(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pixels.receipt({"X-Vers-Backend": "unit"}, body, "sample", 7)

    def test_no_automatic_retry_or_incomplete_frame(self):
        router = Mock()
        router.post.side_effect = httpx.TimeoutException("connection lost")
        frames = pixels.capture(
            router, pixels.plan([bytes(3)]), first=0, workers=1, rate=1
        )
        with self.assertRaisesRegex(RuntimeError, "transport"):
            next(frames)
        router.post.assert_called_once()


def response(output):
    return {
        "ok": True,
        "result": {
            "mode_label": "EPHEMERAL",
            "activation_epoch": 1,
            "exit_code": 0,
            "summon_us": 1,
            "exec_us": 2,
            "vanish_us": 3,
            "output": output,
        },
    }
