"""字幕模型适配与转换工具。"""

from __future__ import annotations

from typing import Iterable, List

from .subtitle_models import SubtitleEntry
from .transcriber import TranscribeSegment


def from_transcribe_segment(
    segment: TranscribeSegment,
    *,
    language: str | None = None,
    source: str = "transcribe",
) -> SubtitleEntry:
    """将转写片段转换为统一字幕模型。"""

    return SubtitleEntry(
        start_ms=int(round(float(segment.start) * 1000)),
        end_ms=int(round(float(segment.end) * 1000)),
        text=segment.text,
        language=language,
        source=source,
    )


def from_transcribe_segments(
    segments: Iterable[TranscribeSegment],
    *,
    language: str | None = None,
    source: str = "transcribe",
) -> List[SubtitleEntry]:
    """批量转换转写片段。"""

    return [from_transcribe_segment(seg, language=language, source=source) for seg in segments]


def to_transcribe_segment(entry: SubtitleEntry) -> TranscribeSegment:
    """将统一字幕模型回转为转写片段（兼容现有写入流程）。"""

    return TranscribeSegment(
        start=max(0.0, entry.start_ms / 1000.0),
        end=max(0.0, entry.end_ms / 1000.0),
        text=entry.text,
    )


def to_transcribe_segments(entries: Iterable[SubtitleEntry]) -> List[TranscribeSegment]:
    """批量回转为转写片段。"""

    return [to_transcribe_segment(entry) for entry in entries]
