"""字幕写入器注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import AppConfig
from .subtitle_convert import normalize_format
from .subtitle_models import SubtitleEntry
from .writer import WriteResult, write_entries_with_format

WriterFunc = Callable[[list[SubtitleEntry], Path, AppConfig], WriteResult]

SUPPORTED_OUTPUT_FORMATS = ("srt", "ass", "vtt", "lrc", "json", "txt", "txt_ts")


def _build_default_writer(fmt: str) -> WriterFunc:
    """为指定输出格式创建默认写入函数。"""

    normalized = normalize_format(fmt)

    def _writer(entries: list[SubtitleEntry], output_path: Path, config: AppConfig) -> WriteResult:
        return write_entries_with_format(entries, output_path, config, normalized)

    return _writer


@dataclass
class WriterRegistry:
    """管理格式到写入器函数的映射。"""

    _writers: dict[str, WriterFunc] = field(default_factory=dict)

    def register(self, fmt: str, writer: WriterFunc) -> None:
        """注册或覆盖某种输出格式对应的写入器。"""

        self._writers[normalize_format(fmt)] = writer

    def has(self, fmt: str) -> bool:
        """判断某种格式是否已有可用写入器。"""

        return normalize_format(fmt) in self._writers

    def get(self, fmt: str) -> WriterFunc | None:
        """获取某种格式对应的写入器函数。"""

        return self._writers.get(normalize_format(fmt))

    def write(
        self,
        fmt: str,
        entries: list[SubtitleEntry],
        output_path: Path,
        config: AppConfig,
    ) -> WriteResult:
        """按给定格式执行写入；若格式未注册则返回错误结果。"""

        normalized = normalize_format(fmt)
        writer = self._writers.get(normalized)
        if writer is None:
            return WriteResult(status="error", message=f"不支持的输出格式: {fmt}")
        return writer(entries, output_path, config)


def create_default_writer_registry() -> WriterRegistry:
    """创建默认写入注册表。"""

    registry = WriterRegistry()
    for fmt in SUPPORTED_OUTPUT_FORMATS:
        registry.register(fmt, _build_default_writer(fmt))
    return registry
