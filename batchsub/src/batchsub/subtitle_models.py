"""字幕中间模型定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SubtitleEntry:
    """跨模块通用字幕段模型（毫秒时间轴）。"""

    start_ms: int
    end_ms: int
    text: str
    language: str | None = None
    speaker: str | None = None
    style: dict[str, str] = field(default_factory=dict)
    translation: str | None = None
    source: str = "transcribe"
    extra: dict[str, Any] = field(default_factory=dict)
