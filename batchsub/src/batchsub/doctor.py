"""环境检查模块（doctor 命令）。"""

from __future__ import annotations

import importlib.metadata
import importlib
import logging
import subprocess
import sys
from pathlib import Path

from .config import AppConfig
from .ffmpeg_io import check_ffmpeg_available, get_ffmpeg_version
from .runtime_env import (
    describe_cuda_runtime_source,
    describe_model_source,
    resolve_ffmpeg_executable_with_source,
    resolve_model_path,
)

logger = logging.getLogger(__name__)


def run_doctor(config: AppConfig) -> int:
    """执行环境检查并输出报告。"""

    print("\n=== 环境检查 ===\n")
    has_error = False

    py_version = sys.version.split()[0]
    if sys.version_info >= (3, 9):
        _print_ok(f"Python 版本: {py_version}")
    else:
        _print_fail(f"Python 版本: {py_version}（需要 >= 3.9）")
        has_error = True

    try:
        ffmpeg_exe, ffmpeg_source = resolve_ffmpeg_executable_with_source(config)
    except FileNotFoundError as exc:
        _print_fail(str(exc))
        has_error = True
        ffmpeg_exe = "ffmpeg"
        ffmpeg_source = "未知"

    if check_ffmpeg_available(ffmpeg_exe):
        version_info = get_ffmpeg_version(ffmpeg_exe) or "版本未知"
        _print_ok(f"ffmpeg 可用 ({version_info})")
        print(f"  来源: {ffmpeg_source}")
        print(f"  路径: {ffmpeg_exe}")
    else:
        _print_fail("ffmpeg 未找到")
        print("  建议: 配置 runtime.ffmpeg_path，或放置 bin/ffmpeg.exe，或安装到系统 PATH")
        has_error = True

    try:
        model_path = resolve_model_path(config)
        model_source = describe_model_source(config, model_path)
        _print_ok(f"模型路径可用: {model_path}")
        print(f"  来源: {model_source}")
        _print_model_files(model_path)
    except FileNotFoundError as exc:
        _print_fail(str(exc))
        has_error = True

    gpu_info = _check_gpu()
    if gpu_info:
        _print_ok(f"GPU 可用: {gpu_info}")
    else:
        _print_warn("GPU 不可用，将使用 CPU 模式")

    print(f"  CUDA 运行库来源: {describe_cuda_runtime_source()}")

    fw_version = _check_package("faster-whisper")
    if fw_version:
        _print_ok(f"faster-whisper 已安装 (v{fw_version})")
    else:
        _print_fail("faster-whisper 未安装")
        print("  建议: pip install faster-whisper>=1.0.0")
        has_error = True

    yaml_version = _check_package("PyYAML")
    if yaml_version:
        _print_ok(f"PyYAML 已安装 (v{yaml_version})")
    else:
        _print_fail("PyYAML 未安装")
        print("  建议: pip install PyYAML>=6.0")
        has_error = True

    input_root = Path(config.input.root)
    if input_root.exists():
        _print_ok(f"输入目录存在: {input_root}")
    else:
        _print_warn(f"输入目录不存在: {input_root}")

    print()
    if has_error:
        print("退出码: 1（存在错误）")
        return 1

    print("退出码: 0（检查通过）")
    return 0


def _print_model_files(model_path: Path) -> None:
    required_files = ["model.bin", "config.json", "vocabulary.txt"]
    for file_name in required_files:
        current = model_path / file_name
        if current.exists():
            size = _format_size(current.stat().st_size)
            print(f"  - {file_name} ({size})")
            continue

        alt_name = file_name.replace(".bin", ".safetensors") if file_name.endswith(".bin") else ""
        alt_path = model_path / alt_name if alt_name else None
        if alt_path and alt_path.exists():
            size = _format_size(alt_path.stat().st_size)
            print(f"  - {alt_name} ({size})")
        else:
            print(f"  - {file_name} (缺失)")


def _check_gpu() -> str:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            parts = result.stdout.strip().split(",")
            if len(parts) >= 3:
                name = parts[0].strip()
                mem = parts[1].strip()
                util = parts[2].strip()
                return f"{name} ({mem} MB, 利用率 {util}%)"
            return result.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    try:
        import torch

        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            mem = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            return f"{name} ({mem:.0f} GB)"
    except ImportError:
        pass

    return ""


def _check_package(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        module_name = {
            "PyYAML": "yaml",
            "faster-whisper": "faster_whisper",
        }.get(name, name)
        try:
            module = importlib.import_module(module_name)
            version = getattr(module, "__version__", "")
            return str(version) if version else "已安装(版本未知)"
        except Exception:
            return ""


def _format_size(size_bytes: int) -> str:
    if size_bytes >= 1024**3:
        return f"{size_bytes / 1024**3:.1f} GB"
    if size_bytes >= 1024**2:
        return f"{size_bytes / 1024**2:.1f} MB"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes} B"


def _print_ok(message: str) -> None:
    print(f"[OK] {message}")


def _print_fail(message: str) -> None:
    print(f"[FAIL] {message}")


def _print_warn(message: str) -> None:
    print(f"[WARN] {message}")
