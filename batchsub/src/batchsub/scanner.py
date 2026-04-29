"""
视频文件扫描模块

负责：
- 递归或非递归扫描指定目录下的视频文件
- 按配置中的扩展名列表过滤
- 根据覆盖策略（skip/force/backup）过滤已存在字幕的文件
- 返回待处理视频文件路径列表
"""

import logging
from pathlib import Path
from typing import TYPE_CHECKING, List

from .config import AppConfig
from .subtitle_convert import normalize_format
from .state_store import build_fingerprint

if TYPE_CHECKING:
    from .state_store import StateStore

logger = logging.getLogger(__name__)


def scan_videos(
    config: AppConfig,
    state_store: "StateStore | None" = None,
    resume: bool = False,
) -> List[Path]:
    """
    扫描视频文件并返回待处理列表。

    根据 config.input 配置扫描视频目录，按扩展名过滤，
    并根据 config.output.overwrite 策略决定是否跳过已有字幕的文件。

    Args:
        config: 应用配置

    Returns:
        待处理的视频文件路径列表（绝对路径）
    """
    root = Path(config.input.root)
    if not root.exists():
        logger.error("输入目录不存在: %s", root)
        return []

    if not root.is_dir():
        logger.error("输入路径不是目录: %s", root)
        return []

    # 收集所有匹配扩展名的视频文件
    all_videos = _collect_video_files(root, config.input.exts, config.input.recursive)
    logger.info("扫描到 %d 个视频文件", len(all_videos))

    return filter_videos(config, all_videos, state_store=state_store, resume=resume)


def filter_videos(
    config: AppConfig,
    videos: List[Path],
    state_store: "StateStore | None" = None,
    resume: bool = False,
) -> List[Path]:
    """对给定视频列表应用 overwrite/resume 过滤。"""

    candidate = [p.resolve() for p in videos if p.exists() and p.is_file()]

    if config.output.overwrite == "skip":
        filtered = _filter_existing(candidate, config)
        skipped = len(candidate) - len(filtered)
        if skipped > 0:
            logger.info("跳过 %d 个已有字幕的文件", skipped)
        candidate = filtered

    if resume and state_store is not None:
        candidate, resumed_skipped = _filter_resumed(candidate, state_store)
        if resumed_skipped > 0:
            logger.info("resume 模式跳过 %d 个已成功且未变更文件", resumed_skipped)

    candidate.sort(key=lambda p: (p.name.lower(), str(p).lower()))
    return candidate


def _collect_video_files(root: Path, exts: List[str], recursive: bool) -> List[Path]:
    """
    收集指定目录下的视频文件。

    Args:
        root: 扫描根目录
        exts: 允许的视频扩展名列表（不含点号）
        recursive: 是否递归扫描子目录

    Returns:
        视频文件路径列表
    """
    ext_set = {f".{ext.lower().lstrip('.')}" for ext in exts}
    videos = []

    if recursive:
        for f in root.rglob("*"):
            if f.is_file() and f.suffix.lower() in ext_set:
                videos.append(f.resolve())
    else:
        for f in root.iterdir():
            if f.is_file() and f.suffix.lower() in ext_set:
                videos.append(f.resolve())

    return videos


def _filter_existing(videos: List[Path], config: AppConfig) -> List[Path]:
    """
    过滤掉已存在对应字幕文件的视频。

    Args:
        videos: 视频文件列表
        config: 应用配置

    Returns:
        需要处理的视频文件列表
    """
    result = []
    requested_formats = [
        normalize_format(str(fmt))
        for fmt in list(config.output.formats or ["srt"])
        if str(fmt).strip()
    ]
    if not requested_formats:
        requested_formats = ["srt"]

    for video in videos:
        output_paths = [_get_output_path(video, config, fmt) for fmt in requested_formats]
        if all(path.exists() for path in output_paths):
            logger.debug("跳过（字幕已存在）: %s", video.name)
        else:
            result.append(video)
    return result


def _filter_resumed(videos: List[Path], state_store: "StateStore") -> tuple[List[Path], int]:
    """过滤 resume 模式下可跳过的文件。"""

    result: list[Path] = []
    skipped = 0

    for video in videos:
        try:
            stat = video.stat()
            fingerprint = build_fingerprint(video, stat.st_size, stat.st_mtime_ns)
        except OSError:
            result.append(video)
            continue

        row = state_store.get_latest_file(str(video.resolve()), fingerprint)
        if not row or row.get("status") != "succeeded":
            result.append(video)
            continue

        output_path = row.get("output_path")
        if not output_path:
            result.append(video)
            continue

        if Path(output_path).exists():
            skipped += 1
            logger.debug("resume 跳过（状态已成功）: %s", video.name)
            continue

        # 状态成功但产物不存在，视为需重跑
        result.append(video)

    return result, skipped


def _get_output_path(video: Path, config: AppConfig, fmt: str) -> Path:
    """
    计算视频对应的字幕输出路径。

    Args:
        video: 视频文件路径
        config: 应用配置
        fmt: 输出格式（如 srt）

    Returns:
        字幕文件输出路径
    """
    if config.output.mode == "source_dir":
        return video.with_suffix(f".{fmt}")
    else:
        # root_dir 模式：保持相对目录结构
        input_root = Path(config.input.root).resolve()
        output_root = Path(config.output.root).resolve()
        try:
            relative = video.resolve().relative_to(input_root)
        except ValueError:
            # 视频不在输入根目录下，回退到同目录
            return video.with_suffix(f".{fmt}")
        return output_root / relative.with_suffix(f".{fmt}")
