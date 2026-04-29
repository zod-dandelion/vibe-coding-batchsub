# batchsub

`batchsub` 是一个基于 FFmpeg、Faster-Whisper 和 Tkinter 的本地视频字幕批处理工具，提供 CLI 和 GUI 两种入口，支持批量转写、字幕优化、翻译、格式转换以及视频字幕提取、软封装和硬烧录。

## 项目目标

项目的核心目标是把“本地视频字幕生产”做成可重复、可恢复、可维护的流水线，而不是依赖一次性脚本。代码重点围绕三段流水线调度、配置驱动、状态续传、字幕后处理和 GUI 操作体验展开。

## 开发环境

### 基础要求

- Python 3.9+
- Windows 环境优先
- 可用的 FFmpeg/FFprobe
- 可用的 Faster-Whisper 模型目录

### 安装步骤

```powershell
cd batchsub
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
```

### 配置步骤

首次开发建议准备 `config.yaml`：

1. 直接复制 `configs/config.example.yaml` 为 `config.yaml`。
2. 根据本地目录修改 `input.root`、`output.mode`、`runtime.ffmpeg_path`、`model.path`。
3. 如果使用自动模型检测，可保留 `model.path: auto`，并把模型放到程序目录 `models/`、用户目录 `models/` 或通过 `WHISPER_MODELS_DIR` 指定。
4. 如果本机没有系统级 FFmpeg，请先安装 FFmpeg，并把 `runtime.ffmpeg_path` 指向 `ffmpeg.exe` 的完整路径。

### FFmpeg 配置

开发环境不再要求仓库内自带 `bin/ffmpeg.exe`。`runtime_env.py` 会按下面顺序解析：

1. `runtime.ffmpeg_path` 显式路径。
2. 程序目录或打包目录中的 `bin/ffmpeg.exe`、`_internal/bin/ffmpeg.exe`。
3. 系统 `PATH` 中的 `ffmpeg`。

推荐做法是把 FFmpeg 解压到独立目录，然后在 `config.yaml` 中显式配置：

```yaml
runtime:
  ffmpeg_path: C:/tools/ffmpeg/bin/ffmpeg.exe
```

Windows 下也可以临时把 FFmpeg 目录加入 `PATH`：

```powershell
$env:PATH = "C:\tools\ffmpeg\bin;$env:PATH"
ffmpeg -version
```

## 核心架构

### 模块分工

- `src/batchsub/cli.py`：命令行入口、参数解析、子命令分发、配置发现。
- `src/batchsub/config.py`：配置模型、加载、默认值补齐、校验与保存。
- `src/batchsub/runtime_env.py`：程序目录、用户配置目录、FFmpeg、模型与 CUDA 运行库探测。
- `src/batchsub/scanner.py`：视频扫描、指纹识别、续传过滤。
- `src/batchsub/scheduler.py`：三段流水线调度、任务流转、重试和状态发布。
- `src/batchsub/ffmpeg_io.py`：音频提取、字幕流探测、软封装、硬烧录。
- `src/batchsub/transcriber.py`：模型加载、设备选择、转写执行。
- `src/batchsub/subtitle_convert.py`：字幕优化、格式转换、输入输出规范化。
- `src/batchsub/subtitle_translate.py`：翻译编排与批量请求。
- `src/batchsub/writer.py` 与 `writer_registry.py`：字幕写入与格式注册。
- `src/batchsub/state_store.py`：SQLite 状态库与续传数据。
- `src/batchsub/gui_app.py`：Tkinter GUI、三栏布局、事件绑定、任务可视化。
- `src/batchsub/doctor.py`：环境诊断与依赖检查。

### 交互模式

典型执行链路是：

1. CLI 或 GUI 读取配置。
2. `scanner.py` 找出待处理视频。
3. `scheduler.py` 将任务分发到提取、转写、写入三段队列。
4. `ffmpeg_io.py` 处理音频和字幕流。
5. `transcriber.py` 调用模型执行转写。
6. `writer.py` 输出字幕文件，必要时由 `subtitle_convert.py`、`subtitle_translate.py` 进一步加工。
7. `state_store.py` 记录运行状态以支持续传。

## 目录结构

```text
batchsub/
├─ src/
│  ├─ batchsub/               # 主包
│  └─ batchsub_entry.py       # PyInstaller 入口
├─ tests/                     # 测试专用目录
├─ configs/config.example.yaml# 发布模板配置
├─ models/faster-whisper-medium/
├─ build.bat                  # Windows 打包脚本
├─ batchsub.spec              # PyInstaller 配置
├─ requirements.txt           # 运行依赖
├─ pyproject.toml             # 构建与安装配置
└─ README.md                  # 本文档
```

## 测试

### 运行全量测试

```powershell
python -m pytest batchsub/tests -v
```

### 常用补充检查

```powershell
python -m py_compile batchsub/src/batchsub/*.py
python -m compileall batchsub/src/batchsub
```

### 新增测试建议

- 测试文件放在 `tests/` 下。
- 文件名使用 `test_*.py`。
- 优先覆盖解析、调度、布局恢复、资源探测这类容易回归的逻辑。

## 构建

```powershell
cd batchsub
cmd /c build.bat
```

构建逻辑会：

- 安装或更新 PyInstaller。
- 打包主程序。
- 复制 `configs/config.example.yaml`。
- 复制完整 `models/`。
- 不再把 `ffmpeg.exe` 捆绑进 `dist/batchsub/`。

## 贡献说明

- 保持中文注释和文档一致。
- 优先做外科手术式修改，不要顺手重构无关模块。
- 公共函数和关键类应保留清晰文档字符串。
- 新增行为尽量配套测试。
- 发布前至少跑一次 `pytest batchsub/tests -v` 和 `cmd /c build.bat`。

## 已知约束

- GUI 依赖 Tk，某些无图形环境下需要跳过 GUI 冒烟。
- FFmpeg 默认优先级是显式路径、程序目录、系统 PATH。
- 模型自动发现依赖 `models/` 或 `WHISPER_MODELS_DIR`。
- Windows onedir 产物中，资源可能落在 `_internal/` 下，代码已兼容该布局。
