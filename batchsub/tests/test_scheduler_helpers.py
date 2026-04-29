"""调度器辅助逻辑回归测试。"""

from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from batchsub.config import AppConfig
from batchsub.controller import BatchController
from batchsub.scheduler import (
    PipelineMetrics,
    VideoTask,
    _BatchRunContext,
    _build_requested_formats,
)


def _build_context(*, continue_on_error: bool = True, max_retries: int = 2) -> _BatchRunContext:
    """构造最小可用的调度上下文。"""

    config = AppConfig()
    config.runtime.continue_on_error = continue_on_error
    return _BatchRunContext(
        config=config,
        controller=BatchController(),
        state_store=None,
        event_publisher=None,
        run_id="",
        timeout_per_file=10.0,
        timeout_extract=2.0,
        timeout_transcribe=7.0,
        timeout_write=1.0,
        max_retries=max_retries,
        metrics=PipelineMetrics(),
        extract_queue=queue.Queue(),
        transcribe_queue=queue.Queue(),
        write_queue=queue.Queue(),
        sentinel=object(),
        writer_registry=object(),
        result_lock=threading.Lock(),
    )


def test_build_requested_formats_normalizes_and_deduplicates() -> None:
    """输出格式应被规范化、去重，并在空输入时回退到 srt。"""

    config = AppConfig()
    config.output.formats = ["SRT", " ass ", "srt", "", "VTT"]
    assert _build_requested_formats(config) == ["srt", "ass", "vtt"]

    config.output.formats = []
    assert _build_requested_formats(config) == ["srt"]


def test_schedule_retry_or_fail_requeues_next_attempt() -> None:
    """未到最大重试次数时，任务应回到提取队列并递增 attempt。"""

    ctx = _build_context(max_retries=3)
    task = VideoTask(
        video_path=Path("demo.mp4"),
        index=1,
        total=1,
        attempt=1,
        attempt_started_at=0.0,
    )
    ctx.schedule_retry_or_fail(task, "模拟失败")

    retry_task = ctx.extract_queue.get_nowait()
    assert isinstance(retry_task, VideoTask)
    assert retry_task.video_path == task.video_path
    assert retry_task.attempt == 2
    assert ctx.results == []


def test_schedule_retry_or_fail_marks_failure_and_stops_when_required() -> None:
    """达到最大重试次数后应记录失败，并在 fail-fast 模式下停止控制器。"""

    ctx = _build_context(continue_on_error=False, max_retries=1)
    task = VideoTask(
        video_path=Path("demo.mp4"),
        index=1,
        total=1,
        attempt=1,
        attempt_started_at=0.0,
    )
    ctx.schedule_retry_or_fail(task, "最终失败")

    assert len(ctx.results) == 1
    assert ctx.results[0].success is False
    assert ctx.controller.is_stopped() is True
    assert [event.type for event in ctx.event_log] == ["task_failed"]
