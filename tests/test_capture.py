"""Exercise transport, checkpoint boundaries and the offline path without a real key."""

import gzip
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from vmvideo import cli, pixels

BLACK = bytes([16, 128, 128])


def black_sample(request):
    token = request.url.path.split("/")[-2]
    data = {
        "ok": True,
        "result": {
            "exit_code": 0,
            "mode_label": "EPHEMERAL",
            "activation_epoch": 1,
            "output": f"{token} 000000",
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

        with patch("vmvideo.cli.httpx.Client", side_effect=local):
            live = cli.live_frames([BLACK], 0, 1, 1, canary)
            film = cli.collect(self.folder, [BLACK], 0, live)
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
            pixels.launch(client, "sample", 16, 128, 128)
        self.assertNotIn(canary, str(caught.exception))

    def test_interrupted_capture_and_offline_rebuild(self):
        frames = [BLACK, BLACK]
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
        frames = [BLACK, BLACK]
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
                next(cli.live_frames([BLACK], 0, 1, 1, None))
            network.assert_not_called()
