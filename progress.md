# 进度日志

## 会话：2026-04-29

### 阶段 1：现状恢复与基线核对
- **状态：** complete
- **开始时间：** 16:50
- 执行的操作：
  - 读取根目录与 `batchsub/` 项目结构。
  - 读取 `任务日志.md`，确认前序 GUI/编码/打包修复已完成。
  - 读取 `batchsub/docs/superpowers` 下的旧 `plan/spec` 文档。
  - 统计 Python 文件规模、长函数、文档覆盖率与 BOM 状态。
- 创建/修改的文件：
  - `task_plan.md`
  - `findings.md`
  - `progress.md`

### 阶段 2：重构范围收敛
- **状态：** complete
- 执行的操作：
  - 确认旧 `superpowers` 计划中部分前提已失效，不宜整套复用。
  - 确认本轮技术债集中在 `gui_app.py`、`scheduler.py`、`cli.py`。
  - 整理缺少文档字符串的类与公共函数清单。
  - 准备向用户提交新的实施切片并等待确认。
- 创建/修改的文件：
  - `task_plan.md`
  - `findings.md`
  - `progress.md`

### 阶段 3：GUI 三栏布局重构
- **状态：** complete
- **开始时间：** 17:05
- 执行的操作：
  - 将主区域构建拆分为三段：外壳创建、三栏实例化、布局事件绑定。
  - 重写三栏显隐逻辑，统一通过 `_rebuild_main_pane_children()` 重建可见 pane 集合。
  - 将布局记忆从单一三栏快照升级为按可见组合保存的 `_pane_layout_snapshots`。
  - 在显隐切换后补充 `update_idletasks()`，修复 Tk 内部几何刷新把 sash 重置为 0 的问题。
  - 修复局部乱码注释与 `create_app()` 文档字符串。
  - 新建 `batchsub/tests/test_gui_layout.py`。
- 创建/修改的文件：
  - `batchsub/src/batchsub/gui_app.py`
  - `batchsub/tests/test_gui_layout.py`

### 阶段 3：调度器与 CLI 结构重构
- **状态：** complete
- **开始时间：** 17:28
- 执行的操作：
  - 将 `scheduler.py` 的共享状态抽为 `_BatchRunContext`。
  - 提取 `_extract_worker_loop()`、`_transcribe_worker_loop()`、`_write_worker_loop()`。
  - 提取 `_build_requested_formats()` 并补充数据结构文档字符串。
  - 将 `cli.py` 的解析器构建拆为多个 `_build_*_parser()` 函数。
  - 将 `cmd_subtitle()` 拆为 optimize/convert/translate/video 各自处理函数。
  - 新增 `batchsub/tests/test_scheduler_helpers.py` 与 `batchsub/tests/test_cli_parser.py`。
- 创建/修改的文件：
  - `batchsub/src/batchsub/scheduler.py`
  - `batchsub/src/batchsub/cli.py`
  - `batchsub/tests/test_scheduler_helpers.py`
  - `batchsub/tests/test_cli_parser.py`

### 阶段 4：验证与回归
- **状态：** complete
- 执行的操作：
  - 执行 `python -m py_compile batchsub/src/batchsub/gui_app.py batchsub/tests/test_gui_layout.py`
  - 执行 `python -m compileall batchsub/src/batchsub`
  - 执行 `python -m pytest batchsub/tests/test_gui_layout.py -v`
  - 执行 `python -m batchsub.cli --help`
  - 执行 `python -m py_compile batchsub/src/batchsub/scheduler.py batchsub/tests/test_scheduler_helpers.py`
  - 执行 `python -m pytest batchsub/tests/test_scheduler_helpers.py -v`
  - 执行 `python -m py_compile batchsub/src/batchsub/cli.py batchsub/tests/test_cli_parser.py`
  - 执行 `python -m pytest batchsub/tests/test_cli_parser.py -v`
  - 执行 `python -m batchsub.cli subtitle --help`
  - 执行 `python -m batchsub.cli subtitle video --help`
- 创建/修改的文件：
  - `progress.md`
  - `task_plan.md`
  - `findings.md`

### 阶段 3：关键接口文档补齐
- **状态：** complete
- **开始时间：** 17:46
- 执行的操作：
  - 为 `events.py` 的事件模型与发布器公开方法补充中文文档字符串。
  - 为 `controller.py` 的控制方法补充职责说明。
  - 为 `state_store.py` 的公开接口和关键内部方法补充中文文档字符串。
  - 为 `writer_registry.py` 的注册/获取/写入接口补充中文文档字符串。
  - 顺手补齐 `cli.py`、`scheduler.py`、`gui_app.py` 中统计脚本标记出的剩余公共函数文档。
- 创建/修改的文件：
  - `batchsub/src/batchsub/events.py`
  - `batchsub/src/batchsub/controller.py`
  - `batchsub/src/batchsub/state_store.py`
  - `batchsub/src/batchsub/writer_registry.py`
  - `batchsub/src/batchsub/cli.py`
  - `batchsub/src/batchsub/scheduler.py`
  - `batchsub/src/batchsub/gui_app.py`

### 阶段 5：最终验证与交付整理
- **状态：** complete
- **开始时间：** 17:56
- 执行的操作：
  - 执行 `python -m compileall batchsub/src/batchsub`
  - 执行 `python -m pytest batchsub/tests -v`
  - 执行 CLI 主命令与子命令帮助回归
  - 执行 `cmd /c build.bat`
  - 执行 `dist/batchsub/batchsub.exe --help` 与 `doctor --help` 产物入口冒烟
  - 整理剩余未跟踪文件与环境噪音说明
- 创建/修改的文件：
  - `progress.md`
  - `task_plan.md`
  - `findings.md`
  - `任务日志.md`

## 测试结果
| 测试 | 输入 | 预期结果 | 实际结果 | 状态 |
|------|------|---------|---------|------|
| Python 文件 BOM 扫描 | `batchsub/src/batchsub/*.py` | 全部无 BOM | 21/21 文件 `BOM=False` | 通过 |
| 编码记录核对 | `batchsub/docs/encoding-check.txt` | 显示编码验证已通过 | 文件内容为“所有文件编码验证通过” | 通过 |
| 单文件编译 | `python -m py_compile batchsub/src/batchsub/gui_app.py batchsub/tests/test_gui_layout.py` | 编译通过 | 无输出 | 通过 |
| 全量编译 | `python -m compileall batchsub/src/batchsub` | 编译通过 | 正常列出目录，无错误 | 通过 |
| GUI 布局回归 | `python -m pytest batchsub/tests/test_gui_layout.py -v` | 3 个用例通过 | `3 passed, 1 warning` | 通过 |
| CLI 冒烟 | `python -m batchsub.cli --help` | 帮助信息正常显示 | 主命令帮助正常输出 | 通过 |
| 调度器编译 | `python -m py_compile batchsub/src/batchsub/scheduler.py batchsub/tests/test_scheduler_helpers.py` | 编译通过 | 无输出 | 通过 |
| 调度器回归 | `python -m pytest batchsub/tests/test_scheduler_helpers.py -v` | 3 个用例通过 | `3 passed, 1 warning` | 通过 |
| CLI 编译 | `python -m py_compile batchsub/src/batchsub/cli.py batchsub/tests/test_cli_parser.py` | 编译通过 | 无输出 | 通过 |
| CLI 解析测试 | `python -m pytest batchsub/tests/test_cli_parser.py -v` | 2 个用例通过 | `2 passed, 1 warning` | 通过 |
| CLI 嵌套帮助 | `python -m batchsub.cli subtitle --help` 与 `subtitle video --help` | 帮助信息正常显示 | 均正常输出 | 通过 |
| 文档批次编译 | `python -m py_compile`（events/controller/state_store/writer_registry/cli/scheduler/gui_app） | 编译通过 | 无输出 | 通过 |
| 文档覆盖率统计 | AST 扫描 `batchsub/src/batchsub/*.py` | 类/公共函数文档全部覆盖 | `class_docs 44/44`，`public_func_docs 135/135` | 通过 |
| GUI 命令帮助 | `python -m batchsub.cli gui --help` | 帮助信息正常显示 | 正常输出 | 通过 |
| 全量测试 | `python -m pytest batchsub/tests -v` | 全部用例通过 | `8 passed, 1 warning` | 通过 |
| 打包构建 | `cmd /c build.bat` | 成功生成 `dist/batchsub` | 构建成功，伴随环境警告 | 通过 |
| 打包产物入口 | `dist/batchsub/batchsub.exe --help` 与 `doctor --help` | 正常退出 | 退出码 0，控制台无回显 | 通过 |

## 任务
19:35:43 审查打包清单，区分生产文件与测试专用文件，并收紧 `build.bat` / `batchsub.spec` 的发布资源。

## 决策
19:35:43 将 `bin/ffmpeg.exe`、`models/`、`configs/config.example.yaml` 视为打包必需资源；缺失时直接让构建失败。
19:35:43 新增最小打包回归测试，专门检查模型目录与 ffmpeg 资源是否存在，避免发布时遗漏关键文件。
19:35:43 不再把 `README.md` 作为发布产物的一部分复制进 `dist/`，以压缩包体并保持运行目录精简。

## 结果
19:35:43 `build.bat` 已改为显式校验必需资源并复制完整 `models/`，`batchsub.spec` 已改为缺失 `ffmpeg.exe` 直接报错。
19:35:43 `cmd /c build.bat` 重新执行成功，`dist/batchsub/` 保留 `batchsub.exe`、`_internal/`、`models/` 与 `config.example.yaml`，未见 `README.md`。

## 验证
19:35:43 `python -m pytest batchsub/tests -v` 通过，10 passed，1 warning。
19:35:43 `cmd /c build.bat` 通过。
19:35:43 `dist/batchsub` 审计结果：`README_ABSENT`，`MODEL_OK`，`FFMPEG_OK`。

## 任务
19:45:43 重写开发者向与用户向两份 README，并让打包产物携带用户版说明。

## 决策
19:45:43 源码目录 `README.md` 作为开发者文档，包含架构、开发环境、测试、构建与贡献说明。
19:45:43 新增 `README.dist.md` 作为用户版说明，专注安装、使用、配置、故障排查与帮助获取。
19:45:43 `build.bat` 打包后复制 `README.dist.md` 为 `dist/batchsub/README.md`，让发布包与源码文档分离。

## 结果
19:45:43 两份中文 README 已完成并落地；发布目录中的 `README.md` 已变为用户版说明。

## 验证
19:45:43 `python -m pytest batchsub/tests/test_build_packaging.py -v` 通过，2 passed，1 warning。
19:45:43 `cmd /c build.bat` 通过，`dist/batchsub/README.md` 为用户版说明。
19:45:43 `dist/batchsub` 文件审计显示仅保留 `batchsub.exe`、`config.example.yaml`、`README.md`，以及 `_internal` 和 `models` 目录。

## 错误日志
| 时间戳 | 错误 | 尝试次数 | 解决方案 |
|--------|------|---------|---------|
| 16:53 | `rg docs` 找不到路径 | 1 | 改查 `batchsub/docs` |
| 17:01 | 根目录 `git status` 访问 `.pytest_cache` 权限告警 | 1 | 改为 `git -C batchsub status --short --untracked-files=no` |
| 17:14 | GUI 布局测试首次失败，显隐后 sash 位置变成 0 | 1 | 定位为 pane 重建后的几何时序问题；在显隐切换后补充 `update_idletasks()` 再恢复布局 |
| 17:21 | `pytest` 写 `.pytest_cache` 时出现权限警告 | 1 | 记录为环境噪音，不影响测试结论；后续继续避免依赖该缓存写入 |
| 17:34 | `cli.py` 初次拆分时误保留重复 `--config` 参数定义风险 | 1 | 立即移除重复定义，并重新跑 `--help` 与解析测试确认结构正常 |
| 18:03 | 打包过程出现 pip 重试、HF/Xet 日志权限与临时目录清理警告 | 1 | 构建最终成功，记录为环境噪音，不视为功能失败 |

## 五问重启检查
| 问题 | 答案 |
|------|------|
| 我在哪里？ | 阶段 5：交付收尾 |
| 我要去哪里？ | 等待用户决定是否清理未跟踪临时产物 |
| 目标是什么？ | 完成 batchsub 第二轮精修，降低主要技术债并保持 GUI/CLI 正常 |
| 我学到了什么？ | 见 `findings.md` |
| 我做了什么？ | 已完成 GUI、调度器、CLI 结构重构、接口文档补齐，并完成全量测试与打包回归 |

---
*每个阶段完成后或遇到错误时更新此文件*
