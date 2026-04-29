"""打包清单回归测试。"""

from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_packaging_resources_are_present() -> None:
    """打包所需的模型与模板配置资源应当存在。"""

    assert (PROJECT_ROOT / "models" / "faster-whisper-medium" / "config.json").is_file()
    assert (PROJECT_ROOT / "models" / "faster-whisper-medium" / "model.bin").is_file()
    assert (PROJECT_ROOT / "configs" / "config.example.yaml").is_file()


def test_runtime_bundle_no_longer_embeds_models_directory() -> None:
    """发布脚本应同时生成运行包和单独模型压缩包，并且不再捆绑 ffmpeg。"""

    build_script = (PROJECT_ROOT / "build.bat").read_text(encoding="utf-8")
    assert "models.zip" in build_script
    assert "batchsub.zip" in build_script
    assert "ffmpeg.exe" not in build_script


def test_spec_no_longer_bundles_ffmpeg() -> None:
    """PyInstaller 配置不应再把 ffmpeg 作为内置二进制打包。"""

    spec = (PROJECT_ROOT / "batchsub.spec").read_text(encoding="utf-8")
    assert "bundled_ffmpeg" not in spec
    assert 'binaries.append((str(bundled_ffmpeg), "bin"))' not in spec


def test_test_files_live_under_tests_dir() -> None:
    """测试文件应集中在 `tests/` 目录下。"""

    tests_dir = PROJECT_ROOT / "tests"
    assert tests_dir.is_dir()
    assert any(tests_dir.glob("test_*.py"))
