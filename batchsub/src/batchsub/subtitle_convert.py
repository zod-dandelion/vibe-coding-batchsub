"""字幕文件读写、互转与时间轴优化。"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Iterable, Sequence

from .subtitle_models import SubtitleEntry

logger = logging.getLogger(__name__)

PYSUBS2_FORMATS = {"ass", "vtt", "lrc"}
SUPPORTED_FORMATS = PYSUBS2_FORMATS | {"srt", "json", "txt", "txt_ts"}
TXT_TS_PATTERN = re.compile(
    r"^\s*(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})\s*(?:\t| )(.*)$"
)
SRT_TIME_LINE_PATTERN = re.compile(
    r"^\s*(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})\s*$"
)


def normalize_format(fmt: str) -> str:
    """标准化格式名。"""

    normalized = (fmt or "").strip().lower().replace("-", "_")
    if normalized == "ssa":
        return "ass"
    return normalized


def format_timestamp_ms(ms: int) -> str:
    """将毫秒格式化为 SRT 时间戳。"""

    if ms < 0:
        ms = 0
    hours = ms // 3_600_000
    minutes = (ms % 3_600_000) // 60_000
    seconds = (ms % 60_000) // 1_000
    millis = ms % 1_000
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def parse_timestamp_ms(text: str) -> int:
    """解析 SRT 时间戳为毫秒。"""

    parts = text.strip().split(":")
    if len(parts) != 3:
        raise ValueError(f"时间戳格式错误: {text}")
    sec_part = parts[2].split(",")
    if len(sec_part) != 2:
        raise ValueError(f"时间戳格式错误: {text}")
    hours = int(parts[0])
    minutes = int(parts[1])
    seconds = int(sec_part[0])
    millis = int(sec_part[1])
    return hours * 3_600_000 + minutes * 60_000 + seconds * 1_000 + millis


def infer_format_from_path(path: str | Path) -> str:
    """根据文件后缀推断字幕格式。"""

    suffix = Path(path).suffix.lower().lstrip(".")
    if not suffix:
        return ""
    return normalize_format(suffix)


def _try_read_text(path: Path, encodings: Sequence[str]) -> str:
    for encoding in encodings:
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("unknown", b"", 0, 1, f"无法解码文件: {path}")


def load_subtitle_entries(
    input_path: str | Path,
    *,
    fmt: str | None = None,
    encodings: Sequence[str] = ("utf-8-sig", "utf-8", "gbk"),
) -> list[SubtitleEntry]:
    """读取字幕文件为统一中间模型。"""

    path = Path(input_path)
    if not path.exists():
        raise FileNotFoundError(f"字幕文件不存在: {path}")

    target_fmt = normalize_format(fmt) if fmt else infer_format_from_path(path)
    if target_fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"不支持的字幕格式: {target_fmt}")

    if target_fmt == "srt":
        return _load_srt_entries(path, encodings=encodings)
    if target_fmt in PYSUBS2_FORMATS:
        return _load_with_pysubs2(path, target_fmt, encodings=encodings)
    if target_fmt == "json":
        return _load_json_entries(path, encodings=encodings)
    if target_fmt == "txt":
        return _load_txt_entries(path, encodings=encodings)
    if target_fmt == "txt_ts":
        return _load_txt_ts_entries(path, encodings=encodings)
    raise ValueError(f"不支持的字幕格式: {target_fmt}")


def save_subtitle_entries(
    entries: Iterable[SubtitleEntry],
    output_path: str | Path,
    *,
    fmt: str | None = None,
    ass_style_fallback: str = "warn_and_drop",
) -> Path:
    """将统一中间模型保存为目标格式字幕。"""

    path = Path(output_path)
    target_fmt = normalize_format(fmt) if fmt else infer_format_from_path(path)
    if target_fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"不支持的字幕格式: {target_fmt}")

    safe_entries = _normalize_entries(entries)
    path.parent.mkdir(parents=True, exist_ok=True)

    if target_fmt == "srt":
        _save_srt_entries(safe_entries, path)
        return path
    if target_fmt in PYSUBS2_FORMATS:
        _save_with_pysubs2(
            safe_entries,
            path,
            target_fmt=target_fmt,
            ass_style_fallback=ass_style_fallback,
        )
        return path
    if target_fmt == "json":
        _save_json_entries(safe_entries, path)
        return path
    if target_fmt == "txt":
        _save_txt_entries(safe_entries, path)
        return path
    if target_fmt == "txt_ts":
        _save_txt_ts_entries(safe_entries, path)
        return path
    raise ValueError(f"不支持的字幕格式: {target_fmt}")


def convert_subtitle_file(
    input_path: str | Path,
    output_path: str | Path,
    *,
    to_format: str,
    ass_style_fallback: str = "warn_and_drop",
) -> Path:
    """执行字幕文件互转。"""

    entries = load_subtitle_entries(input_path)
    return save_subtitle_entries(
        entries,
        output_path,
        fmt=to_format,
        ass_style_fallback=ass_style_fallback,
    )


def shift_entries(entries: Iterable[SubtitleEntry], shift_ms: int) -> list[SubtitleEntry]:
    """整体平移时间轴。"""

    shifted: list[SubtitleEntry] = []
    for entry in _normalize_entries(entries):
        start = max(0, entry.start_ms + shift_ms)
        end = max(start + 1, entry.end_ms + shift_ms)
        shifted.append(
            SubtitleEntry(
                start_ms=start,
                end_ms=end,
                text=entry.text,
                language=entry.language,
                speaker=entry.speaker,
                style=dict(entry.style),
                translation=entry.translation,
                source=entry.source,
                extra=dict(entry.extra),
            )
        )
    return shifted


def merge_entries(entries: Iterable[SubtitleEntry], merge_threshold_ms: int) -> list[SubtitleEntry]:
    """按间隔阈值合并相邻字幕。"""

    normalized = _normalize_entries(entries)
    if not normalized:
        return []
    merged: list[SubtitleEntry] = [normalized[0]]
    for current in normalized[1:]:
        prev = merged[-1]
        gap = current.start_ms - prev.end_ms
        if gap <= merge_threshold_ms:
            merged[-1] = SubtitleEntry(
                start_ms=prev.start_ms,
                end_ms=max(prev.end_ms, current.end_ms),
                text=_join_text(prev.text, current.text),
                language=prev.language or current.language,
                speaker=prev.speaker or current.speaker,
                style=dict(prev.style),
                translation=None,
                source=prev.source,
                extra=dict(prev.extra),
            )
        else:
            merged.append(current)
    return merged


def split_entries(entries: Iterable[SubtitleEntry], split_max_chars: int) -> list[SubtitleEntry]:
    """按最大字符数切分过长字幕。"""

    if split_max_chars <= 0:
        return _normalize_entries(entries)

    result: list[SubtitleEntry] = []
    for entry in _normalize_entries(entries):
        chunks = _split_text(entry.text, split_max_chars)
        if len(chunks) <= 1:
            result.append(entry)
            continue

        total_duration = max(1, entry.end_ms - entry.start_ms)
        weights = [max(1, len(chunk)) for chunk in chunks]
        weight_sum = sum(weights)
        offset = entry.start_ms
        for index, chunk in enumerate(chunks):
            if index == len(chunks) - 1:
                end_ms = entry.end_ms
            else:
                duration = max(1, int(total_duration * (weights[index] / weight_sum)))
                end_ms = min(entry.end_ms, offset + duration)
            result.append(
                SubtitleEntry(
                    start_ms=offset,
                    end_ms=max(offset + 1, end_ms),
                    text=chunk,
                    language=entry.language,
                    speaker=entry.speaker,
                    style=dict(entry.style),
                    translation=entry.translation,
                    source=entry.source,
                    extra=dict(entry.extra),
                )
            )
            offset = end_ms
    return result


def optimize_entries(
    entries: Iterable[SubtitleEntry],
    *,
    shift_ms: int = 0,
    merge_threshold_ms: int = 300,
    split_max_chars: int = 42,
    align_mode: str = "rule",
    align_client=None,
    stop_requested=None,
) -> list[SubtitleEntry]:
    """执行时间轴优化：平移 -> 合并 -> 切分 ->（可选）LLM 对齐精修。"""

    optimized = shift_entries(entries, shift_ms)
    optimized = merge_entries(optimized, merge_threshold_ms=merge_threshold_ms)
    optimized = split_entries(optimized, split_max_chars=split_max_chars)
    optimized = _normalize_entries(optimized)

    mode = (align_mode or "rule").strip().lower()
    if mode == "rule":
        return optimized

    if mode not in {"llm", "hybrid"}:
        raise ValueError(f"不支持的 align_mode: {align_mode}")

    if align_client is None:
        if mode == "hybrid":
            return optimized
        raise RuntimeError("align_mode=llm 需要可用的 LLM 客户端")

    try:
        return _apply_llm_alignment(
            optimized,
            align_client=align_client,
            stop_requested=stop_requested,
        )
    except Exception:
        if mode == "hybrid":
            logger.warning("LLM 对齐失败，hybrid 模式回退到规则优化结果")
            return optimized
        raise


def _apply_llm_alignment(
    entries: Sequence[SubtitleEntry],
    *,
    align_client,
    stop_requested=None,
) -> list[SubtitleEntry]:
    if not entries:
        return []

    source_lines = [item.text for item in entries]
    refined_lines = align_client.align_lines(source_lines, stop_requested=stop_requested)
    if len(refined_lines) != len(entries):
        raise RuntimeError("LLM 对齐返回条目数不匹配")

    refined: list[SubtitleEntry] = []
    for original, refined_text in zip(entries, refined_lines):
        refined.append(
            SubtitleEntry(
                start_ms=original.start_ms,
                end_ms=original.end_ms,
                text=(refined_text or "").strip() or original.text,
                language=original.language,
                speaker=original.speaker,
                style=dict(original.style),
                translation=original.translation,
                source=original.source,
                extra=dict(original.extra),
            )
        )
    return _normalize_entries(refined)


def _normalize_entries(entries: Iterable[SubtitleEntry]) -> list[SubtitleEntry]:
    normalized = sorted(
        (entry for entry in entries),
        key=lambda item: (item.start_ms, item.end_ms),
    )
    safe: list[SubtitleEntry] = []
    for entry in normalized:
        start = max(0, int(entry.start_ms))
        end = max(start + 1, int(entry.end_ms))
        safe.append(
            SubtitleEntry(
                start_ms=start,
                end_ms=end,
                text=(entry.text or "").strip(),
                language=entry.language,
                speaker=entry.speaker,
                style=dict(entry.style),
                translation=entry.translation,
                source=entry.source,
                extra=dict(entry.extra),
            )
        )
    return safe


def _join_text(a: str, b: str) -> str:
    left = (a or "").strip()
    right = (b or "").strip()
    if not left:
        return right
    if not right:
        return left
    if left[-1].isascii() and right[0].isascii():
        return f"{left} {right}"
    return f"{left}\n{right}"


def _split_text(text: str, limit: int) -> list[str]:
    raw = (text or "").strip()
    if len(raw) <= limit:
        return [raw] if raw else [""]

    punctuation = "，。！？、；：,.!?;:"
    chunks: list[str] = []
    remaining = raw
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining.strip())
            break
        window = remaining[:limit]
        break_pos = -1
        for idx in range(len(window) - 1, -1, -1):
            if window[idx] in punctuation:
                break_pos = idx + 1
                break
        if break_pos <= 0:
            break_pos = limit
        chunks.append(remaining[:break_pos].strip())
        remaining = remaining[break_pos:].strip()
    return [chunk for chunk in chunks if chunk]


def _load_with_pysubs2(path: Path, fmt: str, encodings: Sequence[str]) -> list[SubtitleEntry]:
    try:
        import pysubs2
    except ImportError as exc:
        raise RuntimeError("缺少依赖 pysubs2，无法处理该字幕格式") from exc

    content = _try_read_text(path, encodings)
    subs = pysubs2.load_from_string(content, format_=fmt)
    entries: list[SubtitleEntry] = []
    for line in subs:
        style_info: dict[str, str] = {}
        if getattr(line, "style", None):
            style_info["name"] = str(line.style)
        entries.append(
            SubtitleEntry(
                start_ms=int(line.start),
                end_ms=max(int(line.start) + 1, int(line.end)),
                text=str(line.text).replace("\\N", "\n").strip(),
                style=style_info,
                source="subtitle_file",
            )
        )
    return entries


def _load_srt_entries(path: Path, encodings: Sequence[str]) -> list[SubtitleEntry]:
    content = _try_read_text(path, encodings)
    lines = content.splitlines()
    entries: list[SubtitleEntry] = []

    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue

        # 可选序号行
        if line.isdigit():
            index += 1
            if index >= len(lines):
                break
            line = lines[index].strip()

        match = SRT_TIME_LINE_PATTERN.match(line)
        if not match:
            index += 1
            continue

        start = parse_timestamp_ms(match.group(1))
        end = parse_timestamp_ms(match.group(2))
        index += 1
        text_lines: list[str] = []
        while index < len(lines):
            text_line = lines[index]
            if not text_line.strip():
                break
            text_lines.append(text_line.rstrip())
            index += 1

        entries.append(
            SubtitleEntry(
                start_ms=start,
                end_ms=max(start + 1, end),
                text="\n".join(text_lines).strip(),
                source="subtitle_file",
            )
        )
        index += 1

    return _normalize_entries(entries)


def _save_srt_entries(entries: Sequence[SubtitleEntry], path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for idx, entry in enumerate(entries, start=1):
            f.write(f"{idx}\n")
            f.write(
                f"{format_timestamp_ms(entry.start_ms)} --> "
                f"{format_timestamp_ms(entry.end_ms)}\n"
            )
            f.write(f"{entry.text}\n\n")


def _save_with_pysubs2(
    entries: Sequence[SubtitleEntry],
    path: Path,
    *,
    target_fmt: str,
    ass_style_fallback: str,
) -> None:
    try:
        import pysubs2
    except ImportError as exc:
        raise RuntimeError("缺少依赖 pysubs2，无法处理该字幕格式") from exc

    has_style = any(item.style for item in entries)
    if has_style and target_fmt != "ass" and ass_style_fallback == "warn_and_drop":
        logger.warning("ASS 样式无法完整映射到 %s，已降级丢弃样式", target_fmt)

    subs = pysubs2.SSAFile()
    for entry in entries:
        event = pysubs2.SSAEvent(
            start=entry.start_ms,
            end=max(entry.start_ms + 1, entry.end_ms),
            text=entry.text.replace("\n", "\\N"),
        )
        style_name = entry.style.get("name") if entry.style else None
        if target_fmt == "ass" and style_name:
            event.style = style_name
        subs.append(event)
    subs.save(str(path), format_=target_fmt)


def _load_json_entries(path: Path, encodings: Sequence[str]) -> list[SubtitleEntry]:
    content = _try_read_text(path, encodings)
    payload = json.loads(content)
    if isinstance(payload, dict):
        data = payload.get("entries", [])
    else:
        data = payload
    if not isinstance(data, list):
        raise ValueError("JSON 字幕结构错误，应为数组或包含 entries 数组")

    entries: list[SubtitleEntry] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        entries.append(
            SubtitleEntry(
                start_ms=int(item.get("start_ms", 0)),
                end_ms=int(item.get("end_ms", 1)),
                text=str(item.get("text", "")),
                language=item.get("language"),
                speaker=item.get("speaker"),
                style=dict(item.get("style", {})),
                translation=item.get("translation"),
                source=str(item.get("source", "subtitle_file")),
                extra=dict(item.get("extra", {})),
            )
        )
    return _normalize_entries(entries)


def _save_json_entries(entries: Sequence[SubtitleEntry], path: Path) -> None:
    data = [
        {
            "start_ms": item.start_ms,
            "end_ms": item.end_ms,
            "text": item.text,
            "language": item.language,
            "speaker": item.speaker,
            "style": item.style,
            "translation": item.translation,
            "source": item.source,
            "extra": item.extra,
        }
        for item in entries
    ]
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _load_txt_entries(path: Path, encodings: Sequence[str]) -> list[SubtitleEntry]:
    content = _try_read_text(path, encodings)
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    entries: list[SubtitleEntry] = []
    for idx, text in enumerate(lines):
        start_ms = idx * 2_000
        entries.append(
            SubtitleEntry(
                start_ms=start_ms,
                end_ms=start_ms + 2_000,
                text=text,
                source="subtitle_file",
            )
        )
    return entries


def _save_txt_entries(entries: Sequence[SubtitleEntry], path: Path) -> None:
    body = "\n".join(item.text for item in entries)
    path.write_text(body + ("\n" if body else ""), encoding="utf-8")


def _load_txt_ts_entries(path: Path, encodings: Sequence[str]) -> list[SubtitleEntry]:
    content = _try_read_text(path, encodings)
    entries: list[SubtitleEntry] = []
    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = TXT_TS_PATTERN.match(line)
        if not match:
            continue
        start = parse_timestamp_ms(match.group(1))
        end = parse_timestamp_ms(match.group(2))
        text = match.group(3).strip()
        entries.append(
            SubtitleEntry(
                start_ms=start,
                end_ms=max(start + 1, end),
                text=text,
                source="subtitle_file",
            )
        )
    return _normalize_entries(entries)


def _save_txt_ts_entries(entries: Sequence[SubtitleEntry], path: Path) -> None:
    lines = [
        f"{format_timestamp_ms(item.start_ms)} --> {format_timestamp_ms(item.end_ms)}\t{item.text}"
        for item in entries
    ]
    body = "\n".join(lines)
    path.write_text(body + ("\n" if body else ""), encoding="utf-8")
