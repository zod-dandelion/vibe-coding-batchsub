# batchsub 使用说明

`batchsub` 是一个本地视频字幕批处理工具，用于批量转写、翻译、整理和封装字幕。

## 你需要什么
- Windows 10/11
- 解压后的发布目录 `dist/batchsub/`
- 模型压缩包 `dist/models.zip`
- 可用的 `ffmpeg.exe`，来自系统 `PATH` 或你自己配置的路径

## 安装
1. 解压发布包到任意目录。
2. 保持 `batchsub.exe`、`README.md`、`config.example.yaml` 和 `_internal/` 同级。
3. 另外解压 `models.zip`，把 `models/` 放到 `batchsub.exe` 同级目录。
4. `models/` 中应包含 `faster-whisper-medium/` 目录。
5. 如果系统里没有 `ffmpeg`，请在 `config.yaml` 里设置 `runtime.ffmpeg_path`。

## 启动
双击 `batchsub.exe` 通常会打开 GUI。

命令行帮助：

```powershell
.\batchsub.exe --help
```

## 常用命令

```powershell
.\batchsub.exe doctor --config .\config.yaml
.\batchsub.exe run --config .\config.yaml
.\batchsub.exe subtitle --config .\config.yaml optimize --input .\subs
.\batchsub.exe subtitle --config .\config.yaml translate --input .\subs --target-lang zh-CN
.\batchsub.exe subtitle --config .\config.yaml convert --input .\subs --to srt
.\batchsub.exe subtitle --config .\config.yaml video extract --input .\videos
.\batchsub.exe subtitle --config .\config.yaml video mux --video .\demo.mp4 --subtitle .\demo.srt
.\batchsub.exe subtitle --config .\config.yaml video burn --video .\demo.mp4 --subtitle .\demo.srt
```

## 配置
- 优先使用 `config.yaml`
- 没有配置时，会参考 `config.example.yaml`
- `model.path` 可设为 `auto`
- `runtime.ffmpeg_path` 可设为 `auto`，也可以填 `ffmpeg.exe` 的完整路径

## 常见问题
- 找不到 `ffmpeg`：确认系统 `PATH` 已包含 FFmpeg，或者在 `config.yaml` 里填写 `runtime.ffmpeg_path`。
- 找不到模型：确认 `models/` 已从 `models.zip` 正确解压。
- GUI 无法启动：确认在 Windows 图形环境中运行。

## 帮助
如有问题，请先运行 `doctor` 检查环境，再把配置和报错信息交给维护者。
