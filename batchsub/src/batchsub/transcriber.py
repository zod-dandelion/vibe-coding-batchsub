"""语音转写模块（Faster-Whisper）。"""

from __future__ import annotations

import logging
import multiprocessing
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .config import AppConfig
from .runtime_env import prepare_cuda_runtime, resolve_model_path

logger = logging.getLogger(__name__)


class GpuRuntimeError(RuntimeError):
    """GPU 运行时错误，可在 CLI 层触发降级。"""


@dataclass
class TranscribeSegment:
    """转写片段。"""

    start: float
    end: float
    text: str


@dataclass
class TranscribeResult:
    """转写结果。"""

    segments: List[TranscribeSegment]
    language: str
    language_probability: float
    duration: float


_WORKER_MODEL = None


def _has_cuda_device_via_torch() -> bool:
    try:
        import torch

        return torch.cuda.is_available()
    except ImportError:
        return False


def _has_cuda_device_via_ctranslate2() -> bool:
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def get_cuda_device_count() -> int:
    """返回可见 CUDA 设备数量。"""

    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def resolve_gpu_affinity(config: AppConfig) -> list[int]:
    """解析 GPU 亲和配置。"""

    configured = list(config.runtime.gpu_affinity)
    if configured:
        return configured

    detected = get_cuda_device_count()
    if detected <= 0:
        return []
    return list(range(detected))


def resolve_device(device_config: str) -> str:
    """解析设备配置。"""

    if device_config != "auto":
        return device_config

    if _has_cuda_device_via_torch() or _has_cuda_device_via_ctranslate2():
        return "cuda"
    return "cpu"


def resolve_compute_type(compute_config: str, device: str) -> str:
    """解析计算类型。"""

    if compute_config != "auto":
        return compute_config
    return "float16" if device == "cuda" else "int8"


def _describe_load_error(exc: Exception) -> str:
    message = str(exc).lower()
    if "cuda" in message:
        return "CUDA 不可用"
    if "out of memory" in message or "cudnn" in message or "memory" in message:
        return "显存不足"
    return "模型加载失败"


def _build_compute_attempts(config: AppConfig, device: str) -> list[str]:
    base = resolve_compute_type(config.model.compute_type, device)
    policy = config.runtime.compute_fallback_policy

    attempts = [base]
    if device == "cuda" and policy in ("auto", "memory_adaptive") and base != "int8":
        attempts.append("int8")

    unique: list[str] = []
    for item in attempts:
        if item not in unique:
            unique.append(item)
    return unique


def load_model_with_fallback(config: AppConfig):
    """按策略加载模型，必要时降级计算精度。"""

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ImportError("faster-whisper 未安装，请执行: pip install faster-whisper>=1.0.0") from exc

    model_path = resolve_model_path(config)
    device = resolve_device(config.model.device)

    if device == "cuda" and not prepare_cuda_runtime():
        raise GpuRuntimeError(
            "CUDA 12 运行库不可用，无法使用 GPU。请安装 CUDA 12.x 或切换 model.device=cpu。"
        )

    policy = config.runtime.compute_fallback_policy
    attempts = _build_compute_attempts(config, device)

    last_error: Exception | None = None
    for compute_type in attempts:
        logger.info("加载模型: %s (device=%s, compute_type=%s)", model_path, device, compute_type)
        try:
            model = WhisperModel(
                model_size_or_path=str(model_path),
                device=device,
                compute_type=compute_type,
            )
            logger.info("模型加载完成")
            return model
        except Exception as exc:
            last_error = exc
            reason = _describe_load_error(exc)
            logger.warning(
                "模型加载失败，失败类型=%s，策略=%s，compute_type=%s，错误=%s",
                reason,
                policy,
                compute_type,
                exc,
            )
            if policy == "strict":
                break

    if device == "cuda":
        raise GpuRuntimeError(f"GPU 模型初始化失败: {last_error}") from last_error
    raise RuntimeError(f"模型加载失败: {last_error}") from last_error


def load_model(config: AppConfig):
    """加载模型（兼容旧调用入口）。"""

    return load_model_with_fallback(config)


def _infer_worker_id() -> int:
    process = multiprocessing.current_process()
    identity = getattr(process, "_identity", ())
    if identity:
        return max(0, int(identity[0]) - 1)
    return 0


def init_transcribe_worker(config: AppConfig, gpu_affinity: list[int] | None = None) -> None:
    """转写进程池初始化：绑定 GPU 并加载模型。"""

    global _WORKER_MODEL

    worker_id = _infer_worker_id()
    affinity = list(gpu_affinity or [])
    if affinity:
        device_id = affinity[worker_id % len(affinity)]
        os.environ["CUDA_VISIBLE_DEVICES"] = str(device_id)
        logger.info("Worker %d 绑定 GPU %d", worker_id, device_id)

    _WORKER_MODEL = load_model_with_fallback(config)


def transcribe_audio_in_worker(audio_path: str, config: AppConfig) -> Optional[TranscribeResult]:
    """进程池工作函数：复用进程内模型实例执行转写。"""

    global _WORKER_MODEL

    if _WORKER_MODEL is None:
        _WORKER_MODEL = load_model_with_fallback(config)

    return transcribe_audio(_WORKER_MODEL, Path(audio_path), config)


def transcribe_audio(model, audio_path: Path, config: AppConfig) -> Optional[TranscribeResult]:
    """执行音频转写。"""

    tc = config.transcribe
    language = tc.language if tc.language != "auto" else None

    try:
        logger.debug(
            "开始转写: %s (language=%s, beam_size=%d, vad=%s)",
            audio_path.name,
            language or "auto",
            tc.beam_size,
            tc.vad_filter,
        )

        segments_iter, info = model.transcribe(
            str(audio_path),
            language=language,
            vad_filter=tc.vad_filter,
            beam_size=tc.beam_size,
            best_of=tc.best_of,
            temperature=tc.temperature,
            condition_on_previous_text=tc.condition_on_previous_text,
            initial_prompt=tc.initial_prompt if tc.initial_prompt else None,
        )

        segments: List[TranscribeSegment] = []
        for seg in segments_iter:
            segments.append(
                TranscribeSegment(
                    start=seg.start,
                    end=seg.end,
                    text=seg.text.strip(),
                )
            )

        detected_lang = info.language if info.language else "unknown"
        lang_prob = info.language_probability if info.language_probability else 0.0
        duration = info.duration if info.duration else 0.0

        logger.info(
            "转写完成: %d 片段, 语言=%s (%.1f%%), 时长=%.1fs",
            len(segments),
            detected_lang,
            lang_prob * 100,
            duration,
        )

        return TranscribeResult(
            segments=segments,
            language=detected_lang,
            language_probability=lang_prob,
            duration=duration,
        )
    except Exception as e:
        logger.error("转写失败: %s - %s", audio_path.name, e)
        return None
