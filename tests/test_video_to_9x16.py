#!/usr/bin/env python3
"""End-to-end tests for video_to_9x16.py using short synthetic clips."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "video_to_9x16.py"


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, **kwargs)


def has_encoder(name: str) -> bool:
    proc = run(["ffmpeg", "-hide_banner", "-encoders"])
    return proc.returncode == 0 and re.search(rf"\s{re.escape(name)}\s", proc.stdout) is not None


def make_clip(
    path: Path,
    width: int,
    height: int,
    duration: float,
    fps: int,
    audio: bool = True,
    frequency: int = 440,
) -> None:
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate={fps}:duration={duration}",
    ]
    if audio:
        cmd += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={frequency}:sample_rate=44100:duration={duration}",
        ]
    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "25",
    ]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-shortest"]
    cmd.append(str(path))
    proc = run(cmd)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)


def probe(path: Path) -> dict:
    proc = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ]
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)
    return json.loads(proc.stdout)


def audio_frame_hashes(path: Path) -> list[str]:
    proc = run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "framemd5",
            "-",
        ]
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)
    hashes = []
    for line in proc.stdout.splitlines():
        if line and not line.startswith("#"):
            hashes.append(line.split(",")[-1].strip())
    return hashes


def audio_tracks_match(source: Path, output: Path) -> bool:
    src = audio_frame_hashes(source)
    out = audio_frame_hashes(output)
    if src == out:
        return True
    for offset in range(3):
        overlap = min(len(src), len(out) - offset)
        if overlap <= 2:
            continue
        compare_count = overlap - 1
        if all(src[i] == out[i + offset] for i in range(compare_count)):
            return True
    return False


def run_script(
    *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    return run([sys.executable, str(SCRIPT), *args], env=env)


class VideoTo9x16Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixtures = tempfile.TemporaryDirectory(prefix="video_to_9x16_fixtures_")
        root = Path(cls.fixtures.name)
        cls.clip_a = root / "clipA.mp4"
        cls.clip_b = root / "clipB.mp4"
        cls.clip_4x3 = root / "clip4x3.mp4"
        cls.no_audio = root / "noaudio.mp4"
        make_clip(cls.clip_a, 640, 360, 3.0, 25, audio=True, frequency=440)
        make_clip(cls.clip_b, 640, 360, 2.0, 30, audio=True, frequency=660)
        make_clip(cls.clip_4x3, 640, 480, 2.0, 25, audio=True, frequency=550)
        make_clip(cls.no_audio, 640, 360, 1.0, 25, audio=False)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.fixtures.cleanup()

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="video_to_9x16_test_")
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def assert_valid_output(
        self, source: Path, output: Path, check_audio_frames: bool = True
    ) -> None:
        self.assertTrue(output.exists(), f"missing {output}")
        self.assertFalse(output.with_name(output.name + ".part").exists())
        data = probe(output)
        fmt = data["format"]
        streams = data["streams"]
        video = next(s for s in streams if s["codec_type"] == "video")
        audio = next(s for s in streams if s["codec_type"] == "audio")
        self.assertIn("mpegts", fmt["format_name"])
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual((video["width"], video["height"]), (720, 1280))
        self.assertEqual(audio["codec_name"], "aac")
        self.assertEqual(int(audio["channels"]), 2)
        source_data = probe(source)
        self.assertLess(
            abs(float(fmt["duration"]) - float(source_data["format"]["duration"])), 0.25
        )
        if check_audio_frames:
            self.assertTrue(audio_tracks_match(source, output))

    def test_dry_run_lists_files_without_encoding(self) -> None:
        outdir = self.root / "out"
        proc = run_script(str(self.clip_a), str(self.clip_b), "-o", str(outdir), "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("clipA", proc.stdout)
        self.assertIn("clipB", proc.stdout)
        self.assertEqual(list(outdir.glob("*.ts")), [])

    def test_zero_argument_default_directories(self) -> None:
        input_dir = self.root / "input"
        output_dir = self.root / "output"
        input_dir.mkdir()
        output_dir.mkdir()
        shutil.copy2(self.clip_b, input_dir / "defaultClip.mp4")
        env = os.environ.copy()
        env["VIDEO_TO_9X16_INPUT_DIR"] = str(input_dir)
        env["VIDEO_TO_9X16_OUTPUT_DIR"] = str(output_dir)
        proc = run_script("--encoder", "libx264", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = output_dir / "背景视频_defaultClip_竖屏_TS_H264.ts"
        self.assert_valid_output(self.clip_b, output)

    def test_missing_default_input_directory_is_rejected(self) -> None:
        env = os.environ.copy()
        env["VIDEO_TO_9X16_INPUT_DIR"] = str(self.root / "missing_input")
        env["VIDEO_TO_9X16_OUTPUT_DIR"] = str(self.root / "output")
        proc = run_script("--dry-run", env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("默认输入目录不存在", proc.stderr)

    def test_hardware_encode_with_previews(self) -> None:
        if not has_encoder("h264_videotoolbox"):
            self.skipTest("h264_videotoolbox is not available on this machine")
        outdir = self.root / "out"
        previews = self.root / "previews"
        proc = run_script(
            str(self.clip_a),
            "-o",
            str(outdir),
            "--encoder",
            "videotoolbox",
            "--preview-dir",
            str(previews),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = outdir / "背景视频_clipA_竖屏_TS_H264.ts"
        self.assert_valid_output(self.clip_a, output)
        self.assertEqual(len(list(previews.glob("*.jpg"))), 3)
        self.assertIn("硬件 h264_videotoolbox", proc.stdout)

    def test_software_encode(self) -> None:
        outdir = self.root / "out"
        proc = run_script(
            str(self.clip_b), "-o", str(outdir), "--encoder", "libx264"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = outdir / "背景视频_clipB_竖屏_TS_H264.ts"
        self.assert_valid_output(self.clip_b, output)
        self.assertIn("软件 libx264", proc.stdout)

    def test_skip_existing_and_overwrite(self) -> None:
        outdir = self.root / "out"
        first = run_script(str(self.clip_b), "-o", str(outdir), "--encoder", "libx264")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        output = outdir / "背景视频_clipB_竖屏_TS_H264.ts"
        before = output.stat().st_mtime_ns
        time.sleep(0.05)

        second = run_script(str(self.clip_b), "-o", str(outdir), "--encoder", "libx264")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("跳过", second.stdout)
        self.assertEqual(before, output.stat().st_mtime_ns)

        third = run_script(
            str(self.clip_b),
            "-o",
            str(outdir),
            "--encoder",
            "libx264",
            "--overwrite",
        )
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
        self.assertNotEqual(before, output.stat().st_mtime_ns)

    def test_duplicate_output_names_are_rejected(self) -> None:
        dir_a = self.root / "a"
        dir_b = self.root / "b"
        dir_a.mkdir()
        dir_b.mkdir()
        shutil.copy2(self.clip_a, dir_a / "same.mp4")
        shutil.copy2(self.clip_b, dir_b / "same.mp4")
        proc = run_script(
            str(dir_a), str(dir_b), "-o", str(self.root / "out"), "--dry-run"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("输出文件名重复", proc.stderr)

    def test_source_without_audio_is_rejected(self) -> None:
        outdir = self.root / "out"
        proc = run_script(
            str(self.no_audio), "-o", str(outdir), "--encoder", "libx264"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("没有音频流", proc.stdout)
        self.assertEqual(list(outdir.glob("*.ts")), [])
        self.assertEqual(list(outdir.glob("*.part")), [])

    def test_4x3_keeps_full_frame_with_black_bars(self) -> None:
        outdir = self.root / "out"
        proc = run_script(
            str(self.clip_4x3), "-o", str(outdir), "--encoder", "libx264"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = outdir / "背景视频_clip4x3_竖屏_TS_H264.ts"
        self.assert_valid_output(self.clip_4x3, output)

    def test_trimmed_clip_with_negative_preroll(self) -> None:
        trimmed = self.root / "trimmed.mp4"
        make = run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-ss",
                "1.2",
                "-t",
                "1.0",
                "-i",
                str(self.clip_a),
                "-c",
                "copy",
                str(trimmed),
            ]
        )
        self.assertEqual(make.returncode, 0, make.stderr)
        outdir = self.root / "out"
        proc = run_script(str(trimmed), "-o", str(outdir), "--encoder", "libx264")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = outdir / "背景视频_trimmed_竖屏_TS_H264.ts"
        self.assert_valid_output(trimmed, output, check_audio_frames=False)
        self.assertIn("负时间戳预卷", proc.stdout)

    def test_custom_name_template(self) -> None:
        outdir = self.root / "out"
        proc = run_script(
            str(self.clip_b),
            "-o",
            str(outdir),
            "--encoder",
            "libx264",
            "--name-template",
            "自定义_{index:02d}_{stem}.ts",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((outdir / "自定义_01_clipB.ts").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
