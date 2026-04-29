# 发现与决策

## 需求
- 对当前项目进行系统性代码优化与重构。
- 重点关注由多轮 Codex 迭代生成后留下的可读性问题、技术债和注释不足。
- 保证 GUI 界面显示正常，中文字符在不同终端环境中可正确渲染。
- 处理过程中注意 Windows PowerShell 下 GBK/UTF-8 编码差异，避免误判乱码。

## 研究发现
- 旧对话遗留文档位于 `batchsub/docs/superpowers/plans/2026-04-29-code-refactoring.md` 与 `batchsub/docs/superpowers/specs/2026-04-29-code-refactoring-design.md`。
- `任务日志.md` 显示上一轮已完成多项 GUI 乱码修复、布局修复、项目重命名与打包收敛工作。
- 当前 21 个 Python 文件全部为 UTF-8 无 BOM；`batchsub/docs/encoding-check.txt` 也记录了编码验证通过。
- 旧 `gui-refactor-targets.txt` 已过时，其中对 `SubtitleBatcherApp.__init__` 的长函数判断不再成立，说明源码已做过一轮有效拆分。
- 当前仍然存在的主要复杂度集中在：
  - `batchsub/src/batchsub/gui_app.py`：4668 行，存在多个超长函数，尤其 `_setup_styles()` 约 559 行、`_build_right_panel()` 约 328 行、`_build_center_panel()` 约 227 行。
  - `batchsub/src/batchsub/scheduler.py`：`run_batch()` 约 438 行，且内嵌多个 worker/状态辅助函数。
  - `batchsub/src/batchsub/cli.py`：`create_parser()` 约 103 行，`cmd_subtitle()` 约 262 行。
- 已完成一轮 GUI 三栏布局重构：
  - 将主区域搭建拆成 `_build_main_pane_shell()`、`_build_main_pane_columns()`、`_bind_main_pane_layout_events()`。
  - 将显隐逻辑改为统一 `_rebuild_main_pane_children()`，保证 pane 顺序始终为左/中/右。
  - 用 `_pane_layout_snapshots` 记忆三栏、左+中、中的+右三种可见组合的 sash 比例，不再只记三栏快照。
  - 左右栏显隐时在 pane 重建后先 `update_idletasks()`，再恢复快照或默认布局，避免 Tk 几何重算把 sash 清零。
- 已新增 `batchsub/tests/test_gui_layout.py`，覆盖：
  - 三栏拖拽后左右栏显隐恢复。
  - 双栏模式宽度记忆。
  - pane 顺序稳定为左/中/右。
- 已完成调度器主流程拆分：
  - `run_batch()` 从约 438 行降到约 160 行。
  - 新增 `_BatchRunContext` 封装共享状态、事件发布、状态库写入与重试决策。
  - 提取 `_extract_worker_loop()`、`_transcribe_worker_loop()`、`_write_worker_loop()` 三段 worker。
  - 提取 `_build_requested_formats()` 统一输出格式规范化逻辑。
- 已完成 CLI 结构拆分：
  - `create_parser()` 缩到约 16 行，命令参数定义拆到 `_build_run_parser()`、`_build_subtitle_parser()` 等函数。
  - `cmd_subtitle()` 缩到约 15 行，拆分为 optimize/convert/translate/video 各自处理函数。
  - `subtitle video` 再拆成 extract/mux/burn 独立处理函数。
- 已完成关键文档覆盖补齐：
  - `events.py`、`controller.py`、`state_store.py`、`writer_registry.py` 的类与公开方法均已补齐中文文档字符串。
  - 顺手补齐了 `cli.py` 入口函数、`scheduler.py` 指标累积方法、`gui_app.py` 的公开属性/代理方法文档。
- 已完成最终验证补充：
  - `python -m pytest batchsub/tests -v` 通过，共 8 个用例。
  - `cmd /c build.bat` 成功，`dist/batchsub/` 已重新生成。
  - 打包后 `batchsub.exe --help` 与 `doctor --help` 退出码为 0，但由于当前产物使用窗口版 bootloader，终端未回显帮助文本。
- 文档覆盖率现状：
  - 模块文档：21/21
  - 类文档：44/44
  - 公共函数文档：135/135
- 缺少文档字符串的重点对象包括：`events.py` 的事件类与发布器方法、`scheduler.py` 的多组数据类方法、`cli.py` 的入口函数、`controller.py` 的状态控制方法、`state_store.py` 与 `writer_registry.py` 的公开方法。
- 当前未发现明显乱码特征字符串，说明“显示异常”已从编码修复阶段进入结构优化阶段。
- `batchsub/tests` 目录当前不存在，本轮只能采用最小可行回归验证。

## 技术决策
| 决策 | 理由 |
|------|------|
| 以实际代码扫描结果重建本轮实施计划 | 旧计划存在已完成项，继续沿用会误导优先级 |
| 重构以“抽辅助函数 + 补关键注释”为主，不改公共 API | 降低行为回归风险，符合中度重构目标 |
| 验证以 `py_compile`、`compileall`、CLI 帮助信息和 GUI 冒烟为主 | 当前缺少系统化自动化测试 |
| 三栏布局状态按“可见组合”分别持久化 | 可同时覆盖三栏恢复与双栏恢复，避免一种场景覆盖另一种记忆 |
| GUI 测试显式禁用状态库 | 防止回归测试污染工作区状态文件 |
| 调度器拆分优先提取共享状态与 worker 循环，而不是继续在 `run_batch()` 内堆嵌套函数 | 这样最容易保持行为不变，同时显著降低主流程长度 |
| CLI 优先做“结构拆分”，暂不碰业务细节 | 当前主要债务是可读性和维护成本，不是功能缺失 |
| 文档补齐优先覆盖公共接口与状态方法 | 这些位置最常被二次开发和排障直接调用 |
| 打包产物验证以“成功构建 + 入口正常退出”为准 | 当前 Windows 打包使用 `runw.exe`，不能稳定依赖控制台帮助输出做断言 |

## 遇到的问题
| 问题 | 解决方案 |
|------|---------|
| PowerShell 输出中中文统计标签出现乱码 | 后续终端统计尽量使用 ASCII 标签，读取源码时统一显式指定 UTF-8 |
| 根目录没有 `docs/`，只有 `batchsub/docs/` | 调整读取路径，以实际项目目录为准 |
| 首版显隐恢复逻辑在测试中出现 sash=0 | 确认为 `Panedwindow` 重建后的几何刷新时序问题，已改为先 `update_idletasks()` 再恢复布局 |
| `pytest` 持续出现 `.pytest_cache` 权限警告 | 当前判定为环境噪音，不影响测试是否通过 |
| `build.bat` 过程中出现 pip 重试、HF/Xet 日志权限与临时目录清理警告 | 构建最终成功，当前将其视为环境噪音并记录，不阻断交付 |

## 资源
- `batchsub/docs/superpowers/plans/2026-04-29-code-refactoring.md`
- `batchsub/docs/superpowers/specs/2026-04-29-code-refactoring-design.md`
- `batchsub/docs/gui-refactor-targets.txt`
- `任务日志.md`

## 视觉/浏览器发现
- 本轮未使用浏览器或图像查看工具。

---
*每执行2次查看/浏览器/搜索操作后更新此文件*
*防止视觉信息丢失*
