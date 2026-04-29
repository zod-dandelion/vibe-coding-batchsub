"""运行时环境探测与路径解析。"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, List, Tuple

if TYPE_CHECKING:
    from .config import AppConfig

logger = logging.getLogger(__name__)

APP_NAME = "batchsub"
WINDOWS_CUDA_BASE_DIR = Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA")
_WINDOWS_DLL_HANDLES: List[object] = []


def get_program_dir() -> Path:
    """返回程序目录（打包后为可执行文件目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def get_user_config_dir() -> Path:
    """返回用户配置目录。"""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def resolve_ffmpeg_executable(config: "AppConfig") -> str:
    """解析 ffmpeg 可执行文件路径。"""
    executable, _ = resolve_ffmpeg_executable_with_source(config)
    return executable


def resolve_ffmpeg_executable_with_source(config: "AppConfig") -> Tuple[str, str]:
    """解析 ffmpeg 路径并返回来源说明。"""
    configured = (config.runtime.ffmpeg_path or "auto").strip()
    if configured and configured.lower() != "auto":
        candidate = Path(configured)
        if candidate.exists() and candidate.is_file():
            return str(candidate), "显式路径"
        raise FileNotFoundError(f"runtime.ffmpeg_path 指向的文件不存在: {candidate}")

    ffmpeg_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    program_dir = get_program_dir()
    bundled_candidates = [
        program_dir / "bin" / ffmpeg_name,
        # PyInstaller onedir 默认会把文件放在 _internal 目录
        program_dir / "_internal" / "bin" / ffmpeg_name,
        program_dir / "_internal" / ffmpeg_name,
    ]
    for bundled in bundled_candidates:
        if bundled.exists() and bundled.is_file():
            return str(bundled), "内置"

    which = shutil.which("ffmpeg")
    if which:
        return which, "系统PATH"

    return "ffmpeg", "系统PATH"


def resolve_model_path(config: "AppConfig") -> Path:
    """解析模型目录；当 model.path=auto 时自动检测。"""
    configured = (config.model.path or "").strip()
    if configured and configured.lower() != "auto":
        resolved = Path(configured)
        if resolved.exists() and resolved.is_dir():
            return resolved
        raise FileNotFoundError(f"模型目录不存在: {resolved}")

    candidates = _model_root_candidates()
    for root in candidates:
        if _is_valid_model_dir(root):
            return root

        if not root.exists() or not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.is_dir() and _is_valid_model_dir(child):
                return child

    joined = "\n".join(f"- {p}" for p in candidates)
    raise FileNotFoundError(
        "未自动检测到可用模型目录，请设置 model.path 或在候选目录放置模型：\n" + joined
    )


def describe_model_source(config: "AppConfig", model_path: Path) -> str:
    """返回模型来源描述。"""
    if (config.model.path or "").strip().lower() != "auto":
        return "显式路径"

    program_models = (get_program_dir() / "models").resolve()
    user_models = (get_user_config_dir() / "models").resolve()
    env_models = os.environ.get("WHISPER_MODELS_DIR", "")

    try:
        resolved = model_path.resolve()
    except OSError:
        return "自动检测"

    if _is_relative_to(resolved, program_models):
        return "自动检测(程序目录)"
    if _is_relative_to(resolved, user_models):
        return "自动检测(用户目录)"
    if env_models:
        env_path = Path(env_models).expanduser()
        try:
            env_resolved = env_path.resolve()
        except OSError:
            env_resolved = env_path
        if _is_relative_to(resolved, env_resolved):
            return "自动检测(WHISPER_MODELS_DIR)"

    return "自动检测"


def describe_cuda_runtime_source() -> str:
    """返回 CUDA 运行库来源描述。"""
    if os.name != "nt":
        return "非 Windows 平台"

    if _can_load_cublas12():
        return "系统已可直接加载 cublas64_12.dll"

    cuda_bin, source = _find_cuda12_bin_dir_with_source()
    if cuda_bin is None:
        return "未检测到 CUDA 12 运行库"
    return f"{source}: {cuda_bin}"


def prepare_cuda_runtime() -> bool:
    """准备 CUDA 12 运行时（Windows）。"""
    if os.name != "nt":
        return True

    if _can_load_cublas12():
        return True

    cuda_bin, source = _find_cuda12_bin_dir_with_source()
    if cuda_bin is None:
        logger.warning("未找到 CUDA 12 运行库目录（缺少 cublas64_12.dll）")
        return False

    os.environ["CUDA_PATH"] = str(cuda_bin.parent)

    add_dll_directory = getattr(os, "add_dll_directory", None)
    if callable(add_dll_directory):
        _WINDOWS_DLL_HANDLES.append(add_dll_directory(str(cuda_bin)))

    _prepend_to_path(cuda_bin)
    libnvvp = cuda_bin.parent / "libnvvp"
    if libnvvp.exists():
        _prepend_to_path(libnvvp)

    if _can_load_cublas12():
        logger.info("已加载 CUDA 12 运行库（%s）: %s", source, cuda_bin)
        return True

    logger.warning("检测到 CUDA 12 目录但仍无法加载 cublas64_12.dll: %s", cuda_bin)
    return False


def _model_root_candidates() -> List[Path]:
    candidates = [
        get_program_dir() / "models",
        get_user_config_dir() / "models",
    ]

    env_models = os.environ.get("WHISPER_MODELS_DIR")
    if env_models:
        candidates.append(Path(env_models).expanduser())

    unique: List[Path] = []
    seen = set()
    for item in candidates:
        key = str(item).lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _is_valid_model_dir(path: Path) -> bool:
    if not path.exists() or not path.is_dir():
        return False

    has_weight = (path / "model.bin").exists() or (path / "model.safetensors").exists()
    has_config = (path / "config.json").exists()
    return has_weight and has_config


def _iter_cuda_root_candidates_with_source() -> List[Tuple[str, Path]]:
    candidates: List[Tuple[str, Path]] = []

    for key in ("CUDA_PATH", "CUDA_HOME", "CUDA_ROOT"):
        value = os.environ.get(key)
        if value:
            candidates.append((f"环境变量 {key}", Path(value)))

    for key, value in os.environ.items():
        if key.startswith("CUDA_PATH_V12_") and value:
            candidates.append((f"环境变量 {key}", Path(value)))

    if WINDOWS_CUDA_BASE_DIR.exists():
        for subdir in sorted(WINDOWS_CUDA_BASE_DIR.glob("v12*"), reverse=True):
            if subdir.is_dir():
                candidates.append(("默认安装目录", subdir))

    unique: List[Tuple[str, Path]] = []
    seen = set()
    for source, item in candidates:
        key = str(item).lower()
        if key in seen:
            continue
        seen.add(key)
        if item.exists():
            unique.append((source, item))

    return unique


def _find_cuda12_bin_dir_with_source() -> Tuple[Path | None, str]:
    for source, root in _iter_cuda_root_candidates_with_source():
        bin_dir = root / "bin"
        if (bin_dir / "cublas64_12.dll").exists():
            return bin_dir, source
    return None, ""


def _can_load_cublas12() -> bool:
    if os.name != "nt":
        return True

    try:
        ctypes.WinDLL("cublas64_12.dll")
        return True
    except OSError:
        return False


def _path_contains(target: Path) -> bool:
    target_str = str(target).lower()
    for item in os.environ.get("PATH", "").split(os.pathsep):
        if item.strip().lower() == target_str:
            return True
    return False


def _prepend_to_path(path: Path) -> None:
    if _path_contains(path):
        return
    current = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{path}{os.pathsep}{current}" if current else str(path)


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False

