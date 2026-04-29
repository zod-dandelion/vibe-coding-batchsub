"""并发调度模块。"""

from __future__ import annotations

import hashlib
import logging
import multiprocessing as mp
import os
import queue
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor, TimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .controller import BatchController
from .config import AppConfig
from .events import Event
from .ffmpeg_io import cleanup_stale_temp_files, cleanup_temp_audio, extract_audio
from .report import write_performance_report, write_run_summary
from .state_store import StateStore, build_fingerprint
from .subtitle_convert import normalize_format
from .subtitle_io import from_transcribe_segments
from .transcriber import (
    GpuRuntimeError,
    TranscribeResult,
    get_cuda_device_count,
    init_transcribe_worker,
    resolve_device,
    resolve_gpu_affinity,
    transcribe_audio_in_worker,
)
from .writer import get_output_path
from .writer_registry import create_default_writer_registry

logger = logging.getLogger(__name__)


@dataclass
class TaskResult:
    """单个视频处理结果。"""

    video_path: Path
    success: bool
    error_message: str = ""
    duration_seconds: float = 0.0
    segments_count: int = 0
    output_path: Optional[Path] = None


@dataclass
class VideoTask:
    """流水线内传递的视频任务描述。"""

    video_path: Path
    index: int
    total: int
    attempt: int
    attempt_started_at: float


@dataclass
class ExtractedTask:
    """已完成音频提取、等待转写的任务载荷。"""

    task: VideoTask
    audio_path: Path


@dataclass
class TranscribedTask:
    """已完成转写、等待写入输出的任务载荷。"""

    task: VideoTask
    audio_path: Path
    result: TranscribeResult


@dataclass
class PipelineMetrics:
    """记录三段流水线耗时与并发峰值。"""

    extract_durations: list[float] = field(default_factory=list)
    transcribe_durations: list[float] = field(default_factory=list)
    write_durations: list[float] = field(default_factory=list)
    active_tasks: int = 0
    peak_inflight: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def enter_stage(self) -> None:
        """记录有一个任务进入流水线执行区。"""

        with self.lock:
            self.active_tasks += 1
            if self.active_tasks > self.peak_inflight:
                self.peak_inflight = self.active_tasks

    def leave_stage(self) -> None:
        """记录有一个任务离开流水线执行区。"""

        with self.lock:
            self.active_tasks = max(0, self.active_tasks - 1)

    def add_extract(self, duration: float) -> None:
        """累计提取阶段耗时样本。"""

        with self.lock:
            self.extract_durations.append(duration)

    def add_transcribe(self, duration: float) -> None:
        """累计转写阶段耗时样本。"""

        with self.lock:
            self.transcribe_durations.append(duration)

    def add_write(self, duration: float) -> None:
        """累计写入阶段耗时样本。"""

        with self.lock:
            self.write_durations.append(duration)


def _safe_cpu_count() -> int:
    return max(1, int(os.cpu_count() or 1))


def get_default_extract_workers() -> int:
    """I/O 密集提取阶段默认并发。"""

    return min(12, _safe_cpu_count())


def get_default_transcribe_workers(device: str, gpu_affinity: list[int]) -> int:
    """转写阶段默认并发。"""

    if device == "cuda":
        if gpu_affinity:
            return max(1, len(gpu_affinity))

        detected = get_cuda_device_count()
        if detected > 0:
            return detected

    return max(1, _safe_cpu_count() // 2)


def get_default_write_workers(transcribe_workers: int) -> int:
    """写入阶段默认并发。"""

    return max(3, transcribe_workers)


def _resolve_worker_value(value: str | int, default_value: int, field_name: str) -> int:
    if isinstance(value, str) and value.lower() == "auto":
        return default_value

    try:
        parsed = int(value)
    except (TypeError, ValueError):
        logger.warning("%s 配置无效: %s，回退默认值 %d", field_name, value, default_value)
        return default_value

    if parsed <= 0:
        logger.warning("%s 配置必须大于 0，当前值 %s，回退默认值 %d", field_name, value, default_value)
        return default_value

    return parsed


def resolve_pipeline_workers(config: AppConfig, device: str) -> tuple[int, int, int, int, list[int]]:
    """解析三段流水线 worker 参数。"""

    gpu_affinity = resolve_gpu_affinity(config)
    pipeline = config.runtime.pipeline

    transcribe_default = get_default_transcribe_workers(device, gpu_affinity)
    transcribe_workers = _resolve_worker_value(
        pipeline.transcribe_workers,
        transcribe_default,
        "runtime.pipeline.transcribe_workers",
    )

    extract_workers = _resolve_worker_value(
        pipeline.extract_workers,
        get_default_extract_workers(),
        "runtime.pipeline.extract_workers",
    )

    write_workers = _resolve_worker_value(
        pipeline.write_workers,
        get_default_write_workers(transcribe_workers),
        "runtime.pipeline.write_workers",
    )

    queue_size = int(pipeline.queue_size)
    if queue_size <= 0:
        queue_size = extract_workers + transcribe_workers

    return extract_workers, transcribe_workers, write_workers, queue_size, gpu_affinity


def _compute_stage_timeouts(config: AppConfig) -> tuple[float, float, float]:
    total = float(config.runtime.timeout_per_file)
    timeout_extract = max(1.0, total * 0.2)
    timeout_transcribe = max(1.0, total * 0.7)
    timeout_write = max(1.0, total * 0.1)
    return timeout_extract, timeout_transcribe, timeout_write


def _remaining_timeout(task: VideoTask, timeout_per_file: float) -> float:
    elapsed = time.monotonic() - task.attempt_started_at
    return timeout_per_file - elapsed


def _transcribe_pool_probe() -> bool:
    return True


def _build_transcribe_pool(
    config: AppConfig,
    transcribe_workers: int,
    gpu_affinity: list[int],
) -> tuple[ProcessPoolExecutor, int]:
    """构建可用的转写进程池，必要时自动降级 worker 数。"""

    policy = config.runtime.compute_fallback_policy
    workers = max(1, transcribe_workers)

    while workers > 0:
        pool: ProcessPoolExecutor | None = None
        try:
            pool = ProcessPoolExecutor(
                max_workers=workers,
                mp_context=mp.get_context("spawn"),
                initializer=init_transcribe_worker,
                initargs=(config, gpu_affinity),
            )

            probes = [pool.submit(_transcribe_pool_probe) for _ in range(workers)]
            for future in probes:
                future.result(timeout=90)

            return pool, workers
        except Exception as exc:
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)

            if workers == 1 or policy == "strict":
                raise GpuRuntimeError(f"转写进程池初始化失败: {exc}") from exc

            workers -= 1
            logger.warning("转写进程池初始化失败，降级 transcribe_workers=%d 后重试：%s", workers, exc)

    raise GpuRuntimeError("转写进程池初始化失败，未找到可用 worker")


def _build_failure(task: VideoTask, error_message: str) -> TaskResult:
    return TaskResult(
        video_path=task.video_path,
        success=False,
        error_message=error_message,
        duration_seconds=max(0.0, time.monotonic() - task.attempt_started_at),
    )


def _build_config_hash(config: AppConfig) -> str:
    if not config.config_file_path:
        return hashlib.sha256(repr(config).encode("utf-8")).hexdigest()[:16]
    try:
        return hashlib.sha256(Path(config.config_file_path).read_bytes()).hexdigest()[:16]
    except OSError:
        return hashlib.sha256(repr(config).encode("utf-8")).hexdigest()[:16]


def _try_fingerprint(video_path: Path) -> str | None:
    try:
        stat = video_path.stat()
    except OSError:
        return None
    return build_fingerprint(video_path, stat.st_size, stat.st_mtime_ns)


@dataclass
class _BatchRunContext:
    """封装单次批处理运行的共享状态与辅助操作。"""

    config: AppConfig
    controller: BatchController
    state_store: StateStore | None
    event_publisher: object | None
    run_id: str
    timeout_per_file: float
    timeout_extract: float
    timeout_transcribe: float
    timeout_write: float
    max_retries: int
    metrics: PipelineMetrics
    extract_queue: queue.Queue[VideoTask | object]
    transcribe_queue: queue.Queue[ExtractedTask | object]
    write_queue: queue.Queue[TranscribedTask | object]
    sentinel: object
    writer_registry: object
    event_log: list[Event] = field(default_factory=list)
    results: list[TaskResult] = field(default_factory=list)
    result_lock: threading.Lock = field(default_factory=threading.Lock)
    fingerprints: dict[Path, str] = field(default_factory=dict)

    def publish(self, event_type: str, payload: dict) -> None:
        """发布调度事件，并尽量同步转发到外部发布器。"""

        event = Event(type=event_type, payload=payload)
        self.event_log.append(event)
        if self.event_publisher is None or not hasattr(self.event_publisher, "publish"):
            return
        try:
            self.event_publisher.publish(event)
        except Exception:
            logger.debug("发布事件失败: %s", event_type)

    def append_result(self, result: TaskResult) -> None:
        """线程安全地收集单文件结果。"""

        with self.result_lock:
            self.results.append(result)

    def update_state(
        self,
        task: VideoTask,
        status: str,
        *,
        output_path: Path | None = None,
        error_message: str | None = None,
    ) -> None:
        """将任务阶段同步写入状态库。"""

        if self.state_store is None or not self.run_id:
            return
        fingerprint = self.fingerprints.get(task.video_path)
        if not fingerprint:
            return
        try:
            self.state_store.upsert_file(
                run_id=self.run_id,
                video_path=str(task.video_path.resolve()),
                fingerprint=fingerprint,
                status=status,
                attempt=task.attempt,
                output_path=str(output_path.resolve()) if output_path else None,
                error_message=error_message,
            )
        except Exception as exc:
            logger.debug("写入状态库失败: %s", exc)

    def mark_stopped(self, task: VideoTask, audio_path: Path | None = None) -> None:
        """在控制器已停止时清理现场并记录跳过事件。"""

        cleanup_temp_audio(audio_path)
        self.update_state(task, "stopped")
        self.publish(
            "task_skipped",
            {
                "video": str(task.video_path.name),
                "reason": "stopped",
                "index": task.index,
                "total": task.total,
            },
        )

    def schedule_retry_or_fail(
        self,
        task: VideoTask,
        error_message: str,
        audio_path: Path | None = None,
    ) -> None:
        """根据重试策略决定重新入队或最终失败。"""

        cleanup_temp_audio(audio_path)

        if self.controller.is_stopped():
            self.mark_stopped(task)
            return

        if task.attempt < self.max_retries:
            retry_task = VideoTask(
                video_path=task.video_path,
                index=task.index,
                total=task.total,
                attempt=task.attempt + 1,
                attempt_started_at=time.monotonic(),
            )
            logger.warning(
                "任务失败，准备重试(%d/%d): %s - %s",
                retry_task.attempt,
                self.max_retries,
                task.video_path.name,
                error_message,
            )
            self.update_state(retry_task, "pending", error_message=error_message)
            self.extract_queue.put(retry_task)
            return

        self.append_result(_build_failure(task, error_message))
        self.update_state(task, "failed", error_message=error_message)
        self.publish(
            "task_failed",
            {
                "video": str(task.video_path.name),
                "error": error_message,
                "attempt": task.attempt,
                "index": task.index,
                "total": task.total,
            },
        )
        if not self.config.runtime.continue_on_error:
            self.controller.stop()


def _build_requested_formats(config: AppConfig) -> list[str]:
    """规范化并去重输出格式列表。"""

    requested_formats = [
        normalize_format(str(fmt))
        for fmt in list(config.output.formats or ["srt"])
        if str(fmt).strip()
    ]
    if not requested_formats:
        requested_formats = ["srt"]
    return list(dict.fromkeys(requested_formats))


def _extract_worker_loop(ctx: _BatchRunContext) -> None:
    """执行提取阶段 worker。"""

    while True:
        ctx.controller.wait_if_paused(timeout=0.2)
        try:
            item = ctx.extract_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        if item is ctx.sentinel:
            ctx.extract_queue.task_done()
            return

        task = item
        if ctx.controller.is_stopped():
            ctx.mark_stopped(task)
            ctx.extract_queue.task_done()
            continue

        ctx.metrics.enter_stage()
        started = time.monotonic()
        try:
            ctx.update_state(task, "extracting")
            remaining = _remaining_timeout(task, ctx.timeout_per_file)
            if remaining <= 0:
                ctx.schedule_retry_or_fail(task, "任务总超时（提取阶段前）")
                continue

            stage_timeout = int(min(ctx.timeout_extract, remaining))
            audio_path = extract_audio(task.video_path, ctx.config, timeout=stage_timeout)
            if audio_path is None:
                ctx.schedule_retry_or_fail(task, "音频提取失败或视频无音轨")
                continue

            ctx.transcribe_queue.put(ExtractedTask(task=task, audio_path=audio_path))
            ctx.publish(
                "stage_done",
                {
                    "video": str(task.video_path.name),
                    "stage": "extract",
                    "duration": time.monotonic() - started,
                    "index": task.index,
                    "total": task.total,
                },
            )
        except Exception as exc:
            ctx.schedule_retry_or_fail(task, f"提取阶段异常: {exc}")
        finally:
            ctx.metrics.add_extract(time.monotonic() - started)
            ctx.metrics.leave_stage()
            ctx.extract_queue.task_done()


def _transcribe_worker_loop(ctx: _BatchRunContext, pool: ProcessPoolExecutor) -> None:
    """执行转写阶段 worker。"""

    while True:
        ctx.controller.wait_if_paused(timeout=0.2)
        try:
            item = ctx.transcribe_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        if item is ctx.sentinel:
            ctx.transcribe_queue.task_done()
            return

        payload = item
        if ctx.controller.is_stopped():
            ctx.mark_stopped(payload.task, payload.audio_path)
            ctx.transcribe_queue.task_done()
            continue

        ctx.metrics.enter_stage()
        started = time.monotonic()
        try:
            ctx.update_state(payload.task, "transcribing")
            remaining = _remaining_timeout(payload.task, ctx.timeout_per_file)
            if remaining <= 0:
                ctx.schedule_retry_or_fail(
                    payload.task,
                    "任务总超时（转写阶段前）",
                    payload.audio_path,
                )
                continue

            stage_timeout = min(ctx.timeout_transcribe, remaining)
            future = pool.submit(
                transcribe_audio_in_worker,
                str(payload.audio_path),
                ctx.config,
            )
            try:
                result = future.result(timeout=stage_timeout)
            except TimeoutError:
                future.cancel()
                ctx.schedule_retry_or_fail(payload.task, "转写阶段超时", payload.audio_path)
                continue

            if result is None or not result.segments:
                ctx.schedule_retry_or_fail(
                    payload.task,
                    "转写失败或无识别结果",
                    payload.audio_path,
                )
                continue

            ctx.write_queue.put(
                TranscribedTask(
                    task=payload.task,
                    audio_path=payload.audio_path,
                    result=result,
                )
            )
            ctx.publish(
                "stage_done",
                {
                    "video": str(payload.task.video_path.name),
                    "stage": "transcribe",
                    "duration": time.monotonic() - started,
                    "index": payload.task.index,
                    "total": payload.task.total,
                },
            )
        except Exception as exc:
            ctx.schedule_retry_or_fail(payload.task, f"转写阶段异常: {exc}", payload.audio_path)
        finally:
            ctx.metrics.add_transcribe(time.monotonic() - started)
            ctx.metrics.leave_stage()
            ctx.transcribe_queue.task_done()


def _write_worker_loop(ctx: _BatchRunContext) -> None:
    """执行写入阶段 worker。"""

    while True:
        ctx.controller.wait_if_paused(timeout=0.2)
        try:
            item = ctx.write_queue.get(timeout=0.2)
        except queue.Empty:
            continue

        if item is ctx.sentinel:
            ctx.write_queue.task_done()
            return

        payload = item
        if ctx.controller.is_stopped():
            ctx.mark_stopped(payload.task, payload.audio_path)
            ctx.write_queue.task_done()
            continue

        ctx.metrics.enter_stage()
        started = time.monotonic()
        try:
            ctx.update_state(payload.task, "writing")
            remaining = _remaining_timeout(payload.task, ctx.timeout_per_file)
            if remaining <= 0:
                ctx.schedule_retry_or_fail(
                    payload.task,
                    "任务总超时（写入阶段前）",
                    payload.audio_path,
                )
                continue

            if ctx.timeout_write > remaining:
                ctx.schedule_retry_or_fail(payload.task, "写入阶段超时", payload.audio_path)
                continue

            entries = from_transcribe_segments(
                payload.result.segments,
                language=payload.result.language,
            )
            requested_formats = _build_requested_formats(ctx.config)

            first_output_path: Path | None = None
            first_success_path: Path | None = None
            skipped_reasons: list[str] = []
            write_error: str | None = None

            for fmt in requested_formats:
                output_path = get_output_path(payload.task.video_path, ctx.config, fmt)
                if first_output_path is None:
                    first_output_path = output_path

                write_result = ctx.writer_registry.write(fmt, entries, output_path, ctx.config)
                if write_result.status == "error":
                    write_error = write_result.message or f"{fmt} 写入失败"
                    break

                if write_result.status == "success":
                    if first_success_path is None:
                        first_success_path = output_path
                    continue

                if write_result.status == "skipped":
                    reason = write_result.message or f"{fmt} 已跳过"
                    skipped_reasons.append(f"{fmt}: {reason}")

            if write_error is not None:
                ctx.schedule_retry_or_fail(payload.task, write_error, payload.audio_path)
                continue

            if first_success_path is None:
                reason_text = "；".join(skipped_reasons) or "所有输出均被跳过"
                ctx.update_state(
                    payload.task,
                    "skipped",
                    output_path=first_output_path,
                    error_message=reason_text,
                )
                ctx.publish(
                    "task_skipped",
                    {
                        "video": str(payload.task.video_path.name),
                        "reason": reason_text,
                        "index": payload.task.index,
                        "total": payload.task.total,
                    },
                )
                cleanup_temp_audio(payload.audio_path)
                continue

            duration = max(0.0, time.monotonic() - payload.task.attempt_started_at)
            ctx.append_result(
                TaskResult(
                    video_path=payload.task.video_path,
                    success=True,
                    duration_seconds=duration,
                    segments_count=len(entries),
                    output_path=first_success_path,
                )
            )
            ctx.update_state(payload.task, "succeeded", output_path=first_success_path)
            ctx.publish(
                "task_done",
                {
                    "video": str(payload.task.video_path.name),
                    "segments": len(entries),
                    "duration": duration,
                    "output": str(first_success_path),
                    "index": payload.task.index,
                    "total": payload.task.total,
                },
            )
            cleanup_temp_audio(payload.audio_path)
            ctx.publish(
                "stage_done",
                {
                    "video": str(payload.task.video_path.name),
                    "stage": "write",
                    "duration": time.monotonic() - started,
                    "index": payload.task.index,
                    "total": payload.task.total,
                },
            )
        except Exception as exc:
            ctx.schedule_retry_or_fail(payload.task, f"写入阶段异常: {exc}", payload.audio_path)
        finally:
            ctx.metrics.add_write(time.monotonic() - started)
            ctx.metrics.leave_stage()
            ctx.write_queue.task_done()


def run_batch(
    config: AppConfig,
    videos: List[Path],
    controller: BatchController | None = None,
    state_store: StateStore | None = None,
    event_publisher: object | None = None,
) -> List[TaskResult]:
    """执行批处理任务（三段流水线并发）。"""

    if not videos:
        return []

    ctrl = controller or BatchController()
    batch_started_at = time.monotonic()
    run_id = ""
    if state_store is not None:
        run_id = state_store.start_run(config_hash=_build_config_hash(config))

    device = resolve_device(config.model.device)
    extract_workers, transcribe_workers, write_workers, queue_size, gpu_affinity = (
        resolve_pipeline_workers(config, device)
    )

    logger.info(
        "流水线并发参数: extract=%d, transcribe=%d, write=%d, queue=%d, device=%s, gpu_affinity=%s",
        extract_workers,
        transcribe_workers,
        write_workers,
        queue_size,
        device,
        gpu_affinity if gpu_affinity else "auto",
    )

    timeout_per_file = float(config.runtime.timeout_per_file)
    timeout_extract, timeout_transcribe, timeout_write = _compute_stage_timeouts(config)
    max_retries = max(1, int(config.runtime.retry_on_failure))

    metrics = PipelineMetrics()
    extract_queue: queue.Queue[VideoTask | object] = queue.Queue(maxsize=queue_size)
    transcribe_queue: queue.Queue[ExtractedTask | object] = queue.Queue(maxsize=queue_size)
    write_queue: queue.Queue[TranscribedTask | object] = queue.Queue(maxsize=queue_size)
    sentinel = object()
    ctx = _BatchRunContext(
        config=config,
        controller=ctrl,
        state_store=state_store,
        event_publisher=event_publisher,
        run_id=run_id,
        timeout_per_file=timeout_per_file,
        timeout_extract=timeout_extract,
        timeout_transcribe=timeout_transcribe,
        timeout_write=timeout_write,
        max_retries=max_retries,
        metrics=metrics,
        extract_queue=extract_queue,
        transcribe_queue=transcribe_queue,
        write_queue=write_queue,
        sentinel=sentinel,
        writer_registry=create_default_writer_registry(),
    )
    ctx.publish("batch_started", {"total": len(videos), "run_id": run_id})

    pool = None
    actual_transcribe_workers = transcribe_workers
    try:
        pool, actual_transcribe_workers = _build_transcribe_pool(config, transcribe_workers, gpu_affinity)
        if actual_transcribe_workers != transcribe_workers:
            logger.warning("transcribe_workers 自动降级为 %d", actual_transcribe_workers)

        extract_threads = [
            threading.Thread(target=_extract_worker_loop, args=(ctx,), daemon=True)
            for _ in range(extract_workers)
        ]
        transcribe_threads = [
            threading.Thread(
                target=_transcribe_worker_loop,
                args=(ctx, pool),
                daemon=True,
            )
            for _ in range(actual_transcribe_workers)
        ]
        write_threads = [
            threading.Thread(target=_write_worker_loop, args=(ctx,), daemon=True)
            for _ in range(write_workers)
        ]

        for thread in extract_threads + transcribe_threads + write_threads:
            thread.start()

        for idx, video in enumerate(videos, start=1):
            if ctrl.is_stopped():
                break
            task = VideoTask(
                video_path=video,
                index=idx,
                total=len(videos),
                attempt=1,
                attempt_started_at=time.monotonic(),
            )
            ctx.fingerprints[video] = _try_fingerprint(video) or ""
            ctx.update_state(task, "pending")
            ctx.publish("task_started", {"video": str(video.name), "index": idx, "total": len(videos)})
            extract_queue.put(task)

        extract_queue.join()
        for _ in transcribe_threads:
            transcribe_queue.put(sentinel)

        transcribe_queue.join()
        for _ in write_threads:
            write_queue.put(sentinel)

        write_queue.join()
        for _ in extract_threads:
            extract_queue.put(sentinel)

        for thread in extract_threads + transcribe_threads + write_threads:
            thread.join(timeout=1)
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)

        stale_temp_dir = Path(config.runtime.temp_dir) if config.runtime.temp_dir else Path(tempfile.gettempdir())
        cleanup_stale_temp_files(stale_temp_dir, max_age_hours=24)

    with ctx.result_lock:
        final_results = list(ctx.results)

    succeeded_count = sum(1 for item in final_results if item.success)
    failed_count = sum(1 for item in final_results if not item.success)
    skipped_files = [
        event.payload.get("video", "")
        for event in ctx.event_log
        if event.type == "task_skipped"
    ]
    batch_duration = max(0.0, time.monotonic() - batch_started_at)
    ctx.publish(
        "batch_done",
        {
            "total": len(videos),
            "succeeded": succeeded_count,
            "failed": failed_count,
            "skipped": len(skipped_files),
            "duration": batch_duration,
            "peak_inflight": ctx.metrics.peak_inflight,
        },
    )

    if state_store is not None and run_id:
        run_status = "completed"
        if ctrl.is_stopped():
            run_status = "stopped"
        elif failed_count > 0:
            run_status = "failed"
        state_store.finish_run(run_id, run_status)

    write_performance_report(ctx.metrics, final_results, skipped_files=skipped_files)
    write_run_summary(ctx.event_log)
    final_results.sort(key=lambda item: item.video_path.as_posix())
    return final_results
