# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包配置（最小必要资源策略）。"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# PyInstaller 执行 spec 时可用 SPECPATH，__file__ 可能不存在
project_root = Path(globals().get("SPECPATH", ".")).resolve()
entry_script = project_root / "src" / "batchsub_entry.py"

datas = []
binaries = []
hiddenimports = [
    "faster_whisper",
    "ctranslate2",
    "openai",
    "pysubs2",
]

# faster-whisper 的 VAD 资产为运行时必需资源
datas += collect_data_files("faster_whisper", includes=["assets/*"])

# ctranslate2 的动态库为推理后端必需资源
binaries += collect_dynamic_libs("ctranslate2")

# 可选 GUI 拖拽依赖
try:
    import windnd  # noqa: F401

    hiddenimports.append("windnd")
except Exception:
    pass

# 发布配置模板
config_example = project_root / "configs" / "config.example.yaml"
if config_example.exists():
    datas.append((str(config_example), "."))

# 内置 ffmpeg
bundled_ffmpeg = project_root / "bin" / "ffmpeg.exe"
if not bundled_ffmpeg.exists():
    raise FileNotFoundError(f"缺少必需的内置 ffmpeg: {bundled_ffmpeg}")
binaries.append((str(bundled_ffmpeg), "bin"))


a = Analysis(
    [str(entry_script)],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "_pytest",
        "py",
        "numpy.tests",
        "tkinter.test",
        "setuptools.tests",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="batchsub",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="batchsub",
)
