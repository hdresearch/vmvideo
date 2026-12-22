"""Recreate the 160-frame edit from a local 1920×1080 source with 48 kHz audio."""

import argparse
import subprocess
from fractions import Fraction
from pathlib import Path

# Five frames per beat at 136 BPM. The final excerpt lasts twice as long.
FPS = Fraction(34, 3)
CUTS = [(56.480, 40), (168.540, 40), (42.362, 80)]


def edit(source, output):
    inputs, filters = [], []
    for n, (at, frames) in enumerate(CUTS):
        length = float(frames / FPS)
        inputs += ["-ss", f"{at:.6f}", "-t", f"{length + 0.20:.6f}", "-i", source]
        filters += [
            (
                f"[{n}:v]crop=1500:1080:210:0,fps={FPS}:start_time=0,"
                f"trim=end_frame={frames},setpts=PTS-STARTPTS[v{n}]"
            ),
            (
                f"[{n}:a]atrim=end_sample={round(length * 48000)},asetpts=N/SR/TB,"
                f"afade=in:d=0.002,afade=out:st={length - 0.003}:d=0.003[a{n}]"
            ),
        ]
    filters += [
        "[v0][v1][v2]concat=n=3:v=1:a=0[video]",
        "[a0][a1][a2]concat=n=3:v=0:a=1[sound]",
    ]
    # Keep this intermediate lossless so the renderer sees the same YUV samples.
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-n",
            "-v",
            "error",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[video]",
            "-map",
            "[sound]",
            "-r",
            str(FPS),
            "-fps_mode",
            "cfr",
            "-c:v",
            "ffv1",
            "-c:a",
            "pcm_s24le",
            "-map_metadata",
            "-1",
            output,
        ],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new .mkv file")
    args = parser.parse_args()
    edit(args.source.resolve(strict=True), args.output.resolve())
