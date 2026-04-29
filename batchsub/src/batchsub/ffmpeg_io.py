"""FFmpeg/FFprobe 读写模块。"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

from .config import AppConfig
from .runtime_env import resolve_ffmpeg_executable

logger = logging.getLogger(__name__)

FFMPEG_TEXT_ENCODING = "utf-8"
FFMPEG_TEXT_ERRORS = "replace"
IMAGE_SUBTITLE_CODECS = {
    "hdmv_pgs_subtitle",
    "pgssub",
    "dvd_subtitle",
    "dvb_subtitle",
    "xsub",
    "vobsub",
}


def _run_ffmpeg_command(cmd: list[str], timeout: int | float) -> subprocess.CompletedProcess:
    """执行 ffmpeg/ffprobe 子进程。"""

    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding=FFMPEG_TEXT_ENCODING,
        errors=FFMPEG_TEXT_ERRORS,
        timeout=timeout,
    )


def resolve_ffprobe_executable(config: AppConfig) -> str:
    """根据 ffmpeg 路径推断 ffprobe 可执行文件。"""

    ffmpeg = Path(resolve_ffmpeg_executable(config))
    if ffmpeg.exists() and ffmpeg.is_file():
        candidate = ffmpeg.with_name("ffprobe.exe" if ffmpeg.suffix.lower() == ".exe" else "ffprobe")
        if candidate.exists() and candidate.is_file():
            return str(candidate)
    return "ffprobe"


def extract_audio(
    video_path: Path,
    config: AppConfig,
    temp_dir: Optional[Path] = None,
    timeout: int | None = None,
) -> Optional[Path]:
    """从视频提取音频到临时文件。"""

    ac = config.audio_extraction

    if temp_dir is None:
        if config.runtime.temp_dir:
            temp_dir = Path(config.runtime.temp_dir)
        else:
            temp_dir = Path(tempfile.gettempdir())

    temp_dir.mkdir(parents=True, exist_ok=True)

    audio_suffix = f".{ac.format}"
    unique_id = uuid.uuid4().hex[:8]
    audio_path = temp_dir / f"{video_path.stem}_{unique_id}{audio_suffix}"

    timeout_extract = timeout if timeout is not None else max(1, int(config.runtime.timeout_per_file * 0.2))

    cmd = _build_ffmpeg_command(video_path, audio_path, ac, config)
    logger.debug("ffmpeg 命令: %s", " ".join(cmd))

    try:
        result = _run_ffmpeg_command(cmd, timeout=timeout_extract)

        if result.returncode != 0:
            if _is_no_audio_stream(result.stderr):
                logger.warning("视频无音轨，跳过: %s", video_path.name)
                return None

            logger.error(
                "ffmpeg 提取音频失败 (返回码 %d): %s\nstderr: %s",
                result.returncode,
                video_path.name,
                result.stderr[:500],
            )
            return None

        if not audio_path.exists() or audio_path.stat().st_size == 0:
            logger.error("ffmpeg 输出文件为空或不存在: %s", audio_path)
            return None

        logger.debug("音频提取成功: %s", audio_path)
        return audio_path

    except subprocess.TimeoutExpired:
        logger.error("ffmpeg 提取音频超时: %s", video_path.name)
        return None
    except FileNotFoundError:
        logger.error("ffmpeg 未找到，请检查 runtime.ffmpeg_path 或系统 PATH")
        return None
    except Exception as e:
        logger.error("ffmpeg 提取音频异常: %s - %s", video_path.name, e)
        return None


def _build_ffmpeg_command(video_path: Path, audio_path: Path, ac, config: AppConfig) -> list[str]:
    """构建音频提取 ffmpeg 命令行参数。"""

    ffmpeg_executable = resolve_ffmpeg_executable(config)
    cmd = [
        ffmpeg_executable,
        "-i",
        str(video_path),
        "-vn",
        "-ar",
        str(ac.sample_rate),
        "-ac",
        str(ac.channels),
    ]

    if ac.normalize:
        cmd.extend(["-af", "loudnorm"])

    cmd.extend([
        "-f",
        ac.format,
        "-y",
        str(audio_path),
    ])

    return cmd


def _is_no_audio_stream(stderr: str) -> bool:
    """判断 ffmpeg stderr 是否表示无音轨。"""

    indicators = [
        "does not contain any stream",
        "Output file does not contain any stream",
        "no audio",
    ]
    lower = stderr.lower()
    return any(item.lower() in lower for item in indicators)


def probe_streams(video_path: Path, config: AppConfig, timeout: int | None = None) -> dict:
    """使用 ffprobe 探测视频流信息。"""

    ffprobe = resolve_ffprobe_executable(config)
    timeout_probe = timeout if timeout is not None else max(5, int(config.runtime.timeout_per_file * 0.1))
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-print_format",
        "json",
        str(video_path),
    ]

    result = _run_ffmpeg_command(cmd, timeout_probe)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {result.stderr[:300]}")

    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams", []) if isinstance(payload, dict) else []
    format_info = payload.get("format", {}) if isinstance(payload, dict) else {}

    duration = 0.0
    if isinstance(format_info, dict):
        try:
            duration = float(format_info.get("duration") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0

    return {
        "streams": streams if isinstance(streams, list) else [],
        "duration_sec": duration,
        "format": format_info,
    }


def is_image_subtitle_stream(stream: dict) -> bool:
    """判断是否图片字幕流。"""

    codec = str(stream.get("codec_name", "")).lower()
    return codec in IMAGE_SUBTITLE_CODECS


def select_subtitle_streams(
    streams: list[dict],
    *,
    preferred_langs: list[str] | None,
    fallback_all_streams: bool,
    skip_image_subtitles: bool,
) -> list[dict]:
    """按策略选择字幕流。"""

    preferred = {str(item).lower() for item in (preferred_langs or []) if str(item).strip()}
    candidates: list[dict] = []

    for stream in streams:
        if stream.get("codec_type") != "subtitle":
            continue
        if skip_image_subtitles and is_image_subtitle_stream(stream):
            logger.warning("检测到图片字幕流，已跳过: index=%s codec=%s", stream.get("index"), stream.get("codec_name"))
            continue
        candidates.append(stream)

    if not candidates:
        return []

    if preferred:
        matched = [stream for stream in candidates if _stream_lang(stream) in preferred]
        if matched:
            return sorted(matched, key=lambda item: int(item.get("index", 0)))

    if fallback_all_streams:
        return sorted(candidates, key=lambda item: int(item.get("index", 0)))

    return []


def extract_subtitles(
    video_path: Path,
    config: AppConfig,
    *,
    output_dir: Path | None = None,
    preferred_langs: list[str] | None = None,
) -> list[Path]:
    """从视频提取内封字幕流（文本流）。"""

    probe = probe_streams(video_path, config)
    stream_list = select_subtitle_streams(
        probe["streams"],
        preferred_langs=preferred_langs or list(config.subtitle_tools.extract.preferred_langs),
        fallback_all_streams=bool(config.subtitle_tools.extract.fallback_all_streams),
        skip_image_subtitles=bool(config.subtitle_tools.extract.skip_image_subtitles),
    )

    if not stream_list:
        return []

    target_dir = (output_dir or video_path.parent).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    extracted_suffix = config.subtitle_tools.output_naming.extracted_suffix
    ffmpeg = resolve_ffmpeg_executable(config)
    timeout_sec = max(10, int(config.runtime.timeout_per_file * 0.3))

    outputs: list[Path] = []
    used_names: set[str] = set()

    for stream in stream_list:
        stream_index = int(stream.get("index", 0))
        lang = _stream_lang(stream) or f"s{stream_index}"
        filename = f"{video_path.stem}.{extracted_suffix}.{lang}.srt"
        if filename in used_names:
            filename = f"{video_path.stem}.{extracted_suffix}.{lang}.{stream_index}.srt"
        used_names.add(filename)
        output_path = target_dir / filename

        cmd = [
            ffmpeg,
            "-i",
            str(video_path),
            "-map",
            f"0:{stream_index}",
            "-c:s",
            "srt",
            "-y",
            str(output_path),
        ]
        result = _run_ffmpeg_command(cmd, timeout_sec)
        if result.returncode != 0:
            logger.error("提取字幕流失败: %s (stream=%s): %s", video_path.name, stream_index, result.stderr[:300])
            continue
        if output_path.exists() and output_path.stat().st_size > 0:
            outputs.append(output_path)

    return outputs


def mux_subtitle(
    video_path: Path,
    subtitle_path: Path,
    config: AppConfig,
    *,
    output_path: Path | None = None,
    timeout: int | None = None,
) -> Path:
    """软封装字幕到视频容器。"""

    target = output_path or video_path.with_name(f"{video_path.stem}.muxed{video_path.suffix}")
    ext = target.suffix.lower()
    if ext == ".mp4":
        subtitle_codec = "mov_text"
    elif ext == ".mkv":
        subtitle_codec = "srt"
    else:
        subtitle_codec = "copy"

    cmd = [
        resolve_ffmpeg_executable(config),
        "-i",
        str(video_path),
        "-i",
        str(subtitle_path),
        "-c",
        "copy",
    ]
    if subtitle_codec != "copy":
        cmd.extend(["-c:s", subtitle_codec])
    cmd.extend(["-y", str(target)])

    timeout_mux = timeout if timeout is not None else max(10, int(config.runtime.timeout_per_file))
    result = _run_ffmpeg_command(cmd, timeout_mux)
    if result.returncode != 0:
        raise RuntimeError(f"字幕封装失败: {result.stderr[:300]}")
    return target.resolve()


def burn_subtitle(
    video_path: Path,
    subtitle_path: Path,
    config: AppConfig,
    *,
    output_path: Path | None = None,
    font_path: Path | None = None,
    timeout: int | None = None,
) -> Path:
    """硬烧录字幕到视频。"""

    target = output_path or video_path.with_name(f"{video_path.stem}.burned.mp4")

    video_output_cfg = config.subtitle_tools.video_output
    vf = _build_subtitle_filter(subtitle_path, font_path=font_path or Path(video_output_cfg.burn_font or ""))

    cmd = [
        resolve_ffmpeg_executable(config),
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-c:v",
        video_output_cfg.burn_video_codec,
        "-crf",
        str(video_output_cfg.burn_crf),
        "-preset",
        video_output_cfg.burn_preset,
        "-c:a",
        "copy",
        "-y",
        str(target),
    ]

    timeout_burn = timeout if timeout is not None else _compute_burn_timeout(video_path, config)
    result = _run_ffmpeg_command(cmd, timeout_burn)
    if result.returncode != 0:
        raise RuntimeError(f"字幕烧录失败: {result.stderr[:300]}")
    return target.resolve()


def _compute_burn_timeout(video_path: Path, config: AppConfig) -> int:
    probe = probe_streams(video_path, config)
    duration_sec = float(probe.get("duration_sec", 0.0))
    ratio = float(config.subtitle_tools.video_output.burn_timeout_ratio)
    return int(max(float(config.runtime.timeout_per_file), duration_sec * ratio, 10.0))


def _build_subtitle_filter(subtitle_path: Path, *, font_path: Path | None = None) -> str:
    sub = subtitle_path.resolve().as_posix().replace("'", r"\'").replace(":", r"\:")
    if font_path and str(font_path).strip():
        font_dir = font_path.resolve().parent.as_posix().replace("'", r"\'").replace(":", r"\:")
        return f"subtitles='{sub}':fontsdir='{font_dir}'"
    return f"subtitles='{sub}'"


def _stream_lang(stream: dict) -> str:
    tags = stream.get("tags") or {}
    if not isinstance(tags, dict):
        return ""
    lang = str(tags.get("language", "")).strip().lower()
    return lang


def cleanup_temp_audio(audio_path: Optional[Path]) -> None:
    """清理临时音频文件。"""

    if audio_path is None:
        return

    try:
        if audio_path.exists():
            audio_path.unlink()
            logger.debug("已清理临时文件: %s", audio_path)
    except OSError as e:
        logger.warning("清理临时文件失败: %s - %s", audio_path, e)


def cleanup_stale_temp_files(
    temp_dir: Path,
    max_age_hours: int = 24,
    allowed_suffixes: tuple[str, ...] = (".wav", ".mp3", ".flac", ".m4a"),
) -> tuple[int, int]:
    """清理超过阈值时间的孤儿临时音频文件。"""

    if not temp_dir.exists() or not temp_dir.is_dir():
        return 0, 0

    now = time.time()
    max_age_seconds = max_age_hours * 3600
    cleaned_count = 0
    cleaned_bytes = 0

    for item in temp_dir.iterdir():
        if not item.is_file() or item.suffix.lower() not in allowed_suffixes:
            continue

        try:
            age = now - item.stat().st_mtime
            if age < max_age_seconds:
                continue

            size = item.stat().st_size
            item.unlink()
            cleaned_count += 1
            cleaned_bytes += size
        except OSError as exc:
            logger.warning("清理孤儿临时文件失败: %s - %s", item, exc)

    if cleaned_count > 0:
        logger.info("已清理 %d 个孤儿临时文件（共 %.1f MB）", cleaned_count, cleaned_bytes / (1024 * 1024))

    return cleaned_count, cleaned_bytes


def check_ffmpeg_available(ffmpeg_executable: str = "ffmpeg") -> bool:
    """检查 ffmpeg 是否可用。"""

    try:
        result = _run_ffmpeg_command([ffmpeg_executable, "-version"], timeout=10)
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def get_ffmpeg_version(ffmpeg_executable: str = "ffmpeg") -> Optional[str]:
    """获取 ffmpeg 版本字符串。"""

    try:
        result = _run_ffmpeg_command([ffmpeg_executable, "-version"], timeout=10)
        if result.returncode != 0:
            return None
        first_line = result.stdout.splitlines()[0] if result.stdout else ""
        return first_line.strip() or None
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
