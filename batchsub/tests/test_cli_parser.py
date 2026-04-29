"""CLI 解析器结构回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from batchsub.cli import create_parser


def test_parser_accepts_run_options() -> None:
    """`run` 子命令应能解析并保留关键覆盖参数。"""

    parser = create_parser()
    args = parser.parse_args(
        [
            "run",
            "--config",
            "config.yaml",
            "--extract-workers",
            "4",
            "--gpu-affinity",
            "0,1",
            "--resume",
        ]
    )

    assert args.command == "run"
    assert args.config == "config.yaml"
    assert args.extract_workers == "4"
    assert args.gpu_affinity == [0, 1]
    assert args.resume is True


def test_parser_accepts_nested_subtitle_video_command() -> None:
    """`subtitle video` 嵌套子命令应保持正确层级。"""

    parser = create_parser()
    args = parser.parse_args(
        [
            "subtitle",
            "--config",
            "config.yaml",
            "video",
            "extract",
            "--input",
            "videos",
            "--lang",
            "zh",
        ]
    )

    assert args.command == "subtitle"
    assert args.subtitle_command == "video"
    assert args.subtitle_video_command == "extract"
    assert args.config == "config.yaml"
    assert args.input == "videos"
    assert args.lang == "zh"
