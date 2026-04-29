"""配置加载、归一化与校验。"""

from __future__ import annotations

import copy
import logging
import os
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, List

import yaml

logger = logging.getLogger(__name__)


@dataclass
class ModelConfig:
    """模型配置。"""

    path: str = "auto"
    device: str = "auto"  # auto | cuda | cpu
    compute_type: str = "auto"  # auto | float16 | int8


@dataclass
class InputConfig:
    """输入配置。"""

    root: str = ""
    recursive: bool = True
    exts: List[str] = field(default_factory=lambda: ["mp4", "mkv", "mov", "avi", "flv", "webm"])


@dataclass
class OutputConfig:
    """输出配置。"""

    mode: str = "source_dir"  # source_dir | root_dir
    root: str = ""
    overwrite: str = "skip"  # skip | force | backup
    formats: List[str] = field(default_factory=lambda: ["srt"])


@dataclass
class PipelineConfig:
    """流水线并发配置。"""

    extract_workers: str = "auto"  # auto | N
    transcribe_workers: str = "auto"  # auto | N
    write_workers: str = "auto"  # auto | N
    queue_size: int = 10


@dataclass
class RuntimeConfig:
    """运行时配置。"""

    pipeline: PipelineConfig = field(default_factory=PipelineConfig)
    gpu_affinity: List[int] = field(default_factory=list)
    compute_fallback_policy: str = "auto"  # auto | strict | memory_adaptive
    temp_dir: str = ""
    retry_on_failure: int = 1
    timeout_per_file: int = 3600
    continue_on_error: bool = True
    ffmpeg_path: str = "auto"  # auto | <path>


@dataclass
class StateConfig:
    """状态持久化配置。"""

    enabled: bool = True
    db_path: str = "auto"  # auto | <path>


@dataclass
class TranscribeConfig:
    """转写配置。"""

    language: str = "auto"
    vad_filter: bool = True
    beam_size: int = 5
    best_of: int = 5
    temperature: float = 0.0
    condition_on_previous_text: bool = True
    initial_prompt: str = "以下是普通话的句子。"


@dataclass
class AudioExtractionConfig:
    """音频提取配置。"""

    sample_rate: int = 16000
    channels: int = 1
    format: str = "wav"
    normalize: bool = False


@dataclass
class SubtitleFormatConfig:
    """字幕格式配置。"""

    max_chars_per_line: int = 42
    max_lines_per_subtitle: int = 2
    min_duration_ms: int = 500
    merge_short_segments: bool = True


@dataclass
class TranslationConfig:
    """字幕翻译配置。"""

    enabled: bool = False
    provider: str = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4.1-mini"
    api_key: str = ""
    api_key_env: str = "OPENAI_API_KEY"
    target_lang: str = "zh-CN"
    batch_token_limit: int = 2500
    request_timeout_sec: int = 60
    max_retries: int = 3
    backoff_base_sec: int = 1
    backoff_max_sec: int = 16


@dataclass
class AlignmentConfig:
    """字幕断句与对齐配置。"""

    enabled: bool = False
    mode: str = "hybrid"  # rule | llm | hybrid
    max_gap_ms: int = 400
    punctuation_priority: bool = True


@dataclass
class TimingConfig:
    """时间轴优化配置。"""

    shift_ms: int = 0
    merge_threshold_ms: int = 300
    split_max_chars: int = 42


@dataclass
class ConvertConfig:
    """格式转换配置。"""

    preserve_ass_style: bool = True
    ass_style_fallback: str = "warn_and_drop"


@dataclass
class VideoOutputConfig:
    """视频输出配置。"""

    default_mode: str = "mux"  # mux | burn
    burn_video_codec: str = "libx264"
    burn_crf: int = 23
    burn_preset: str = "medium"
    burn_font: str = ""
    burn_timeout_ratio: float = 5.0


@dataclass
class ExtractConfig:
    """内封字幕提取配置。"""

    preferred_langs: List[str] = field(default_factory=lambda: ["zh", "en"])
    fallback_all_streams: bool = True
    skip_image_subtitles: bool = True


@dataclass
class OutputNamingConfig:
    """字幕输出命名配置。"""

    template: str = "{stem}.{suffix}.{ext}"
    translation_suffix_template: str = "{lang}"
    bilingual_suffix: str = "bilingual"
    converted_suffix: str = "converted"
    extracted_suffix: str = "extracted"
    never_overwrite: bool = True


@dataclass
class SubtitleToolsConfig:
    """V3 字幕工具总配置。"""

    translation: TranslationConfig = field(default_factory=TranslationConfig)
    alignment: AlignmentConfig = field(default_factory=AlignmentConfig)
    timing: TimingConfig = field(default_factory=TimingConfig)
    convert: ConvertConfig = field(default_factory=ConvertConfig)
    video_output: VideoOutputConfig = field(default_factory=VideoOutputConfig)
    extract: ExtractConfig = field(default_factory=ExtractConfig)
    output_naming: OutputNamingConfig = field(default_factory=OutputNamingConfig)


@dataclass
class AppConfig:
    """应用配置聚合。"""

    model: ModelConfig = field(default_factory=ModelConfig)
    input: InputConfig = field(default_factory=InputConfig)
    output: OutputConfig = field(default_factory=OutputConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    state: StateConfig = field(default_factory=StateConfig)
    transcribe: TranscribeConfig = field(default_factory=TranscribeConfig)
    audio_extraction: AudioExtractionConfig = field(default_factory=AudioExtractionConfig)
    subtitle_format: SubtitleFormatConfig = field(default_factory=SubtitleFormatConfig)
    subtitle_tools: SubtitleToolsConfig = field(default_factory=SubtitleToolsConfig)
    config_file_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转换为可序列化字典（排除运行时字段）。"""

        data = asdict(self)
        data.pop("config_file_path", None)
        return data


def _dict_to_dataclass(dc_class, data: dict | None):
    """将字典转换为 dataclass，忽略未知字段。"""

    if data is None:
        return dc_class()

    fieldnames = {f.name for f in dc_class.__dataclass_fields__.values()}
    filtered = {k: v for k, v in data.items() if k in fieldnames}
    return dc_class(**filtered)


def default_subtitle_tools_dict() -> dict[str, Any]:
    """返回 V3 subtitle_tools 默认结构。"""

    return asdict(SubtitleToolsConfig())


def _deep_fill_defaults(target: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """递归补齐默认值，不覆盖已存在字段。"""

    for key, default_value in defaults.items():
        if key not in target:
            target[key] = copy.deepcopy(default_value)
            continue

        existing = target[key]
        if isinstance(existing, dict) and isinstance(default_value, dict):
            _deep_fill_defaults(existing, default_value)
    return target


def _normalize_v3_config(raw_config: dict | None) -> dict[str, Any]:
    """规范化配置结构并补齐 v3 默认节点。"""

    normalized = copy.deepcopy(raw_config or {})
    # 兼容历史配置字段：当前实现不再识别/校验 config_version，直接忽略。
    normalized.pop("config_version", None)

    subtitle_tools = normalized.get("subtitle_tools")
    if not isinstance(subtitle_tools, dict):
        subtitle_tools = {}
    normalized["subtitle_tools"] = _deep_fill_defaults(subtitle_tools, default_subtitle_tools_dict())
    return normalized


def _parse_runtime_config(runtime_raw: dict | None) -> RuntimeConfig:
    """解析 runtime 配置。"""

    runtime_data = runtime_raw or {}
    if "workers" in runtime_data:
        raise ValueError("配置项 runtime.workers 已移除，请改用 runtime.pipeline.extract_workers/transcribe_workers/write_workers")

    runtime_config = _dict_to_dataclass(RuntimeConfig, runtime_data)
    runtime_config.pipeline = _dict_to_dataclass(PipelineConfig, runtime_data.get("pipeline"))

    return runtime_config


def _parse_subtitle_tools_config(raw: dict | None) -> SubtitleToolsConfig:
    """解析 subtitle_tools 节点。"""

    subtitle_tools_raw = raw or {}
    return SubtitleToolsConfig(
        translation=_dict_to_dataclass(TranslationConfig, subtitle_tools_raw.get("translation")),
        alignment=_dict_to_dataclass(AlignmentConfig, subtitle_tools_raw.get("alignment")),
        timing=_dict_to_dataclass(TimingConfig, subtitle_tools_raw.get("timing")),
        convert=_dict_to_dataclass(ConvertConfig, subtitle_tools_raw.get("convert")),
        video_output=_dict_to_dataclass(VideoOutputConfig, subtitle_tools_raw.get("video_output")),
        extract=_dict_to_dataclass(ExtractConfig, subtitle_tools_raw.get("extract")),
        output_naming=_dict_to_dataclass(OutputNamingConfig, subtitle_tools_raw.get("output_naming")),
    )


def load_config(config_path: str | Path) -> AppConfig:
    """从 YAML 文件加载配置。"""

    path = Path(config_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    resolved_path = path.resolve()

    with open(resolved_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    normalized = _normalize_v3_config(raw)
    runtime_raw = normalized.get("runtime") or {}

    config = AppConfig(
        model=_dict_to_dataclass(ModelConfig, normalized.get("model")),
        input=_dict_to_dataclass(InputConfig, normalized.get("input")),
        output=_dict_to_dataclass(OutputConfig, normalized.get("output")),
        runtime=_parse_runtime_config(runtime_raw),
        state=_dict_to_dataclass(StateConfig, normalized.get("state")),
        transcribe=_dict_to_dataclass(TranscribeConfig, normalized.get("transcribe")),
        audio_extraction=_dict_to_dataclass(AudioExtractionConfig, normalized.get("audio_extraction")),
        subtitle_format=_dict_to_dataclass(SubtitleFormatConfig, normalized.get("subtitle_format")),
        subtitle_tools=_parse_subtitle_tools_config(normalized.get("subtitle_tools")),
        config_file_path=str(resolved_path),
    )

    resolve_paths(config, resolved_path)
    validate_config(config)
    logger.debug("配置加载成功: %s", resolved_path)
    return config


def resolve_paths(config: AppConfig, config_file_path: str | Path) -> AppConfig:
    """将配置中的相对路径归一化为绝对路径（基于配置文件目录）。"""

    base_dir = Path(config_file_path).expanduser().resolve().parent

    config.input.root = _resolve_path(config.input.root, base_dir)

    if config.output.root:
        config.output.root = _resolve_path(config.output.root, base_dir)

    if config.model.path and config.model.path.lower() != "auto":
        config.model.path = _resolve_path(config.model.path, base_dir)

    if config.runtime.temp_dir:
        config.runtime.temp_dir = _resolve_path(config.runtime.temp_dir, base_dir)

    if config.runtime.ffmpeg_path and config.runtime.ffmpeg_path.lower() != "auto":
        config.runtime.ffmpeg_path = _resolve_path(config.runtime.ffmpeg_path, base_dir)

    burn_font = (config.subtitle_tools.video_output.burn_font or "").strip()
    if burn_font:
        config.subtitle_tools.video_output.burn_font = _resolve_path(burn_font, base_dir)

    state_db_path = (config.state.db_path or "").strip()
    if state_db_path:
        if state_db_path.lower() == "auto":
            config.state.db_path = str((base_dir / ".batchsub-state.db").resolve())
        else:
            config.state.db_path = _resolve_path(state_db_path, base_dir)

    return config


def _resolve_path(value: str, base_dir: Path) -> str:
    expanded = os.path.expandvars(value.strip())
    path = Path(expanded).expanduser()
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    else:
        path = path.resolve()
    return str(path)


def _parse_worker_value(value: Any, field_name: str) -> int | None:
    if isinstance(value, str) and value.lower() == "auto":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} 必须是 auto 或正整数，当前值: {value}") from None

    if parsed <= 0:
        raise ValueError(f"{field_name} 必须大于 0，当前值: {value}")
    return parsed


def validate_config(config: AppConfig) -> None:
    """校验配置合法性。"""

    model_path = (config.model.path or "").strip().lower()
    if not model_path:
        raise ValueError("model.path 不能为空，可设置为 auto 或显式路径")

    if not config.input.root:
        raise ValueError("input.root 不能为空，请指定视频输入目录")

    if config.output.mode not in ("source_dir", "root_dir"):
        raise ValueError(f"output.mode 不合法: {config.output.mode}，应为 source_dir 或 root_dir")

    if config.output.mode == "root_dir" and not config.output.root:
        raise ValueError("output.mode 为 root_dir 时，output.root 不能为空")

    if config.output.overwrite not in ("skip", "force", "backup"):
        raise ValueError(f"output.overwrite 不合法: {config.output.overwrite}")

    if config.model.device not in ("auto", "cuda", "cpu"):
        raise ValueError(f"model.device 不合法: {config.model.device}")

    if config.model.compute_type not in ("auto", "float16", "int8"):
        raise ValueError(f"model.compute_type 不合法: {config.model.compute_type}")

    if config.runtime.compute_fallback_policy not in ("auto", "strict", "memory_adaptive"):
        raise ValueError(
            "runtime.compute_fallback_policy 不合法，应为 auto | strict | memory_adaptive"
        )

    ffmpeg_path = (config.runtime.ffmpeg_path or "").strip().lower()
    if not ffmpeg_path:
        raise ValueError("runtime.ffmpeg_path 不能为空，可设置为 auto 或显式路径")

    state_db = (config.state.db_path or "").strip().lower()
    if config.state.enabled and not state_db:
        raise ValueError("state.db_path 不能为空，可设置为 auto 或显式路径")

    pipeline = config.runtime.pipeline
    _parse_worker_value(pipeline.extract_workers, "runtime.pipeline.extract_workers")
    _parse_worker_value(pipeline.transcribe_workers, "runtime.pipeline.transcribe_workers")
    _parse_worker_value(pipeline.write_workers, "runtime.pipeline.write_workers")

    if int(pipeline.queue_size) <= 0:
        raise ValueError("runtime.pipeline.queue_size 必须大于 0")

    if not isinstance(config.runtime.gpu_affinity, list):
        raise ValueError("runtime.gpu_affinity 必须是整数列表")
    for gpu_id in config.runtime.gpu_affinity:
        if not isinstance(gpu_id, int) or gpu_id < 0:
            raise ValueError("runtime.gpu_affinity 仅支持非负整数")

    if config.subtitle_tools.alignment.mode not in ("rule", "llm", "hybrid"):
        raise ValueError("subtitle_tools.alignment.mode 必须是 rule|llm|hybrid")

    if config.subtitle_tools.video_output.default_mode not in ("mux", "burn"):
        raise ValueError("subtitle_tools.video_output.default_mode 必须是 mux|burn")

    if int(config.subtitle_tools.translation.batch_token_limit) <= 0:
        raise ValueError("subtitle_tools.translation.batch_token_limit 必须大于 0")

    if int(config.subtitle_tools.translation.request_timeout_sec) <= 0:
        raise ValueError("subtitle_tools.translation.request_timeout_sec 必须大于 0")


def merge_cli_overrides(config: AppConfig, args) -> AppConfig:
    """将 CLI 参数覆盖到配置。"""

    if getattr(args, "input", None):
        config.input.root = str(Path(args.input).expanduser().resolve())

    if getattr(args, "output_root", None):
        config.output.mode = "root_dir"
        config.output.root = str(Path(args.output_root).expanduser().resolve())

    if getattr(args, "force", False):
        config.output.overwrite = "force"

    if getattr(args, "extract_workers", None):
        config.runtime.pipeline.extract_workers = str(args.extract_workers)

    if getattr(args, "transcribe_workers", None):
        config.runtime.pipeline.transcribe_workers = str(args.transcribe_workers)

    if getattr(args, "write_workers", None):
        config.runtime.pipeline.write_workers = str(args.write_workers)

    if getattr(args, "gpu_affinity", None) is not None:
        config.runtime.gpu_affinity = list(args.gpu_affinity)

    if getattr(args, "state_db", None):
        config.state.db_path = str(Path(args.state_db).expanduser().resolve())

    return config


def save_config_file(
    config: AppConfig,
    output_path: str | Path | None = None,
    *,
    create_backup: bool = True,
) -> tuple[Path, Path | None]:
    """将配置写回 YAML，可选自动备份旧文件。"""

    raw_target = output_path or config.config_file_path
    if not raw_target:
        raise ValueError("未指定配置保存路径")

    target = Path(raw_target).expanduser().resolve()
    backup_path: Path | None = None
    if create_backup and target.exists():
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        backup_path = target.with_name(f"{target.name}.bak.{timestamp}")
        shutil.copy2(target, backup_path)

    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        yaml.safe_dump(config.to_dict(), f, allow_unicode=True, sort_keys=False)
    return target, backup_path


