#!/usr/bin/env python3
"""Batch convert videos into 720x1280 9:16 Manager background TS assets.

Default usage:
- Drop videos into the repository's input/ folder and run without arguments.
- Outputs are written to the repository's output/ folder.
- MPEG-TS container, H.264 High video, AAC audio
- 720x1280 canvas, full source frame fitted and centered, pure black bars
- Original duration, frame rate and AAC audio packets preserved
- Hardware encoder first (h264_videotoolbox), libx264 fallback
- Existing final files are skipped unless --overwrite is passed
- Outputs are encoded to *.part and renamed only after validation passes
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VERSION = "1.1.0"
DEFAULT_WIDTH = 720
DEFAULT_HEIGHT = 1280
DEFAULT_TEMPLATE = "背景视频_{stem}_竖屏_TS_H264.ts"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT_DIR = Path(
    os.environ.get("VIDEO_TO_9X16_INPUT_DIR", str(REPO_ROOT / "input"))
).expanduser()
DEFAULT_OUTPUT_DIR = Path(
    os.environ.get("VIDEO_TO_9X16_OUTPUT_DIR", str(REPO_ROOT / "output"))
).expanduser()
VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".m4v",
    ".webm",
    ".avi",
    ".flv",
    ".wmv",
    ".ts",
    ".mts",
    ".m2ts",
}
FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"

EXAMPLES = """示例：
  # 默认模式：把视频放进仓库 input/，成品自动输出到 output/
  python3 scripts/video_to_9x16.py

  # 指定输入目录（输出仍默认到仓库 output/）
  python3 scripts/video_to_9x16.py ~/Downloads/待转视频

  # 同时指定输出目录
  python3 scripts/video_to_9x16.py ~/Downloads/待转视频 -o ~/Desktop/知识陪看素材

  # 指定文件名模板（{stem} 为源文件名，{index} 为序号）
  python3 scripts/video_to_9x16.py a.mp4 b.mp4 -o output \\
      --name-template "背景视频_{stem}_竖屏_TS_H264.ts"

  # 只查看将生成哪些文件，不开始转码
  python3 scripts/video_to_9x16.py --dry-run

  # 保存 10%/50%/90% 抽帧到单独目录，便于人工复核
  python3 scripts/video_to_9x16.py --preview-dir /tmp/video_to_9x16_previews
"""


class ConfigError(Exception):
    """Invalid CLI arguments or environment."""


class ConversionError(Exception):
    """A single video could not be converted or validated."""


@dataclass
class MediaInfo:
    path: Path
    format_name: str
    duration: float
    size: int
    start_time: float
    video_codec: str
    width: int
    height: int
    display_width: int
    display_height: int
    video_packets: int
    r_frame_rate: str
    audio_codec: str | None
    audio_packets: int
    audio_channels: int | None
    audio_sample_rate: str | None
    audio_duration: float
    audio_negative_start: bool = False


@dataclass
class Result:
    status: str
    source: Path
    output: Path
    duration: float = 0.0
    size: int = 0
    encoder: str = ""
    message: str = ""
    checks: dict[str, Any] = field(default_factory=dict)


def format_time(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def check_tools() -> None:
    missing = [name for name in (FFMPEG, FFPROBE) if shutil.which(name) is None]
    if missing:
        raise ConfigError(
            "找不到命令：" + "、".join(missing) + "。请先安装 ffmpeg（需包含 ffprobe）。"
        )


def run_ffprobe_json(path: Path) -> dict[str, Any]:
    cmd = [
        FFPROBE,
        "-v",
        "error",
        "-count_packets",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()[-3:]
        raise ConversionError(
            "ffprobe 读取失败：" + (" | ".join(detail) or f"退出码 {proc.returncode}")
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ConversionError(f"ffprobe 返回内容无法解析：{exc}") from exc


def to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def start_packets_negative(path: Path, selector: str) -> bool:
    """Detect negative pre-roll packets (common in stream-copied trimmed MP4s)."""
    proc = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-select_streams",
            selector,
            "-read_intervals",
            "%+#20",
            "-show_entries",
            "packet=pts_time,dts_time",
            "-of",
            "csv=p=0",
            str(path),
        ],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        return False
    for line in proc.stdout.splitlines():
        for value in line.split(",")[:2]:
            try:
                # Ignore one-frame AAC encoder priming (~0.023 s); only a real
                # pre-roll (e.g. stream-copied trimmed clips) should trigger this.
                if float(value) < -0.1:
                    return True
            except ValueError:
                continue
    return False


def count_nonnegative_packets(path: Path, selector: str) -> int:
    proc = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-select_streams",
            selector,
            "-show_entries",
            "packet=pts_time",
            "-of",
            "csv=p=0",
            str(path),
        ],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        return 0
    count = 0
    for line in proc.stdout.splitlines():
        value = line.split(",")[0].strip()
        try:
            if float(value) >= -0.0005:
                count += 1
        except ValueError:
            continue
    return count


def probe_media(path: Path) -> MediaInfo:
    data = run_ffprobe_json(path)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ConversionError(f"没有视频流：{path.name}")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    width = to_int(video.get("width"))
    height = to_int(video.get("height"))
    if width <= 0 or height <= 0:
        raise ConversionError(f"无法读取视频尺寸：{path.name}")

    rotation = 0
    tags = video.get("tags") or {}
    if "rotate" in tags:
        rotation = to_int(tags.get("rotate"))
    for side_data in video.get("side_data_list") or []:
        if "rotation" in side_data:
            rotation = to_int(side_data.get("rotation"), rotation)
    if abs(rotation) % 180 == 90:
        display_width, display_height = height, width
    else:
        display_width, display_height = width, height

    duration = to_float(fmt.get("duration"))
    if duration <= 0:
        duration = to_float(video.get("duration"))
    if duration <= 0 and audio is not None:
        duration = to_float(audio.get("duration"))

    video_packets = to_int(video.get("nb_read_packets"))
    if start_packets_negative(path, "v:0"):
        video_packets = count_nonnegative_packets(path, "v:0")

    audio_negative = False
    audio_packets = 0
    if audio is not None:
        audio_negative = start_packets_negative(path, "a:0")
        audio_packets = to_int(audio.get("nb_read_packets"))
        if audio_negative:
            audio_packets = count_nonnegative_packets(path, "a:0")

    audio_codec = str(audio.get("codec_name")) if audio else None
    return MediaInfo(
        path=path,
        format_name=str(fmt.get("format_name") or ""),
        duration=duration,
        size=to_int(fmt.get("size")),
        start_time=to_float(fmt.get("start_time")),
        video_codec=str(video.get("codec_name") or ""),
        width=width,
        height=height,
        display_width=display_width,
        display_height=display_height,
        video_packets=video_packets,
        r_frame_rate=str(video.get("r_frame_rate") or ""),
        audio_codec=audio_codec,
        audio_packets=audio_packets,
        audio_channels=to_int(audio.get("channels")) if audio else None,
        audio_sample_rate=(
            str(audio.get("sample_rate")) if audio and audio.get("sample_rate") else None
        ),
        audio_duration=to_float(audio.get("duration")) if audio else 0.0,
        audio_negative_start=audio_negative,
    )


def encoder_available(name: str) -> bool:
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-encoders"],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        return False
    return re.search(rf"\s{re.escape(name)}\s", proc.stdout) is not None


def candidate_encoders(preference: str) -> list[str]:
    if preference == "libx264":
        if not encoder_available("libx264"):
            raise ConfigError("当前 ffmpeg 不支持 libx264，无法使用软件编码。")
        return ["libx264"]

    if preference == "videotoolbox":
        if not encoder_available("h264_videotoolbox"):
            raise ConfigError(
                "当前 ffmpeg 不支持 h264_videotoolbox。请改用 --encoder auto 或 libx264。"
            )
        return ["videotoolbox", "libx264"] if encoder_available("libx264") else ["videotoolbox"]

    encoders: list[str] = []
    if encoder_available("h264_videotoolbox"):
        encoders.append("videotoolbox")
    if encoder_available("libx264"):
        encoders.append("libx264")
    if not encoders:
        raise ConfigError("当前 ffmpeg 没有可用的 H.264 编码器（h264_videotoolbox / libx264）。")
    return encoders


def encoder_display_name(name: str) -> str:
    if name == "videotoolbox":
        return "硬件 h264_videotoolbox"
    return "软件 libx264"


def build_video_filter(width: int, height: int) -> str:
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        "setsar=1,format=yuv420p"
    )


def build_encode_command(
    source: Path,
    part: Path,
    encoder: str,
    audio_copy: bool,
    width: int,
    height: int,
) -> list[str]:
    cmd = [
        FFMPEG,
        "-hide_banner",
        "-y",
        "-nostdin",
        "-i",
        str(source),
        "-vf",
        build_video_filter(width, height),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
    ]
    if encoder == "videotoolbox":
        cmd += [
            "-c:v",
            "h264_videotoolbox",
            "-allow_sw",
            "0",
            "-b:v",
            "2000k",
            "-maxrate",
            "2600k",
            "-bufsize",
            "4000k",
            "-profile:v",
            "high",
            "-level",
            "4.0",
            "-realtime",
            "0",
        ]
    else:
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-maxrate",
            "2600k",
            "-bufsize",
            "5200k",
            "-profile:v",
            "high",
            "-level",
            "4.0",
            "-pix_fmt",
            "yuv420p",
            "-bf",
            "0",
        ]

    if audio_copy:
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "44100"]

    cmd += [
        "-muxdelay",
        "0",
        "-muxpreload",
        "0",
        "-f",
        "mpegts",
        "-progress",
        "pipe:1",
        "-nostats",
        "-loglevel",
        "error",
        str(part),
    ]
    return cmd


def run_encode(
    cmd: list[str],
    duration: float,
    label: str,
    quiet: bool = False,
) -> tuple[int, str]:
    err_path: Path | None = None
    proc: subprocess.Popen[str] | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", prefix="video_to_9x16_", suffix=".log", delete=False, encoding="utf-8"
        ) as err_file:
            err_path = Path(err_file.name)
        last_report = 0.0
        last_pct = -1.0
        with open(err_path, "w", encoding="utf-8") as err_handle:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=err_handle,
                text=True,
                bufsize=1,
            )
            try:
                if proc.stdout is not None:
                    for raw in proc.stdout:
                        line = raw.strip()
                        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                            value = line.split("=", 1)[1]
                            if value.isdigit():
                                current = int(value) / 1_000_000
                                pct = min(99.9, current / duration * 100) if duration > 0 else 0.0
                                now = time.monotonic()
                                if not quiet and (
                                    now - last_report >= 20 or pct - last_pct >= 25
                                ):
                                    print(
                                        f"  {label}: {pct:5.1f}% "
                                        f"({format_time(current)} / {format_time(duration)})",
                                        flush=True,
                                    )
                                    last_report = now
                                    last_pct = pct
                        elif line == "progress=end" and not quiet:
                            print(
                                f"  {label}: 100.0% "
                                f"({format_time(duration)} / {format_time(duration)})",
                                flush=True,
                            )
                rc = proc.wait()
            except KeyboardInterrupt:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                raise
        error_text = err_path.read_text(encoding="utf-8", errors="replace") if err_path else ""
        return rc, error_text
    finally:
        if err_path is not None:
            err_path.unlink(missing_ok=True)


def decode_check(path: Path) -> tuple[bool, str]:
    proc = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-xerror",
            "-nostdin",
            "-i",
            str(path),
            "-f",
            "null",
            "-",
        ],
        text=True,
        capture_output=True,
    )
    detail = proc.stderr.strip()[-600:]
    return proc.returncode == 0 and not detail, detail


def audio_frame_hashes(path: Path) -> list[str]:
    """Return per-AAC-frame decoded PCM hashes using ffmpeg framemd5."""
    proc = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "framemd5",
            "-",
        ],
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise ConversionError("音轨解码校验失败：" + proc.stderr.strip()[-300:])
    hashes: list[str] = []
    for line in proc.stdout.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split(",")]
        if parts and parts[-1]:
            hashes.append(parts[-1])
    if not hashes:
        raise ConversionError("无法读取音轨逐帧解码校验值。")
    return hashes


def audio_tracks_match(source_hashes: list[str], output_hashes: list[str]) -> tuple[bool, str]:
    """Compare decoded audio frames while tolerating TS priming/trailing padding."""
    if source_hashes == output_hashes:
        return True, f"逐帧一致（{len(output_hashes)} 帧）"
    for offset in range(0, 3):
        overlap = min(len(source_hashes), len(output_hashes) - offset)
        if overlap <= 2:
            continue
        # Ignore the final decoded frame: AAC/TS padding can add one short tail frame.
        compare_count = overlap - 1
        matched = sum(
            1
            for index in range(compare_count)
            if source_hashes[index] == output_hashes[index + offset]
        )
        if matched == compare_count:
            return (
                True,
                f"逐帧一致（匹配 {compare_count} 帧，允许 TS 首尾填充帧）",
            )
    return (
        False,
        f"源 {len(source_hashes)} 帧，成品 {len(output_hashes)} 帧，逐帧解码内容不一致",
    )


def extract_gray_frame(path: Path, timestamp: float, width: int, height: int) -> bytes | None:
    # Fast input seek first; fall back to accurate output seek for very short TS files.
    for seek_before_input in (True, False):
        if seek_before_input:
            cmd = [
                FFMPEG,
                "-v",
                "error",
                "-nostdin",
                "-ss",
                f"{timestamp:.3f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
            ]
        else:
            cmd = [
                FFMPEG,
                "-v",
                "error",
                "-nostdin",
                "-i",
                str(path),
                "-ss",
                f"{timestamp:.3f}",
                "-frames:v",
                "1",
            ]
        cmd += ["-vf", "format=gray", "-f", "rawvideo", "-"]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode == 0 and len(proc.stdout) == width * height:
            return proc.stdout
    return None


def save_preview_frame(path: Path, timestamp: float, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    for seek_before_input in (True, False):
        if seek_before_input:
            cmd = [
                FFMPEG,
                "-v",
                "error",
                "-y",
                "-nostdin",
                "-ss",
                f"{timestamp:.3f}",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(target),
            ]
        else:
            cmd = [
                FFMPEG,
                "-v",
                "error",
                "-y",
                "-nostdin",
                "-i",
                str(path),
                "-ss",
                f"{timestamp:.3f}",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(target),
            ]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode == 0 and target.exists() and target.stat().st_size > 0:
            return


def expected_foreground(src: MediaInfo, width: int, height: int) -> tuple[int, int]:
    src_aspect = src.display_width / src.display_height
    target_aspect = width / height
    if src_aspect > target_aspect:
        fg_w = width
        fg_h = max(1, round(width / src_aspect))
    else:
        fg_h = height
        fg_w = max(1, round(height * src_aspect))
    return fg_w, fg_h


def check_frames_and_bars(
    path: Path,
    src: MediaInfo,
    width: int,
    height: int,
    duration: float,
    preview_dir: Path | None,
    stem: str,
) -> tuple[bool, list[float], list[str]]:
    errors: list[str] = []
    times: list[float] = []
    fg_w, fg_h = expected_foreground(src, width, height)
    y0 = (height - fg_h) // 2
    x0 = (width - fg_w) // 2
    margin = 10
    # Allow 1-2 levels of H.264 decode rounding noise in the black bars; blur/real
    # content is far above this threshold and still fails.
    black_tolerance = 4
    top_end = max(0, y0 - margin)
    bottom_start = min(height, y0 + fg_h + margin)
    left_end = max(0, x0 - margin)
    right_start = min(width, x0 + fg_w + margin)

    for pct in (10, 50, 90):
        raw_time = duration * pct / 100
        timestamp = min(max(0.0, raw_time), max(0.0, duration - 0.1))
        times.append(round(timestamp, 3))
        raw = extract_gray_frame(path, timestamp, width, height)
        if raw is None:
            errors.append(f"{pct}% 时间点无法抽帧")
            continue
        if top_end > 0:
            if max(raw[: top_end * width]) > black_tolerance:
                errors.append(f"{pct}% 时间点顶部黑边不是纯黑")
        if bottom_start < height:
            if max(raw[bottom_start * width :]) > black_tolerance:
                errors.append(f"{pct}% 时间点底部黑边不是纯黑")
        if left_end > 0:
            left_max = max(
                max(raw[y * width : y * width + left_end]) for y in range(height)
            )
            if left_max > black_tolerance:
                errors.append(f"{pct}% 时间点左侧黑边不是纯黑")
        if right_start < width:
            right_max = max(
                max(raw[y * width + right_start : (y + 1) * width]) for y in range(height)
            )
            if right_max > black_tolerance:
                errors.append(f"{pct}% 时间点右侧黑边不是纯黑")
        if preview_dir is not None:
            save_preview_frame(path, timestamp, preview_dir / f"{stem}_{pct:02d}pct.jpg")

    return not errors, times, errors


def verify_output(
    src: MediaInfo,
    output: Path,
    width: int,
    height: int,
    audio_copied: bool,
    fast: bool,
    preview_dir: Path | None,
    stem: str,
) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    checks: dict[str, Any] = {}
    info = probe_media(output)

    checks["format_name"] = info.format_name
    if "mpegts" not in info.format_name:
        errors.append(f"封装不是 MPEG-TS（{info.format_name}）")

    checks["video_codec"] = info.video_codec
    if info.video_codec != "h264":
        errors.append(f"视频编码不是 H.264（{info.video_codec}）")

    checks["width"] = info.width
    checks["height"] = info.height
    if info.width != width or info.height != height:
        errors.append(f"分辨率不符：{info.width}x{info.height}，应为 {width}x{height}")

    checks["audio_codec"] = info.audio_codec
    if info.audio_codec != "aac":
        errors.append(f"音频编码不是 AAC（{info.audio_codec or '无音轨'}）")

    if src.audio_duration > 0 and info.audio_duration > 0:
        audio_delta = abs(info.audio_duration - src.audio_duration)
        checks["audio_duration_delta"] = round(audio_delta, 6)
        if audio_delta > 0.3:
            errors.append(
                f"音轨时长偏差过大：成品 {info.audio_duration:.3f} 秒，"
                f"源 {src.audio_duration:.3f} 秒"
            )

    checks["duration"] = round(info.duration, 6)
    duration_delta = abs(info.duration - src.duration)
    checks["duration_delta"] = round(duration_delta, 6)
    if duration_delta > 0.25:
        errors.append(
            f"时长偏差过大：成品 {info.duration:.3f} 秒，源 {src.duration:.3f} 秒"
        )

    checks["start_time"] = info.start_time
    if abs(info.start_time) > 0.15:
        errors.append(f"起始时间偏移过大（{info.start_time:.3f} 秒）")

    checks["video_packets"] = info.video_packets
    checks["source_video_packets"] = src.video_packets
    checks["video_packets_match"] = info.video_packets == src.video_packets
    if not checks["video_packets_match"]:
        errors.append(
            f"视频帧/包数量不一致：成品 {info.video_packets}，源 {src.video_packets}"
        )

    checks["audio_packets"] = info.audio_packets
    checks["source_audio_packets"] = src.audio_packets
    if audio_copied:
        checks["audio_packets_match"] = info.audio_packets == src.audio_packets
        if not checks["audio_packets_match"]:
            errors.append(
                f"音频包数量不一致：成品 {info.audio_packets}，源 {src.audio_packets}"
            )
        if info.audio_channels != src.audio_channels:
            errors.append(
                f"音频声道数不一致：成品 {info.audio_channels}，源 {src.audio_channels}"
            )
        if info.audio_sample_rate != src.audio_sample_rate:
            errors.append(
                f"音频采样率不一致：成品 {info.audio_sample_rate}，源 {src.audio_sample_rate}"
            )
    else:
        checks["audio_packets_match"] = "not_applicable"

    if fast:
        checks["decode_ok"] = "skipped"
        checks["audio_match"] = "skipped" if audio_copied else "not_applicable"
    else:
        decode_ok, decode_detail = decode_check(output)
        checks["decode_ok"] = decode_ok
        if not decode_ok:
            errors.append("整段解码失败：" + (decode_detail or "未知错误"))
        if audio_copied:
            src_hashes = audio_frame_hashes(src.path)
            out_hashes = audio_frame_hashes(output)
            audio_ok, audio_detail = audio_tracks_match(src_hashes, out_hashes)
            checks["audio_match"] = audio_ok
            checks["audio_match_detail"] = audio_detail
            checks["audio_frames"] = len(out_hashes)
            if not audio_ok:
                errors.append("音轨逐帧解码不一致：" + audio_detail)
        else:
            checks["audio_match"] = "not_applicable"

    bars_ok, sample_times, bar_errors = check_frames_and_bars(
        output, src, width, height, info.duration, preview_dir, stem
    )
    checks["sample_times"] = sample_times
    checks["black_bars_ok"] = bars_ok
    if not bars_ok:
        errors.extend(bar_errors)

    return checks, errors


def render_output_name(template: str, stem: str, index: int) -> str:
    try:
        name = template.format(stem=stem, index=index)
    except (KeyError, IndexError, ValueError) as exc:
        raise ConfigError(
            "--name-template 仅支持 {stem} 与 {index}（例如 {index:02d}），且不能包含未知占位符。"
        ) from exc
    name = name.replace("/", "_").replace("\\", "_").replace("\x00", "").strip()
    if not name or name in {".", ".."}:
        raise ConfigError("--name-template 生成了空文件名。")
    if not name.lower().endswith(".ts"):
        name += ".ts"
    return name


def collect_inputs(raw_paths: list[str], recursive: bool) -> list[Path]:
    collected: list[Path] = []
    seen: set[Path] = set()
    for raw in raw_paths:
        path = Path(raw).expanduser()
        if not path.exists():
            raise ConfigError(f"输入不存在：{path}")
        if path.is_file():
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                raise ConfigError(f"不是支持的视频文件：{path}")
            candidates = [path]
        else:
            iterator = path.rglob("*") if recursive else path.iterdir()
            candidates = sorted(
                (
                    item
                    for item in iterator
                    if item.is_file()
                    and item.suffix.lower() in VIDEO_EXTENSIONS
                    and not item.name.startswith(".")
                    and not item.name.endswith(".part")
                ),
                key=lambda item: str(item).lower(),
            )
        for item in candidates:
            resolved = item.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append(item)
    if not collected:
        raise ConfigError("没有找到可处理的视频文件（支持 mp4/mov/mkv/m4v/webm 等）。")
    return collected


def plan_jobs(
    inputs: list[Path], output_dir: Path, template: str
) -> list[tuple[Path, Path]]:
    jobs: list[tuple[Path, Path]] = []
    seen_names: dict[str, Path] = {}
    for index, source in enumerate(inputs, 1):
        name = render_output_name(template, source.stem, index)
        if name in seen_names:
            raise ConfigError(
                f"输出文件名重复：{name}（{seen_names[name].name} 与 {source.name}）。"
                "请调整源文件名或 --name-template。"
            )
        seen_names[name] = source
        output = output_dir / name
        if output.resolve() == source.resolve():
            raise ConfigError(f"输出路径与源文件相同：{source}")
        jobs.append((source, output))
    return jobs


def convert_one(
    source: Path,
    output: Path,
    encoders: list[str],
    width: int,
    height: int,
    overwrite: bool,
    fast: bool,
    preview_dir: Path | None,
    quiet: bool,
) -> Result:
    if output.exists() and not overwrite:
        print("  已存在成品，跳过（需要替换时加 --overwrite）", flush=True)
        return Result("skipped", source, output, message="目标已存在")

    src_info = probe_media(source)
    if src_info.audio_codec is None:
        raise ConversionError("源视频没有音频流，无法按“保留原音轨”要求转换。")
    if src_info.duration <= 0:
        raise ConversionError("无法读取源视频时长。")
    audio_copy = src_info.audio_codec == "aac" and not src_info.audio_negative_start
    if audio_copy:
        audio_note = "（直接拷贝）"
    elif src_info.audio_codec == "aac":
        audio_note = "（含负时间戳预卷，转为 AAC 192k 对齐时长）"
    else:
        audio_note = "（转为 AAC 192k）"

    print(
        f"  源：{src_info.width}x{src_info.height}"
        f"（显示 {src_info.display_width}x{src_info.display_height}），"
        f"{format_time(src_info.duration)}，{src_info.r_frame_rate} fps，"
        f"音频 {src_info.audio_codec}{audio_note}",
        flush=True,
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_name(output.name + ".part")
    completed = False
    last_errors: list[str] = []
    try:
        for encoder in encoders:
            part.unlink(missing_ok=True)
            label = encoder_display_name(encoder)
            print(f"  编码：{label}", flush=True)
            cmd = build_encode_command(source, part, encoder, audio_copy, width, height)
            rc, error_text = run_encode(cmd, src_info.duration, label, quiet=quiet)
            if rc != 0:
                tail = " | ".join(error_text.strip().splitlines()[-8:])
                last_errors.append(f"{encoder} 编码失败（退出码 {rc}）：{tail or '无错误输出'}")
                if encoder != encoders[-1]:
                    print(f"  {label} 失败，切换到下一编码器。", flush=True)
                continue

            if not quiet:
                print("  正在核对封装、时长、包数量、音轨与抽帧黑边……", flush=True)
            try:
                checks, errors = verify_output(
                    src_info,
                    part,
                    width,
                    height,
                    audio_copy,
                    fast,
                    preview_dir,
                    output.stem,
                )
            except ConversionError as exc:
                checks, errors = {}, [str(exc)]

            if errors:
                last_errors.extend(f"{encoder}: {item}" for item in errors)
                print(f"  {label} 校验未通过：" + "；".join(errors), flush=True)
                if encoder != encoders[-1]:
                    print("  切换到下一编码器重试。", flush=True)
                continue

            os.replace(part, output)
            completed = True
            size = output.stat().st_size
            if not quiet:
                audio_note = {
                    True: "音轨逐帧一致",
                    "skipped": "音轨校验跳过（--fast）",
                    "not_applicable": "音频转码，无源 AAC 可比对",
                }.get(checks.get("audio_match"), "音轨已检查")
                decode_note = "解码通过" if checks.get("decode_ok") is True else "解码跳过（--fast）"
                print(
                    f"  完成：{size:,} 字节，{format_time(src_info.duration)}，"
                    f"黑边 3 帧通过，{decode_note}，{audio_note}",
                    flush=True,
                )
            return Result(
                status="success",
                source=source,
                output=output,
                duration=src_info.duration,
                size=size,
                encoder=encoder,
                message="校验通过",
                checks=checks,
            )

        raise ConversionError("；".join(last_errors) or "所有编码器均失败")
    finally:
        if not completed:
            part.unlink(missing_ok=True)


def print_dry_run(
    jobs: list[tuple[Path, Path]], overwrite: bool, width: int, height: int
) -> None:
    print(f"预演（--dry-run）：共 {len(jobs)} 个视频，目标 {width}x{height}，上下纯黑。")
    for index, (source, output) in enumerate(jobs, 1):
        if output.exists():
            state = "将覆盖" if overwrite else "已存在，将跳过"
        else:
            state = "待转换"
        print(f"[{index}/{len(jobs)}] {source}")
        print(f"  -> {output}  [{state}]")


def print_summary(results: list[Result], elapsed: float) -> None:
    success = sum(1 for item in results if item.status == "success")
    skipped = sum(1 for item in results if item.status == "skipped")
    failed = sum(1 for item in results if item.status == "failed")
    print("\n========== 汇总 ==========")
    for item in results:
        if item.status == "success":
            tag = "成功"
            detail = (
                f"{format_time(item.duration)} | {item.size:,} 字节 | "
                f"{encoder_display_name(item.encoder)} | {item.message}"
            )
        elif item.status == "skipped":
            tag = "跳过"
            detail = item.message
        else:
            tag = "失败"
            detail = item.message
        print(f"[{tag}] {item.source.name} -> {item.output.name} | {detail}")
    print(
        f"共 {len(results)} 个：成功 {success}，跳过 {skipped}，失败 {failed}，"
        f"用时 {format_time(elapsed)}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="批量把视频转为 720×1280 9:16 竖屏 TS（H.264/AAC，原画面完整居中，上下纯黑）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=EXAMPLES,
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        help="可选：输入视频文件或文件夹，可一次传多个；不传时默认读取仓库 input/ 目录",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        default=None,
        help="可选：成品输出目录（不存在会自动创建）；不传时默认输出到仓库 output/ 目录",
    )
    parser.add_argument(
        "--name-template",
        default=DEFAULT_TEMPLATE,
        help=f"输出文件名模板，默认：{DEFAULT_TEMPLATE}（支持 {{stem}}、{{index}}）",
    )
    parser.add_argument(
        "--encoder",
        choices=["auto", "videotoolbox", "libx264"],
        default="auto",
        help="编码器：auto 默认硬件优先、失败回退 libx264；也可强制指定",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许替换已存在的成品（默认跳过，不覆盖）",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="输入为文件夹时递归查找子目录视频",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="跳过整段解码和音轨 MD5 复核（仍检查规格、包数、时长与黑边）",
    )
    parser.add_argument(
        "--preview-dir",
        help="可选：保存每段 10%%/50%%/90%% 抽帧的目录，便于人工复核",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列出输入、输出和是否跳过，不开始转码",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="遇到第一个失败后停止后续视频",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="不显示进度和单文件校验细节（仍输出汇总）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        check_tools()
        using_default_input = not args.inputs
        if using_default_input:
            input_dir = DEFAULT_INPUT_DIR.expanduser()
            if not input_dir.exists():
                raise ConfigError(
                    f"默认输入目录不存在：{input_dir}。请创建 input 文件夹并放入视频，"
                    "或直接传入输入文件/目录。"
                )
            raw_inputs = [str(input_dir)]
        else:
            raw_inputs = args.inputs
        try:
            inputs = collect_inputs(raw_inputs, args.recursive)
        except ConfigError as exc:
            if using_default_input:
                raise ConfigError(f"{exc} 默认输入目录：{DEFAULT_INPUT_DIR.expanduser()}") from exc
            raise
        output_dir = (
            Path(args.output_dir).expanduser() if args.output_dir else DEFAULT_OUTPUT_DIR
        ).resolve()
        if output_dir.exists() and not output_dir.is_dir():
            raise ConfigError(f"输出路径不是文件夹：{output_dir}")
        output_dir.mkdir(parents=True, exist_ok=True)
        jobs = plan_jobs(inputs, output_dir, args.name_template)

        if args.dry_run:
            print_dry_run(jobs, args.overwrite, DEFAULT_WIDTH, DEFAULT_HEIGHT)
            return 0

        encoders = candidate_encoders(args.encoder)
        preview_dir = (
            Path(args.preview_dir).expanduser().resolve() if args.preview_dir else None
        )
        if preview_dir is not None:
            preview_dir.mkdir(parents=True, exist_ok=True)

        print(
            f"共 {len(jobs)} 个视频 -> {output_dir}；目标 {DEFAULT_WIDTH}x{DEFAULT_HEIGHT}，"
            f"上下纯黑；编码器顺序：{' -> '.join(encoder_display_name(e) for e in encoders)}"
        )
        results: list[Result] = []
        started = time.monotonic()
        for index, (source, output) in enumerate(jobs, 1):
            if not args.quiet:
                print(f"\n[{index}/{len(jobs)}] {source.name} -> {output.name}", flush=True)
            try:
                result = convert_one(
                    source=source,
                    output=output,
                    encoders=encoders,
                    width=DEFAULT_WIDTH,
                    height=DEFAULT_HEIGHT,
                    overwrite=args.overwrite,
                    fast=args.fast,
                    preview_dir=preview_dir,
                    quiet=args.quiet,
                )
            except ConversionError as exc:
                if not args.quiet:
                    print(f"  失败：{exc}", flush=True)
                result = Result(
                    status="failed",
                    source=source,
                    output=output,
                    message=str(exc),
                )
            results.append(result)
            if result.status == "failed" and args.fail_fast:
                print("已启用 --fail-fast，停止后续视频。")
                break

        print_summary(results, time.monotonic() - started)
        return 0 if all(item.status != "failed" for item in results) else 1
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已中断，当前未完成文件已清理。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
