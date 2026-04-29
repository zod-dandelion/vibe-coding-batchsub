"""CLI 入口。"""

from __future__ import annotations

import argparse
import logging
import signal
import shutil
import sys
import threading
from pathlib import Path

import yaml

from . import __version__
from .controller import BatchController
from .config import (
    AppConfig,
    default_subtitle_tools_dict,
    load_config,
    merge_cli_overrides,
)
from .report import print_report
from .runtime_env import get_program_dir, get_user_config_dir
from .scanner import scan_videos
from .scheduler import run_batch
from .state_store import StateStore
from .ffmpeg_io import burn_subtitle, extract_subtitles, mux_subtitle
from .llm_client import LLMClientConfig, OpenAICompatibleClient
from .subtitle_convert import (
    SUPPORTED_FORMATS,
    convert_subtitle_file,
    load_subtitle_entries,
    normalize_format,
    optimize_entries,
    save_subtitle_entries,
)
from .subtitle_models import SubtitleEntry
from .subtitle_translate import translate_entries
from .transcriber import GpuRuntimeError

TRANSLATE_SOURCE_SUFFIX = "source"


def _parse_gpu_affinity(value: str) -> list[int]:
    """解析 `--gpu-affinity` 传入的 GPU ID 列表。"""

    text = (value or "").strip()
    if not text:
        return []

    gpu_ids: list[int] = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            gpu_id = int(item)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"--gpu-affinity 含非法 GPU ID: {item}") from exc

        if gpu_id < 0:
            raise argparse.ArgumentTypeError("--gpu-affinity 仅支持非负整数")
        gpu_ids.append(gpu_id)

    return gpu_ids


def _add_config_argument(parser: argparse.ArgumentParser) -> None:
    """为子命令添加通用配置文件参数。"""

    parser.add_argument("--config", type=str, default=None, help="YAML 配置文件路径")


def _build_run_parser(subparsers: argparse._SubParsersAction) -> None:
    """构建 `run` 子命令参数。"""

    run_parser = subparsers.add_parser("run", help="执行批处理转写")
    _add_config_argument(run_parser)
    run_parser.add_argument("--input", type=str, default=None, help="覆盖配置中的输入目录")
    run_parser.add_argument("--output-root", type=str, default=None, help="覆盖配置中的输出根目录")
    run_parser.add_argument("--force", action="store_true", help="强制覆盖已存在字幕")
    run_parser.add_argument("--extract-workers", type=str, default=None, help="音频提取并发数")
    run_parser.add_argument("--transcribe-workers", type=str, default=None, help="转写并发数")
    run_parser.add_argument("--write-workers", type=str, default=None, help="字幕写入并发数")
    run_parser.add_argument(
        "--gpu-affinity",
        type=_parse_gpu_affinity,
        default=None,
        help="GPU 亲和列表，如 0,1",
    )
    run_parser.add_argument("--resume", action="store_true", help="从状态库续传未完成任务")
    run_parser.add_argument("--state-db", type=str, default=None, help="覆盖状态库路径")
    run_parser.add_argument("--dry-run", action="store_true", help="仅显示计划，不执行")
    run_parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="日志级别",
    )


def _build_doctor_parser(subparsers: argparse._SubParsersAction) -> None:
    """构建 `doctor` 子命令参数。"""

    doctor_parser = subparsers.add_parser("doctor", help="环境检查")
    _add_config_argument(doctor_parser)


def _build_gui_parser(subparsers: argparse._SubParsersAction) -> None:
    """构建 `gui` 子命令参数。"""

    gui_parser = subparsers.add_parser("gui", help="启动图形界面")
    _add_config_argument(gui_parser)


def _build_subtitle_video_parser(subtitle_subparsers: argparse._SubParsersAction) -> None:
    """构建 `subtitle video` 分支。"""

    video_parser = subtitle_subparsers.add_parser("video", help="视频字幕操作")
    video_subparsers = video_parser.add_subparsers(dest="subtitle_video_command", required=True)

    extract_parser = video_subparsers.add_parser("extract", help="从视频提取内封字幕")
    extract_parser.add_argument("--input", type=str, required=True, help="视频文件或目录")
    extract_parser.add_argument("--lang", type=str, default=None, help="优先提取语言")
    extract_parser.add_argument("--output", type=str, default=None, help="输出目录")

    mux_parser = video_subparsers.add_parser("mux", help="将字幕软封装进视频")
    mux_parser.add_argument("--video", type=str, required=True, help="视频文件")
    mux_parser.add_argument("--subtitle", type=str, required=True, help="字幕文件")
    mux_parser.add_argument("--output", type=str, default=None, help="输出文件")

    burn_parser = video_subparsers.add_parser("burn", help="将字幕硬烧录进视频")
    burn_parser.add_argument("--video", type=str, required=True, help="视频文件")
    burn_parser.add_argument("--subtitle", type=str, required=True, help="字幕文件")
    burn_parser.add_argument("--output", type=str, default=None, help="输出文件")
    burn_parser.add_argument("--font", type=str, default=None, help="字体文件路径")


def _build_subtitle_parser(subparsers: argparse._SubParsersAction) -> None:
    """构建 `subtitle` 子命令及其分支。"""

    subtitle_parser = subparsers.add_parser("subtitle", help="字幕工具子命令（优化/翻译/转换/视频字幕）")
    _add_config_argument(subtitle_parser)
    subtitle_subparsers = subtitle_parser.add_subparsers(dest="subtitle_command", required=True)

    optimize_parser = subtitle_subparsers.add_parser("optimize", help="优化字幕时间轴与断句")
    optimize_parser.add_argument("--input", type=str, required=True, help="字幕文件或目录")
    optimize_parser.add_argument("--output", type=str, default=None, help="输出目录")
    optimize_parser.add_argument("--shift-ms", type=int, default=None, help="时间轴偏移（毫秒）")
    optimize_parser.add_argument(
        "--merge-threshold-ms",
        type=int,
        default=None,
        help="短句合并阈值（毫秒）",
    )
    optimize_parser.add_argument(
        "--split-max-chars",
        type=int,
        default=None,
        help="断句最大字符数",
    )
    optimize_parser.add_argument(
        "--align-mode",
        choices=["rule", "llm", "hybrid"],
        default=None,
        help="对齐模式",
    )

    translate_parser = subtitle_subparsers.add_parser("translate", help="翻译字幕")
    translate_parser.add_argument("--input", type=str, required=True, help="字幕文件或目录")
    translate_parser.add_argument("--target-lang", type=str, required=True, help="目标语言")
    translate_parser.add_argument("--output", type=str, default=None, help="输出目录")
    translate_parser.add_argument(
        "--bilingual-mode",
        choices=["inline", "split", "replace"],
        default="inline",
        help="双语输出模式",
    )

    convert_parser = subtitle_subparsers.add_parser("convert", help="字幕格式转换")
    convert_parser.add_argument("--input", type=str, required=True, help="字幕文件或目录")
    convert_parser.add_argument(
        "--to",
        required=True,
        choices=["srt", "ass", "vtt", "lrc", "json", "txt_ts"],
        help="目标格式",
    )
    convert_parser.add_argument("--output", type=str, default=None, help="输出目录")

    _build_subtitle_video_parser(subtitle_subparsers)


def create_parser() -> argparse.ArgumentParser:
    """创建 batchsub 顶层命令行解析器。"""

    parser = argparse.ArgumentParser(
        prog="batchsub",
        description="FFmpeg + Faster-Whisper 本地视频字幕批处理工具",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", help="可用命令")
    _build_run_parser(subparsers)
    _build_doctor_parser(subparsers)
    _build_gui_parser(subparsers)
    _build_subtitle_parser(subparsers)

    return parser


def setup_logging(level: str) -> None:
    """按给定日志级别初始化 CLI 日志格式。"""

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


def find_config_file(explicit_path: str | None) -> Path | None:
    """按约定顺序发现配置文件。"""

    if explicit_path:
        explicit = Path(explicit_path).expanduser()
        if explicit.exists() and explicit.is_file():
            return explicit.resolve()
        raise FileNotFoundError(f"--config 指定的配置文件不存在: {explicit}")

    program_config = get_program_dir() / "config.yaml"
    if program_config.exists() and program_config.is_file():
        return program_config.resolve()

    user_config = get_user_config_dir() / "config.yaml"
    if user_config.exists() and user_config.is_file():
        return user_config.resolve()

    return None


def interactive_init_config(target_path: Path) -> Path:
    """交互式初始化配置文件。"""

    print("未找到配置文件，进入首次初始化。")

    default_input = "./videos"
    default_model = "auto"

    input_root = input(f"请输入输入视频目录（默认 {default_input}）: ").strip() or default_input
    model_path = input(f"请输入模型目录（默认 {default_model}）: ").strip() or default_model

    template = {
        "model": {
            "path": model_path,
            "device": "auto",
            "compute_type": "auto",
        },
        "input": {
            "root": input_root,
            "recursive": True,
            "exts": ["mp4", "mkv", "mov", "avi", "flv", "webm"],
        },
        "output": {
            "mode": "source_dir",
            "root": "",
            "overwrite": "skip",
            "formats": ["srt"],
        },
        "runtime": {
            "pipeline": {
                "extract_workers": "auto",
                "transcribe_workers": "auto",
                "write_workers": "auto",
                "queue_size": 10,
            },
            "gpu_affinity": [],
            "compute_fallback_policy": "auto",
            "temp_dir": "",
            "retry_on_failure": 1,
            "timeout_per_file": 3600,
            "continue_on_error": True,
            "ffmpeg_path": "auto",
        },
        "state": {
            "enabled": True,
            "db_path": "auto",
        },
        "subtitle_tools": default_subtitle_tools_dict(),
    }

    target_path.parent.mkdir(parents=True, exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(template, f, allow_unicode=True, sort_keys=False)

    print(f"配置已生成: {target_path}")
    return target_path.resolve()


def ensure_config_file(args: argparse.Namespace) -> Path:
    """确保存在可用配置文件。"""

    config_path = find_config_file(getattr(args, "config", None))
    if config_path is not None:
        return config_path

    if _is_interactive_terminal():
        target = get_user_config_dir() / "config.yaml"
        return interactive_init_config(target)

    program_config = get_program_dir() / "config.yaml"
    user_config = get_user_config_dir() / "config.yaml"
    raise FileNotFoundError(
        "未找到配置文件。请使用 --config 指定，或创建以下任一文件：\n"
        f"- {program_config}\n"
        f"- {user_config}"
    )


def _resolve_packaged_gui_config() -> Path:
    """在打包环境下为无参数 GUI 启动解析可用配置。"""

    existing = find_config_file(None)
    if existing is not None:
        return existing

    program_dir = get_program_dir()
    target = program_dir / "config.yaml"
    example = program_dir / "config.example.yaml"
    if example.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(example, target)
        print(f"未检测到 config.yaml，已基于示例创建: {target}")
        return target.resolve()

    user_config = get_user_config_dir() / "config.yaml"
    raise FileNotFoundError(
        "未找到可用配置文件。请先在程序目录创建 config.yaml，"
        f"或放置示例文件: {example}，或使用用户配置: {user_config}"
    )


def _is_interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def cmd_run(args: argparse.Namespace, config_path: Path) -> int:
    """执行 `run` 子命令。"""

    setup_logging(args.log_level)
    logger = logging.getLogger(__name__)

    config = load_config(config_path)
    config = merge_cli_overrides(config, args)
    logger.info("配置加载完成: %s", config_path)

    state_store = StateStore(Path(config.state.db_path)) if config.state.enabled else None

    videos = scan_videos(config, state_store=state_store, resume=bool(args.resume))
    logger.info("扫描到 %d 个待处理视频", len(videos))

    if not videos:
        logger.info("没有需要处理的视频文件")
        return 0

    if args.dry_run:
        logger.info("=== Dry Run 模式 ===")
        for video in videos:
            print(f"  待处理: {video}")
        print(f"\n共 {len(videos)} 个文件")
        if state_store is not None:
            state_store.close()
        return 0

    controller = BatchController()

    original_sigint_handler = None
    try:
        if threading.current_thread() is threading.main_thread():
            original_sigint_handler = signal.getsignal(signal.SIGINT)

            def _sigint_handler(signum, frame):
                logger.warning("收到中断信号，正在安全停止...")
                controller.stop()

            signal.signal(signal.SIGINT, _sigint_handler)
    except ValueError:
        original_sigint_handler = None

    try:
        results = _run_with_gpu_fallback(config, videos, logger, controller=controller, state_store=state_store)
    finally:
        if state_store is not None:
            state_store.close()
        if original_sigint_handler is not None:
            signal.signal(signal.SIGINT, original_sigint_handler)

    if results is None:
        return 1

    print_report(results)

    failed = sum(1 for item in results if not item.success)
    return 1 if failed > 0 else 0


def _run_with_gpu_fallback(
    config: AppConfig,
    videos,
    logger,
    controller: BatchController,
    state_store: StateStore | None,
) -> list | None:
    try:
        return run_batch(config, videos, controller=controller, state_store=state_store)
    except GpuRuntimeError as exc:
        if not _is_interactive_terminal():
            logger.error("GPU 初始化失败: %s", exc)
            logger.error("当前为非交互终端，无法自动回退。请将 model.device 设置为 cpu 后重试。")
            return None

        print(f"检测到 GPU 不可用/运行库缺失: {exc}")
        answer = input("是否回退 CPU 继续？(Y/n): ").strip().lower()
        if answer in ("", "y", "yes", "是", "确认", "继续"):
            logger.warning("用户选择回退 CPU 继续处理")
            config.model.device = "cpu"
            return run_batch(config, videos, controller=controller, state_store=state_store)

        logger.error("用户取消执行")
        return None


def cmd_doctor(config_path: Path) -> int:
    """执行 `doctor` 子命令。"""

    from .doctor import run_doctor

    config = load_config(config_path)
    return run_doctor(config)


def _collect_subtitle_files(input_value: str) -> list[Path]:
    input_path = Path(input_value).expanduser().resolve()
    if not input_path.exists():
        raise FileNotFoundError(f"输入路径不存在: {input_path}")

    if input_path.is_file():
        return [input_path]

    supported_suffixes = {f".{fmt}" for fmt in SUPPORTED_FORMATS if fmt not in {"txt", "txt_ts"}}
    supported_suffixes |= {".txt", ".txt_ts", ".ssa"}
    files = [
        path.resolve()
        for path in input_path.rglob("*")
        if path.is_file() and path.suffix.lower() in supported_suffixes
    ]
    files.sort(key=lambda p: (p.name.lower(), str(p).lower()))
    return files


def _collect_video_files_from_input(input_value: str, config: AppConfig) -> list[Path]:
    input_path = Path(input_value).expanduser().resolve()
    if not input_path.exists():
        raise FileNotFoundError(f"输入路径不存在: {input_path}")

    if input_path.is_file():
        return [input_path]

    exts = {f".{item.lower().lstrip('.')}" for item in config.input.exts}
    files = [path.resolve() for path in input_path.rglob("*") if path.is_file() and path.suffix.lower() in exts]
    files.sort(key=lambda p: (p.name.lower(), str(p).lower()))
    return files


def _prepare_output_path(
    output_path: Path,
    config: AppConfig,
) -> tuple[bool, str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not output_path.exists():
        return True, ""

    if config.subtitle_tools.output_naming.never_overwrite:
        return False, f"已存在且 never_overwrite=true: {output_path}"

    strategy = config.output.overwrite
    if strategy == "skip":
        return False, f"已存在且 overwrite=skip: {output_path}"
    if strategy == "backup":
        backup_path = output_path.with_suffix(output_path.suffix + ".bak")
        shutil.copy2(output_path, backup_path)
    return True, ""


def _build_optimize_output_path(src: Path, args: argparse.Namespace) -> Path:
    if args.output:
        out = Path(args.output).expanduser().resolve()
        if out.suffix:
            return out
        return out / src.name
    return src.with_name(f"{src.stem}.optimized{src.suffix}")


def _build_convert_output_path(
    src: Path,
    args: argparse.Namespace,
    config: AppConfig,
) -> Path:
    target_format = normalize_format(args.to)
    ext = ".txt_ts" if target_format == "txt_ts" else f".{target_format}"
    suffix = config.subtitle_tools.output_naming.converted_suffix
    filename = f"{src.stem}.{suffix}{ext}"

    if args.output:
        out = Path(args.output).expanduser().resolve()
        if out.suffix:
            return out
        return out / filename

    return src.with_name(filename)


def _append_suffix_once(stem: str, suffix: str) -> str:
    normalized_stem = (stem or "").strip()
    normalized_suffix = (suffix or "").strip()
    if not normalized_suffix:
        return normalized_stem
    if normalized_stem.lower().endswith(f".{normalized_suffix.lower()}"):
        return normalized_stem
    return f"{normalized_stem}.{normalized_suffix}"


def _build_translate_output_path(
    src: Path,
    args: argparse.Namespace,
    config: AppConfig,
    target_lang: str,
    bilingual_mode: str,
) -> Path:
    if bilingual_mode == "inline":
        suffix = config.subtitle_tools.output_naming.bilingual_suffix
    else:
        suffix_template = config.subtitle_tools.output_naming.translation_suffix_template
        suffix = suffix_template.format(lang=target_lang)

    filename = f"{_append_suffix_once(src.stem, suffix)}{src.suffix}"
    if args.output:
        out = Path(args.output).expanduser().resolve()
        if out.suffix:
            return out
        return out / filename
    return src.with_name(filename)


def _build_translate_source_output_path(src: Path, args: argparse.Namespace) -> Path:
    filename = f"{_append_suffix_once(src.stem, TRANSLATE_SOURCE_SUFFIX)}{src.suffix}"
    if args.output:
        out = Path(args.output).expanduser().resolve()
        if out.suffix:
            output_stem = _append_suffix_once(out.stem, TRANSLATE_SOURCE_SUFFIX)
            return out.with_name(f"{output_stem}{out.suffix}")
        return out / filename
    return src.with_name(filename)


def _build_llm_client_from_translation_config(config: AppConfig) -> OpenAICompatibleClient:
    translation_cfg = config.subtitle_tools.translation
    llm_config = LLMClientConfig(
        base_url=translation_cfg.base_url,
        model=translation_cfg.model,
        api_key=translation_cfg.api_key,
        api_key_env=translation_cfg.api_key_env,
        request_timeout_sec=int(translation_cfg.request_timeout_sec),
        max_retries=int(translation_cfg.max_retries),
        backoff_base_sec=float(translation_cfg.backoff_base_sec),
        backoff_max_sec=float(translation_cfg.backoff_max_sec),
    )
    return OpenAICompatibleClient(llm_config)


def _build_video_mux_output_path(video_path: Path, output_value: str | None) -> Path:
    if output_value:
        return Path(output_value).expanduser().resolve()
    return video_path.with_name(f"{video_path.stem}.muxed{video_path.suffix}")


def _build_video_burn_output_path(video_path: Path, output_value: str | None) -> Path:
    if output_value:
        return Path(output_value).expanduser().resolve()
    return video_path.with_name(f"{video_path.stem}.burned.mp4")


def _cmd_subtitle_optimize(args: argparse.Namespace, config: AppConfig) -> int:
    """处理 `subtitle optimize` 子命令。"""

    files = _collect_subtitle_files(args.input)
    if not files:
        print("未找到可处理的字幕文件")
        return 0

    shift_ms = args.shift_ms if args.shift_ms is not None else config.subtitle_tools.timing.shift_ms
    merge_ms = (
        args.merge_threshold_ms
        if args.merge_threshold_ms is not None
        else config.subtitle_tools.timing.merge_threshold_ms
    )
    split_chars = (
        args.split_max_chars
        if args.split_max_chars is not None
        else config.subtitle_tools.timing.split_max_chars
    )
    if args.align_mode is not None:
        config.subtitle_tools.alignment.mode = args.align_mode
    align_mode = config.subtitle_tools.alignment.mode

    align_client = None
    if align_mode in {"llm", "hybrid"}:
        try:
            align_client = _build_llm_client_from_translation_config(config)
        except Exception as exc:
            if align_mode == "llm":
                print(f"优化客户端初始化失败（align_mode=llm）: {exc}")
                return 1
            print(f"[警告] align_mode=hybrid 的 LLM 不可用，将降级为规则优化: {exc}")

    success = 0
    skipped = 0
    failed = 0
    for src in files:
        try:
            entries = load_subtitle_entries(src)
            optimized = optimize_entries(
                entries,
                shift_ms=shift_ms,
                merge_threshold_ms=merge_ms,
                split_max_chars=split_chars,
                align_mode=align_mode,
                align_client=align_client,
            )
            output_path = _build_optimize_output_path(src, args)
            writable, reason = _prepare_output_path(output_path, config)
            if not writable:
                skipped += 1
                print(f"[跳过] {src.name}: {reason}")
                continue
            save_subtitle_entries(optimized, output_path)
            success += 1
            print(f"[完成] {src.name} -> {output_path}")
        except Exception as exc:
            failed += 1
            print(f"[失败] {src.name}: {exc}")

    print(f"optimize 完成：成功 {success}，跳过 {skipped}，失败 {failed}")
    return 1 if failed > 0 else 0


def _cmd_subtitle_convert(args: argparse.Namespace, config: AppConfig) -> int:
    """处理 `subtitle convert` 子命令。"""

    files = _collect_subtitle_files(args.input)
    if not files:
        print("未找到可处理的字幕文件")
        return 0

    success = 0
    skipped = 0
    failed = 0
    for src in files:
        try:
            output_path = _build_convert_output_path(src, args, config)
            writable, reason = _prepare_output_path(output_path, config)
            if not writable:
                skipped += 1
                print(f"[跳过] {src.name}: {reason}")
                continue
            convert_subtitle_file(
                src,
                output_path,
                to_format=args.to,
                ass_style_fallback=config.subtitle_tools.convert.ass_style_fallback,
            )
            success += 1
            print(f"[完成] {src.name} -> {output_path}")
        except Exception as exc:
            failed += 1
            print(f"[失败] {src.name}: {exc}")

    print(f"convert 完成：成功 {success}，跳过 {skipped}，失败 {failed}")
    return 1 if failed > 0 else 0


def _build_translate_write_targets(
    src: Path,
    args: argparse.Namespace,
    config: AppConfig,
    entries: list[SubtitleEntry],
    translated_entries: list[SubtitleEntry],
) -> tuple[Path, list[tuple[list[SubtitleEntry], Path, str]]]:
    """为翻译命令生成输出目标列表。"""

    output_path = _build_translate_output_path(
        src,
        args,
        config,
        target_lang=args.target_lang,
        bilingual_mode=args.bilingual_mode,
    )
    if args.bilingual_mode != "split":
        return output_path, [(translated_entries, output_path, "输出")]

    source_output_path = _build_translate_source_output_path(src, args)
    if source_output_path.resolve() == output_path.resolve():
        source_output_path = source_output_path.with_name(
            f"{source_output_path.stem}.{TRANSLATE_SOURCE_SUFFIX}{source_output_path.suffix}"
        )
    return output_path, [
        (entries, source_output_path, "原文"),
        (translated_entries, output_path, "译文"),
    ]


def _cmd_subtitle_translate(args: argparse.Namespace, config: AppConfig) -> int:
    """处理 `subtitle translate` 子命令。"""

    files = _collect_subtitle_files(args.input)
    if not files:
        print("未找到可处理的字幕文件")
        return 0

    translation_cfg = config.subtitle_tools.translation
    try:
        client = _build_llm_client_from_translation_config(config)
    except Exception as exc:
        print(f"翻译客户端初始化失败: {exc}")
        return 1

    success = 0
    skipped = 0
    failed = 0
    degraded_batches = 0
    total_batches = 0
    for src in files:
        try:
            entries = load_subtitle_entries(src)
            result = translate_entries(
                entries,
                target_lang=args.target_lang,
                bilingual_mode=args.bilingual_mode,
                batch_token_limit=int(translation_cfg.batch_token_limit),
                client=client,
            )
            output_path, write_targets = _build_translate_write_targets(
                src,
                args,
                config,
                entries,
                result.entries,
            )

            denied_reasons: list[str] = []
            for _, path, label in write_targets:
                writable, reason = _prepare_output_path(path, config)
                if not writable:
                    denied_reasons.append(f"{label}: {reason}")
            if denied_reasons:
                skipped += 1
                print(f"[跳过] {src.name}: {'；'.join(denied_reasons)}")
                continue

            for payload_entries, path, _ in write_targets:
                save_subtitle_entries(payload_entries, path)
            success += 1
            total_batches += result.total_batches
            degraded_batches += result.failed_batches

            if result.failed_batches > 0:
                reason = result.failed_errors[0] if result.failed_errors else "未知错误"
                print(
                    f"[完成-降级] {src.name} -> {output_path} "
                    f"(失败批次 {result.failed_batches}/{result.total_batches}，"
                    f"已保留原文；首个失败原因: {reason})"
                )
                continue

            if args.bilingual_mode == "split":
                source_path = write_targets[0][1]
                print(f"[完成] {src.name} -> 原文: {source_path} | 译文: {output_path}")
            else:
                print(f"[完成] {src.name} -> {output_path}")
        except Exception as exc:
            failed += 1
            print(f"[失败] {src.name}: {exc}")

    print(
        f"translate 完成：成功 {success}，跳过 {skipped}，失败 {failed}，"
        f"降级批次 {degraded_batches}/{total_batches}"
    )
    return 1 if failed > 0 else 0


def _cmd_subtitle_video_extract(args: argparse.Namespace, config: AppConfig) -> int:
    """处理 `subtitle video extract` 子命令。"""

    videos = _collect_video_files_from_input(args.input, config)
    if not videos:
        print("未找到可处理的视频文件")
        return 0

    output_dir = Path(args.output).expanduser().resolve() if args.output else None
    preferred_langs = [args.lang] if args.lang else None

    success = 0
    skipped = 0
    failed = 0
    for video in videos:
        try:
            outputs = extract_subtitles(
                video,
                config,
                output_dir=output_dir,
                preferred_langs=preferred_langs,
            )
            if not outputs:
                skipped += 1
                print(f"[跳过] {video.name}: 未找到可提取的文本字幕流")
                continue
            success += 1
            print(f"[完成] {video.name} -> {', '.join(str(path) for path in outputs)}")
        except Exception as exc:
            failed += 1
            print(f"[失败] {video.name}: {exc}")

    print(f"video extract 完成：成功 {success}，跳过 {skipped}，失败 {failed}")
    return 1 if failed > 0 else 0


def _cmd_subtitle_video_mux(args: argparse.Namespace, config: AppConfig) -> int:
    """处理 `subtitle video mux` 子命令。"""

    video_path = Path(args.video).expanduser().resolve()
    subtitle_path = Path(args.subtitle).expanduser().resolve()
    output_path = _build_video_mux_output_path(video_path, args.output)
    writable, reason = _prepare_output_path(output_path, config)
    if not writable:
        print(f"[跳过] {video_path.name}: {reason}")
        return 0
    try:
        muxed = mux_subtitle(video_path, subtitle_path, config, output_path=output_path)
        print(f"[完成] mux -> {muxed}")
        return 0
    except Exception as exc:
        print(f"[失败] mux: {exc}")
        return 1


def _cmd_subtitle_video_burn(args: argparse.Namespace, config: AppConfig) -> int:
    """处理 `subtitle video burn` 子命令。"""

    video_path = Path(args.video).expanduser().resolve()
    subtitle_path = Path(args.subtitle).expanduser().resolve()
    output_path = _build_video_burn_output_path(video_path, args.output)
    writable, reason = _prepare_output_path(output_path, config)
    if not writable:
        print(f"[跳过] {video_path.name}: {reason}")
        return 0
    font_path = Path(args.font).expanduser().resolve() if args.font else None
    try:
        burned = burn_subtitle(
            video_path,
            subtitle_path,
            config,
            output_path=output_path,
            font_path=font_path,
        )
        print(f"[完成] burn -> {burned}")
        return 0
    except Exception as exc:
        print(f"[失败] burn: {exc}")
        return 1


def _cmd_subtitle_video(args: argparse.Namespace, config: AppConfig) -> int:
    """分发 `subtitle video` 子命令。"""

    handlers = {
        "extract": _cmd_subtitle_video_extract,
        "mux": _cmd_subtitle_video_mux,
        "burn": _cmd_subtitle_video_burn,
    }
    handler = handlers.get(args.subtitle_video_command)
    if handler is None:
        print(f"未知 video 子命令: {args.subtitle_video_command}")
        return 1
    return handler(args, config)


def cmd_subtitle(args: argparse.Namespace, config_path: Path) -> int:
    """字幕工具命令分发。"""

    config = load_config(config_path)
    handlers = {
        "optimize": _cmd_subtitle_optimize,
        "convert": _cmd_subtitle_convert,
        "translate": _cmd_subtitle_translate,
        "video": _cmd_subtitle_video,
    }
    handler = handlers.get(args.subtitle_command)
    if handler is None:
        print(f"未知 subtitle 子命令: {args.subtitle_command}")
        return 1
    return handler(args, config)


def cmd_gui(config_path: Path) -> int:
    """执行 `gui` 子命令。"""

    config = load_config(config_path)
    from .gui_app import create_app

    app = create_app(config=config)
    try:
        app.mainloop()
    except KeyboardInterrupt:
        try:
            app.destroy()
        except Exception:
            pass
        print("收到中断信号，GUI 已退出")
        return 130
    return 0


def main() -> None:
    """解析命令行并分发到对应子命令。"""

    parser = create_parser()
    args = parser.parse_args()

    if args.command is None:
        if getattr(sys, "frozen", False):
            try:
                config_path = _resolve_packaged_gui_config()
                sys.exit(cmd_gui(config_path))
            except FileNotFoundError as exc:
                print(f"错误: {exc}", file=sys.stderr)
                sys.exit(1)
        parser.print_help()
        sys.exit(0)

    try:
        config_path = ensure_config_file(args)
        if args.command == "run":
            exit_code = cmd_run(args, config_path)
        elif args.command == "doctor":
            exit_code = cmd_doctor(config_path)
        elif args.command == "gui":
            exit_code = cmd_gui(config_path)
        elif args.command == "subtitle":
            exit_code = cmd_subtitle(args, config_path)
        else:
            parser.print_help()
            exit_code = 1
    except FileNotFoundError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        exit_code = 1
    except KeyboardInterrupt:
        print("收到中断信号，程序已退出")
        exit_code = 130

    sys.exit(exit_code)


if __name__ == "__main__":
    main()

