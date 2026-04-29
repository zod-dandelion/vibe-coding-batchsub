"""
字幕写入模块

负责：
- 将转写片段格式化为标准 SRT 字幕
- 支持字符数限制、行数限制、最短时长约束
- 支持合并过短片段
- 支持 skip/force/backup 覆盖策略
- 可选输出纯文本格式
"""

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List

from .config import AppConfig
from .subtitle_convert import (
    format_timestamp_ms,
    normalize_format,
    save_subtitle_entries,
)
from .subtitle_io import to_transcribe_segments
from .subtitle_models import SubtitleEntry
from .transcriber import TranscribeSegment

logger = logging.getLogger(__name__)


@dataclass
class WriteResult:
    """字幕写入结果。"""

    status: str  # success | skipped | error
    message: str = ""


def format_timestamp(seconds: float) -> str:
    """
    将秒数格式化为 SRT 时间戳格式。

    Args:
        seconds: 时间（秒）

    Returns:
        SRT 格式时间戳，如 "00:01:23,456"
    """
    if seconds < 0:
        seconds = 0.0

    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))

    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def wrap_text(text: str, max_chars: int, max_lines: int) -> str:
    """
    按字符数限制对文本进行换行处理。

    优先在标点符号处换行，其次在达到 max_chars 时强制换行。

    Args:
        text: 原始文本
        max_chars: 单行最大字符数
        max_lines: 最大行数

    Returns:
        换行后的文本
    """
    if len(text) <= max_chars:
        return text

    # 中文标点和英文标点作为优先换行点
    break_chars = "，。！？、；：,.!?;:"

    lines = []
    remaining = text

    while remaining and len(lines) < max_lines:
        if len(remaining) <= max_chars:
            lines.append(remaining)
            remaining = ""
            break

        # 在 max_chars 范围内寻找最后一个标点
        segment = remaining[:max_chars]
        break_pos = -1
        for i in range(len(segment) - 1, -1, -1):
            if segment[i] in break_chars:
                break_pos = i + 1
                break

        if break_pos <= 0:
            # 没有标点，强制在 max_chars 处断行
            break_pos = max_chars

        lines.append(remaining[:break_pos].strip())
        remaining = remaining[break_pos:].strip()

    # 如果还有剩余文本且已达最大行数，追加到最后一行
    if remaining and lines:
        lines[-1] = lines[-1] + remaining

    return "\n".join(lines)


def merge_short_segments(
    segments: List[TranscribeSegment],
    min_duration_ms: int,
    max_chars: int,
    max_lines: int,
    gap_threshold_ms: int = 300,
) -> List[TranscribeSegment]:
    """
    合并过短的相邻片段。

    合并条件：
    - 相邻片段间隔 < gap_threshold_ms
    - 合并后总字符数 < max_chars * max_lines

    Args:
        segments: 转写片段列表
        min_duration_ms: 最短显示时长（毫秒）
        max_chars: 单行最大字符数
        max_lines: 最大行数
        gap_threshold_ms: 合并间隔阈值（毫秒）

    Returns:
        合并后的片段列表
    """
    if not segments:
        return []

    max_total_chars = max_chars * max_lines
    merged = [segments[0]]

    for seg in segments[1:]:
        prev = merged[-1]
        duration_ms = (prev.end - prev.start) * 1000
        gap_ms = (seg.start - prev.end) * 1000
        combined_len = len(prev.text) + len(seg.text)

        if (
            duration_ms < min_duration_ms
            and gap_ms < gap_threshold_ms
            and combined_len <= max_total_chars
        ):
            # 合并到前一个片段
            merged[-1] = TranscribeSegment(
                start=prev.start,
                end=seg.end,
                text=prev.text + seg.text,
            )
        else:
            merged.append(seg)

    return merged


def write_srt(
    segments: List[TranscribeSegment],
    output_path: Path,
    config: AppConfig,
) -> bool:
    """
    将转写片段写入 SRT 字幕文件。

    Args:
        segments: 转写片段列表
        output_path: 输出文件路径
        config: 应用配置

    Returns:
        True 表示写入成功
    """
    result = write_srt_detailed(segments, output_path, config)
    return result.status == "success"


def write_srt_detailed(
    segments: List[TranscribeSegment],
    output_path: Path,
    config: AppConfig,
) -> WriteResult:
    """将转写片段写入 SRT 字幕文件，并返回详细结果。"""

    sf = config.subtitle_format

    if sf.merge_short_segments:
        segments = merge_short_segments(
            segments,
            min_duration_ms=sf.min_duration_ms,
            max_chars=sf.max_chars_per_line,
            max_lines=sf.max_lines_per_subtitle,
        )

    overwrite = _prepare_overwrite(output_path, config.output.overwrite)
    if overwrite.status != "success":
        return overwrite

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        msg = f"创建输出目录失败: {output_path.parent} - {e}"
        logger.error(msg)
        return WriteResult(status="error", message=msg)

    try:
        with open(output_path, "w", encoding="utf-8") as f:
            for idx, seg in enumerate(segments, start=1):
                start_ts = format_timestamp(seg.start)
                end_ts = format_timestamp(seg.end)
                text = wrap_text(seg.text, sf.max_chars_per_line, sf.max_lines_per_subtitle)

                f.write(f"{idx}\n")
                f.write(f"{start_ts} --> {end_ts}\n")
                f.write(f"{text}\n")
                f.write("\n")

        logger.info("字幕已写入: %s (%d 条)", output_path.name, len(segments))
        return WriteResult(status="success")
    except OSError as e:
        msg = f"写入字幕文件失败: {output_path} - {e}"
        logger.error(msg)
        return WriteResult(status="error", message=msg)


def write_srt_entries(
    entries: List[SubtitleEntry],
    output_path: Path,
    config: AppConfig,
) -> WriteResult:
    """将统一字幕模型写入 SRT（兼容现有写入实现）。"""

    return write_srt_detailed(to_transcribe_segments(entries), output_path, config)


def write_txt(
    segments: List[TranscribeSegment],
    output_path: Path,
) -> bool:
    """
    将转写片段写入纯文本文件（不含时间戳）。

    Args:
        segments: 转写片段列表
        output_path: 输出文件路径

    Returns:
        True 表示写入成功
    """
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            for seg in segments:
                f.write(seg.text + "\n")
        logger.info("文本已写入: %s", output_path.name)
        return True
    except OSError as e:
        logger.error("写入文本文件失败: %s - %s", output_path, e)
        return False


def write_txt_entries(entries: List[SubtitleEntry], output_path: Path) -> bool:
    """将统一字幕模型写入纯文本（不含时间戳）。"""

    return write_txt(to_transcribe_segments(entries), output_path)


def write_txt_entries_detailed(
    entries: List[SubtitleEntry],
    output_path: Path,
    config: AppConfig,
) -> WriteResult:
    """将统一字幕模型写入纯文本（不含时间戳）并返回详细结果。"""

    overwrite = _prepare_overwrite(output_path, config.output.overwrite)
    if overwrite.status != "success":
        return overwrite
    return WriteResult(status="success") if write_txt_entries(entries, output_path) else WriteResult(
        status="error",
        message=f"写入文本文件失败: {output_path}",
    )


def write_txt_ts_entries(
    entries: List[SubtitleEntry],
    output_path: Path,
    config: AppConfig,
) -> WriteResult:
    """将统一字幕模型写入带时间戳文本格式。"""

    overwrite = _prepare_overwrite(output_path, config.output.overwrite)
    if overwrite.status != "success":
        return overwrite
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            for entry in entries:
                line = (
                    f"{format_timestamp_ms(entry.start_ms)} --> "
                    f"{format_timestamp_ms(entry.end_ms)}\t{entry.text}"
                )
                f.write(line + "\n")
        logger.info("时间戳文本已写入: %s", output_path.name)
        return WriteResult(status="success")
    except OSError as e:
        msg = f"写入时间戳文本失败: {output_path} - {e}"
        logger.error(msg)
        return WriteResult(status="error", message=msg)


def write_entries_with_format(
    entries: List[SubtitleEntry],
    output_path: Path,
    config: AppConfig,
    fmt: str,
) -> WriteResult:
    """按格式将统一字幕模型写入文件。"""

    target_fmt = normalize_format(fmt)
    if target_fmt == "srt":
        return write_srt_entries(entries, output_path, config)
    if target_fmt == "txt":
        return write_txt_entries_detailed(entries, output_path, config)
    if target_fmt == "txt_ts":
        return write_txt_ts_entries(entries, output_path, config)

    overwrite = _prepare_overwrite(output_path, config.output.overwrite)
    if overwrite.status != "success":
        return overwrite

    try:
        save_subtitle_entries(
            entries,
            output_path,
            fmt=target_fmt,
            ass_style_fallback=config.subtitle_tools.convert.ass_style_fallback,
        )
        logger.info("字幕已写入: %s (%s)", output_path.name, target_fmt)
        return WriteResult(status="success")
    except Exception as e:
        msg = f"写入 {target_fmt} 失败: {output_path} - {e}"
        logger.error(msg)
        return WriteResult(status="error", message=msg)


def get_output_path(video_path: Path, config: AppConfig, fmt: str) -> Path:
    """
    计算视频对应的字幕输出路径。

    Args:
        video_path: 视频文件路径
        config: 应用配置
        fmt: 输出格式后缀（如 srt, txt）

    Returns:
        字幕文件输出路径
    """
    if config.output.mode == "source_dir":
        return video_path.with_suffix(f".{fmt}")
    else:
        input_root = Path(config.input.root).resolve()
        output_root = Path(config.output.root).resolve()
        try:
            relative = video_path.resolve().relative_to(input_root)
        except ValueError:
            return video_path.with_suffix(f".{fmt}")
        return output_root / relative.with_suffix(f".{fmt}")


def _prepare_overwrite(output_path: Path, strategy: str) -> WriteResult:
    """
    根据覆盖策略处理已存在的输出文件。

    Args:
        output_path: 输出文件路径
        strategy: 覆盖策略（skip|force|backup）

    Returns:
        WriteResult(status=success/skipped/error)
    """
    if not output_path.exists():
        return WriteResult(status="success")

    if strategy == "skip":
        msg = f"字幕已存在，已跳过: {output_path.name}"
        logger.info(msg)
        return WriteResult(status="skipped", message=msg)

    if strategy == "backup":
        backup_path = output_path.with_suffix(output_path.suffix + ".bak")
        try:
            shutil.copy2(output_path, backup_path)
            logger.info("已备份: %s -> %s", output_path.name, backup_path.name)
        except OSError as e:
            msg = f"备份失败: {output_path} - {e}"
            logger.warning(msg)
            return WriteResult(status="error", message=msg)

    # force 或 backup 后都继续写入
    return WriteResult(status="success")
