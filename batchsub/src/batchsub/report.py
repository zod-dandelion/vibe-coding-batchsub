"""批处理报告生成模块。"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Iterable

from .events import Event

logger = logging.getLogger(__name__)


def print_report(results: Iterable[object]) -> None:
    """输出批处理报告到控制台。"""

    results_list = list(results)
    if not results_list:
        print("\n=== 批处理报告 ===")
        print("没有处理任何文件。")
        return

    succeeded = [r for r in results_list if _get_attr(r, "success", False)]
    failed = [r for r in results_list if not _get_attr(r, "success", False)]
    total_duration = sum(float(_get_attr(r, "duration_seconds", 0.0)) for r in results_list)
    total_segments = sum(int(_get_attr(r, "segments_count", 0)) for r in results_list)

    print("\n" + "=" * 50)
    print("  批处理报告")
    print("=" * 50)
    print(f"\n  总计: {len(results_list)} 个文件")
    print(f"  成功: {len(succeeded)} 个")
    print(f"  失败: {len(failed)} 个")
    print(f"  总耗时: {_format_duration(total_duration)}")
    print(f"  总字幕条数: {total_segments}")

    if total_duration > 0 and results_list:
        avg = total_duration / len(results_list)
        print(f"  平均耗时: {_format_duration(avg)}/文件")

    if succeeded:
        print(f"\n  ── 成功 ({len(succeeded)}) ──")
        for r in succeeded:
            output_path = _get_attr(r, "output_path", None)
            out_name = output_path.name if output_path else "N/A"
            print(
                f"  ✓ {_get_attr(r, 'video_path').name} → {out_name} "
                f"({int(_get_attr(r, 'segments_count', 0))} 条, {_format_duration(float(_get_attr(r, 'duration_seconds', 0.0)))})"
            )

    if failed:
        print(f"\n  ── 失败 ({len(failed)}) ──")
        for r in failed:
            print(f"  ✗ {_get_attr(r, 'video_path').name}: {_get_attr(r, 'error_message', '')}")

    print("\n" + "=" * 50)


def generate_report_text(results: Iterable[object]) -> str:
    """生成报告文本（可用于写入文件）。"""

    results_list = list(results)
    succeeded = [r for r in results_list if _get_attr(r, "success", False)]
    failed = [r for r in results_list if not _get_attr(r, "success", False)]
    total_duration = sum(float(_get_attr(r, "duration_seconds", 0.0)) for r in results_list)

    lines = [
        "# 批处理报告",
        "",
        f"- 总计: {len(results_list)} 个文件",
        f"- 成功: {len(succeeded)} 个",
        f"- 失败: {len(failed)} 个",
        f"- 总耗时: {_format_duration(total_duration)}",
        "",
    ]

    if succeeded:
        lines.append("## 成功")
        for r in succeeded:
            output_path = _get_attr(r, "output_path", None)
            out_name = output_path.name if output_path else "N/A"
            lines.append(f"- ✓ {_get_attr(r, 'video_path').name} → {out_name} ({int(_get_attr(r, 'segments_count', 0))} 条)")

    if failed:
        lines.append("")
        lines.append("## 失败")
        for r in failed:
            lines.append(f"- ✗ {_get_attr(r, 'video_path').name}: {_get_attr(r, 'error_message', '')}")

    return "\n".join(lines)


def write_performance_report(
    metrics: object,
    results: Iterable[object],
    output_path: Path = Path("performance_report.json"),
    skipped_files: list[str] | None = None,
) -> None:
    """写入性能报告（兼容现有 performance_report.json 结构）。"""

    results_list = list(results)
    skipped = list(skipped_files or [])
    report = {
        "total_files": len(results_list),
        "success_files": sum(1 for item in results_list if _get_attr(item, "success", False)),
        "failed_files": sum(1 for item in results_list if not _get_attr(item, "success", False)),
        "skipped_files": skipped,
        "peak_inflight": int(_get_attr(metrics, "peak_inflight", 0)),
        "extract": {
            "count": len(_get_attr(metrics, "extract_durations", [])),
            "avg_seconds": _avg(_get_attr(metrics, "extract_durations", [])),
        },
        "transcribe": {
            "count": len(_get_attr(metrics, "transcribe_durations", [])),
            "avg_seconds": _avg(_get_attr(metrics, "transcribe_durations", [])),
        },
        "write": {
            "count": len(_get_attr(metrics, "write_durations", [])),
            "avg_seconds": _avg(_get_attr(metrics, "write_durations", [])),
        },
    }
    try:
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("性能报告已导出: %s", output_path.resolve())
    except OSError as exc:
        logger.warning("写入性能报告失败: %s", exc)


def write_run_summary(events: Iterable[Event], output_path: Path = Path("run_summary.json")) -> None:
    """根据事件流写入运行摘要。"""

    events_list = list(events)
    stage_buckets: dict[str, list[float]] = defaultdict(list)
    skipped_files: list[str] = []
    failed_files: list[dict] = []
    run_id = ""
    started_at = ""
    ended_at = ""
    total = 0
    succeeded = 0
    failed = 0
    skipped = 0
    duration = 0.0
    peak_inflight = 0

    for event in events_list:
        if event.type == "batch_started":
            run_id = str(event.payload.get("run_id", ""))
            total = int(event.payload.get("total", total))
            started_at = _iso_ts(event.ts)
        elif event.type == "batch_done":
            total = int(event.payload.get("total", total))
            succeeded = int(event.payload.get("succeeded", succeeded))
            failed = int(event.payload.get("failed", failed))
            skipped = int(event.payload.get("skipped", skipped))
            duration = float(event.payload.get("duration", duration))
            peak_inflight = int(event.payload.get("peak_inflight", peak_inflight))
            ended_at = _iso_ts(event.ts)
        elif event.type == "task_skipped":
            skipped_files.append(str(event.payload.get("video", "")))
        elif event.type == "task_failed":
            failed_files.append(
                {
                    "video": str(event.payload.get("video", "")),
                    "error": str(event.payload.get("error", "")),
                    "attempts": int(event.payload.get("attempt", 0)),
                }
            )
        elif event.type == "stage_done":
            stage = str(event.payload.get("stage", "unknown"))
            stage_buckets[stage].append(float(event.payload.get("duration", 0.0)))

    stage_throughput = {
        stage: {
            "total": len(values),
            "avg_seconds": _avg(values),
            "max_seconds": max(values) if values else 0.0,
        }
        for stage, values in stage_buckets.items()
    }

    summary = {
        "run_id": run_id,
        "started_at": started_at,
        "ended_at": ended_at,
        "total_files": total,
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "duration": duration,
        "skipped_files": skipped_files,
        "failed_files": failed_files,
        "stage_throughput": stage_throughput,
        "peak_inflight": peak_inflight,
    }

    try:
        output_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.warning("写入运行摘要失败: %s", exc)


def _avg(values: list[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


def _get_attr(obj: object, name: str, default=None):
    return getattr(obj, name, default)


def _format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        m = int(seconds // 60)
        s = int(seconds % 60)
        return f"{m}m {s}s"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h}h {m}m {s}s"


def _iso_ts(ts: float) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")
