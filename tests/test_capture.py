"""Exercise transport, checkpoint boundaries and the offline path without a real key."""

import base64
import contextlib
import gzip
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from vmvideo import cli, pixels

BLACK = bytes([16, 128, 128])


def black_sample(request):
    token = request.url.path.split("/")[-2]
    return sample(f"{token} 000000")


def sample(output):
    data = {
        "ok": True,
        "result": {
            "exit_code": 0,
            "mode_label": "EPHEMERAL",
            "activation_epoch": 1,
            "output": output,
            "summon_us": 1,
            "exec_us": 2,
            "vanish_us": 3,
        },
    }
    return httpx.Response(200, headers={"X-Vers-Backend": "test"}, json=data)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_cli_plans_the_logo_in_both_modes_without_a_key(self):
        source = self.folder / "still.y4m"
        black = bytes([16] * 4 + [128] * 8)
        source.write_bytes(
            b"YUV4MPEG2 W2 H2 F4:1 Ip A1:1 C444 XCOLORRANGE=LIMITED\n"
            + (b"FRAME\n" + black) * 4
        )
        for flags, expected in [
            ([], "16 video + 63 logo = 79 VMs"),
            (["--changed-pixels"], "0 video + 63 logo = 63 VMs"),
        ]:
            args = ["vmvideo", str(source), "--size", "2", "--plan", *flags]
            with (
                self.subTest(flags=flags),
                patch.object(sys, "argv", args),
                patch("vmvideo.cli.httpx.Client") as network,
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                cli.run(None)
                network.assert_not_called()
                self.assertIn(expected, output.getvalue())

    def test_key_only_in_api_header(self):
        canary = secrets.token_hex()
        calls = []

        def handle(request):
            calls.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "burst.vers.sh")
            self.assertEqual(request.url.scheme, "https")
            self.assertEqual(request.headers["authorization"], "Bearer " + canary)
            self.assertNotIn(canary.encode(), request.content)
            return black_sample(request)

        client = httpx.Client

        def local(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            return client(transport=httpx.MockTransport(handle), **kwargs)

        frames = pixels.plan([BLACK])
        with patch("vmvideo.cli.httpx.Client", side_effect=local):
            live = cli.live_frames(frames, 0, 1, 1, canary)
            film = cli.collect(self.folder, frames, 0, live)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(canary, json.dumps(film))
        record = gzip.decompress((self.folder / "000000.json.gz").read_bytes())
        self.assertNotIn(canary.encode(), record)

    def test_subprocesses_do_not_inherit_the_api_key(self):
        canary = secrets.token_hex()
        with patch.dict(os.environ, {"VERS_API_KEY": canary}):

            def run(key):
                self.assertEqual(key, canary)
                self.assertNotIn("VERS_API_KEY", os.environ)

            with patch.object(cli, "run", side_effect=run) as entry:
                cli.main()
                entry.assert_called_once()

    def test_error_does_not_print_service_body(self):
        canary = secrets.token_hex()

        def reject(request):
            return httpx.Response(403, text=canary)

        with (
            httpx.Client(
                base_url="https://example.org", transport=httpx.MockTransport(reject)
            ) as client,
            self.assertRaisesRegex(RuntimeError, "403") as caught,
        ):
            pixels.launch(client, "sample", pixels.guest_code("sample", 16, 128, 128))
        self.assertNotIn(canary, str(caught.exception))

    def test_interrupted_capture_and_offline_rebuild(self):
        frames = pixels.plan([BLACK, BLACK])
        paths = []

        def interrupt(request):
            paths.append(request.url.path)
            if len(paths) == 2:
                raise httpx.ReadTimeout("no response")
            return black_sample(request)

        with httpx.Client(
            base_url="https://example.org", transport=httpx.MockTransport(interrupt)
        ) as client:
            with self.assertRaisesRegex(RuntimeError, "transport"):
                cli.collect(
                    self.folder, frames, 0, pixels.capture(client, frames, 0, 1, 1000)
                )
            self.assertEqual(cli.saved_count(self.folder, 2), 1)
            resumed = cli.collect(
                self.folder, frames, 1, pixels.capture(client, frames, 1, 1, 1000)
            )
        self.assertEqual(len(set(paths)), 3)
        self.assertEqual(len(paths), 3)
        self.assertEqual(resumed["total"], 2)
        with patch("vmvideo.cli.httpx.Client") as network:
            saved = cli.collect(
                self.folder, frames, 2, cli.live_frames(frames, 2, 1, 1, None)
            )
            network.assert_not_called()
        self.assertEqual(resumed, saved)

    def test_corrupt_pixel_blocks_further_launches(self):
        frames = pixels.plan([BLACK, BLACK])
        with httpx.Client(
            base_url="https://example.org", transport=httpx.MockTransport(black_sample)
        ) as client:
            frame = next(pixels.capture(client, frames, 0, 1, 1000))
        frame["pixels"][0]["rgb"] = "ffffff"
        checkpoint = self.folder / "000000.json.gz"
        checkpoint.write_bytes(gzip.compress(json.dumps(frame).encode()))
        with patch("vmvideo.cli.httpx.Client") as network:
            with self.assertRaisesRegex(ValueError, "bad RGB"):
                cli.collect(
                    self.folder,
                    frames,
                    1,
                    cli.live_frames(frames, 1, 1, 1, secrets.token_hex()),
                )
            network.assert_not_called()

    def test_missing_key_never_opens_a_connection(self):
        with patch("vmvideo.cli.httpx.Client") as network:
            with self.assertRaisesRegex(ValueError, "VERS_API_KEY"):
                next(cli.live_frames(pixels.plan([BLACK]), 0, 1, 1, None))
            network.assert_not_called()

    def test_changed_capture_resumes_at_logo_and_rebuilds_offline(self):
        white = bytes([235, 128, 128])
        frames = pixels.plan(
            [BLACK, white, white, BLACK], changed_pixels=True, logo_frames=10
        )
        calls = []

        def handle(request):
            session = request.url.path.split("/")[-2]
            calls.append(session)
            if len(calls) == 3:
                raise httpx.ReadTimeout("interrupted at logo")
            # Only execute guest programs generated from this fixed test clip.
            payload = json.loads(request.content)
            self.assertTrue(payload["ephemeral"])
            output = subprocess.check_output(
                [sys.executable, "-c", payload["code"]], text=True
            )
            return sample(output)

        with httpx.Client(
            base_url="https://example.org", transport=httpx.MockTransport(handle)
        ) as client:
            with self.assertRaisesRegex(RuntimeError, "transport"):
                cli.collect(
                    self.folder, frames, 0, pixels.capture(client, frames, 0, 1, 10000)
                )
            saved = cli.saved_count(self.folder, len(frames))
            self.assertEqual(saved, 5)
            self.assertTrue(calls[-1].startswith("logo-"))
            result = cli.collect(
                self.folder,
                frames,
                saved,
                pixels.capture(client, frames, saved, 4, 10000),
            )

        self.assertEqual(
            len(set(calls)), 66
        )  # 65 verified launches and the lost response
        self.assertTrue(all(token.startswith("logo-") for token in calls[2:]))
        self.assertEqual([f["end"] for f in result["frames"][:5]], [0, 1, 1, 2, 2])
        raw = gzip.decompress(base64.b64decode(result["receipts"]))
        records = list(cli.PIXEL.iter_unpack(raw))
        self.assertEqual(result["total"], 65)
        self.assertEqual(
            [r[0].hex() for r in records], ["ffffff", "000000"] + ["f6d000"] * 63
        )
        self.assertEqual(sorted(r[-1] for r in records[2:]), pixels.LIT)
        with patch("vmvideo.cli.httpx.Client") as network:
            first = len(frames)
            rebuilt = cli.collect(
                self.folder, frames, first, cli.live_frames(frames, first, 1, 1, None)
            )
            network.assert_not_called()
        self.assertEqual(result, rebuilt)

    def test_logo_rejects_wrong_color_or_coordinate(self):
        frames = pixels.plan([BLACK], changed_pixels=True, logo_frames=10)
        index = 2
        planned = frames[index]
        frame = {
            "run": "logo-abcd",
            "frame": index,
            "work_ms": 1,
            "pixels": [
                {
                    "session_id": f"logo-abcd-{index}-{cell}",
                    "rgb": "f6d000",
                    "backend_id": "test",
                    "summon_us": 1,
                    "exec_us": 1,
                    "vanish_us": 1,
                    "latency_us": 1,
                }
                for cell in planned.cells
            ],
        }
        cli.pack(frame, index, planned, {})
        frame["pixels"][0]["rgb"] = "ffff00"
        with self.assertRaisesRegex(ValueError, "bad LOGO"):
            cli.pack(frame, index, planned, {})
        frame["pixels"][0] = frame["pixels"][1]
        with self.assertRaisesRegex(ValueError, "bad LOGO"):
            cli.pack(frame, index, planned, {})
