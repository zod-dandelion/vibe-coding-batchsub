"""Tkinter GUI 应用主模块。

提供 batchsub 的图形用户界面，主要功能：
- 视频/字幕文件拖拽导入与批量处理
- 实时日志显示与任务暂停/继续/停止控制
- 主题切换（Gruvbox 深色/浅色）
- 历史记录管理与环境检测

主要类：SubtitleBatcherApp（GUI 主类）、_Theme（主题配置）、_Fonts（字体配置）
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import logging
import os
import platform
import queue
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
import tkinter as tk

from .config import AppConfig, save_config_file
from .controller import BatchController
from .events import Event, QueueEventPublisher
from .ffmpeg_io import extract_subtitles
from .llm_client import LLMClientConfig, OpenAICompatibleClient
from .scanner import filter_videos, scan_videos
from .scheduler import run_batch
from .state_store import StateStore, build_fingerprint
from .subtitle_convert import load_subtitle_entries, optimize_entries, save_subtitle_entries
from .subtitle_models import SubtitleEntry
from .subtitle_translate import translate_entries
from .writer import get_output_path

logger = logging.getLogger(__name__)

# Platform detection
_IS_WINDOWS = platform.system() == "Windows"
_IS_MACOS = platform.system() == "Darwin"

# 设计系统：Gruvbox 主题配色（深色/浅色）

class _Theme:
    """主题配置命名元组（大写名兼容旧 Colors 命名）。"""
    __slots__ = (
        "NAME", "DISPLAY_NAME",
        "PRIMARY", "PRIMARY_DARK", "PRIMARY_LIGHT", "PRIMARY_BG",
        "OPTION_IDLE_BG", "OPTION_IDLE_BORDER", "OPTION_IDLE_TEXT",
        "OPTION_HOVER_BG", "OPTION_HOVER_BORDER", "OPTION_HOVER_TEXT",
        "OPTION_ACTIVE_BG", "OPTION_ACTIVE_BORDER", "OPTION_ACTIVE_TEXT",
        "SUCCESS", "SUCCESS_LIGHT", "SUCCESS_BG",
        "WARNING", "WARNING_LIGHT",
        "DANGER", "DANGER_LIGHT",
        "BG_MAIN", "BG_SURFACE", "BG_HEADER", "BG_HOVER",
        "TEXT_PRIMARY", "TEXT_SECONDARY", "TEXT_MUTED",
        "BORDER", "BORDER_LIGHT", "BORDER_FOCUS",
        "SCROLLBAR_TRACK", "SCROLLBAR_THUMB", "SCROLLBAR_THUMB_HOVER",
        "PROGRESS_BG", "PROGRESS_FILL",
    )

    def __init__(self, **kwargs):
        for k in self.__slots__:
            setattr(self, k, kwargs[k])


GRUVBOX_DARK = _Theme(
    NAME="dark", DISPLAY_NAME='深色',
    PRIMARY="#83A598", PRIMARY_DARK="#458588", PRIMARY_LIGHT="#3C5E5C", PRIMARY_BG="#2E4242",
    OPTION_IDLE_BG="#3D4138", OPTION_IDLE_BORDER="#4F5E48", OPTION_IDLE_TEXT="#D5C4A1",
    OPTION_HOVER_BG="#52472F", OPTION_HOVER_BORDER="#725D2F", OPTION_HOVER_TEXT="#EBDBB2",
    OPTION_ACTIVE_BG="#485341", OPTION_ACTIVE_BORDER="#5E7554", OPTION_ACTIVE_TEXT="#FBF1C7",
    SUCCESS="#B8BB26", SUCCESS_LIGHT="#4A4D0F", SUCCESS_BG="#32361A",
    WARNING="#FABD2F", WARNING_LIGHT="#5C4511",
    DANGER="#FB4934", DANGER_LIGHT="#5C1A14",
    BG_MAIN="#282828", BG_SURFACE="#32302F", BG_HEADER="#3C3836", BG_HOVER="#504945",
    TEXT_PRIMARY="#EBDBB2", TEXT_SECONDARY="#BDAE93", TEXT_MUTED="#A89984",
    BORDER="#504945", BORDER_LIGHT="#3C3836", BORDER_FOCUS="#83A598",
    SCROLLBAR_TRACK="#282828", SCROLLBAR_THUMB="#665C54", SCROLLBAR_THUMB_HOVER="#7C6F64",
    PROGRESS_BG="#3C3836", PROGRESS_FILL="#83A598",
)

GRUVBOX_LIGHT = _Theme(
    NAME="light", DISPLAY_NAME='浅色',
    PRIMARY="#076678", PRIMARY_DARK="#458588", PRIMARY_LIGHT="#D6D4AC", PRIMARY_BG="#E4DDB4",
    OPTION_IDLE_BG="#E4DDB4", OPTION_IDLE_BORDER="#C8CCA4", OPTION_IDLE_TEXT="#504945",
    OPTION_HOVER_BG="#EBD8A8", OPTION_HOVER_BORDER="#DEC186", OPTION_HOVER_TEXT="#3C3836",
    OPTION_ACTIVE_BG="#DACE99", OPTION_ACTIVE_BORDER="#C2B876", OPTION_ACTIVE_TEXT="#282828",
    SUCCESS="#79740E", SUCCESS_LIGHT="#EBECC7", SUCCESS_BG="#F5F6DC",
    WARNING="#B57614", WARNING_LIGHT="#FCE8C9",
    DANGER="#9D0006", DANGER_LIGHT="#FCD8D8",
    BG_MAIN="#FBF1C7", BG_SURFACE="#F2E5BC", BG_HEADER="#EBDBB2", BG_HOVER="#D5C4A1",
    TEXT_PRIMARY="#3C3836", TEXT_SECONDARY="#665C54", TEXT_MUTED="#A89984",
    BORDER="#D5C4A1", BORDER_LIGHT="#EBDBB2", BORDER_FOCUS="#076678",
    SCROLLBAR_TRACK="#F2E5BC", SCROLLBAR_THUMB="#D5C4A1", SCROLLBAR_THUMB_HOVER="#BDAE93",
    PROGRESS_BG="#EBDBB2", PROGRESS_FILL="#076678",
)

# 设计系统：字体（延迟检测，避免在 Tk root 创建前调用 font.families）
# 字体规格在 SubtitleBatcherApp._setup_styles() 中初始化。
# 这里提供可靠的跨平台默认值作为兜底。


class _FontsState:
    """存储已检测到的字体名称，在首个 Tk 实例初始化时填充。"""

    def __init__(self):
        self._sans: str | None = None
        self._mono: str | None = None

    @property
    def sans(self) -> str:
        """返回跨平台无衬线字体首选项。"""

        if self._sans is not None:
            return self._sans
        if _IS_WINDOWS:
            for candidate in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Tahoma"):
                try:
                    if candidate.lower() in (name.lower() for name in tkfont.families()):
                        self._sans = candidate
                        return self._sans
                except RuntimeError:
                    return "TkDefaultFont"
            return "TkDefaultFont"
        elif _IS_MACOS:
            return "SF Pro Text"
        else:
            return "Ubuntu"

    @property
    def mono(self) -> str:
        """返回跨平台等宽字体首选项。"""

        if self._mono is not None:
            return self._mono
        if _IS_WINDOWS:
            for candidate in ("Cascadia Code", "Consolas", "Courier New"):
                try:
                    if candidate.lower() in (name.lower() for name in tkfont.families()):
                        self._mono = candidate
                        return self._mono
                except RuntimeError:
                    return "TkFixedFont"
            return "TkFixedFont"
        elif _IS_MACOS:
            return "SF Mono"
        else:
            return "Ubuntu Mono"

    def into_fonts(self) -> "_Fonts":
        """从已检测到的字体构建 _Fonts 命名元组。"""
        return _Fonts(
            HEADING=(self.sans, 11, "bold"),
            SUBHEADING=(self.sans, 10, "bold"),
            BODY=(self.sans, 10),
            BODY_BOLD=(self.sans, 10, "bold"),
            SMALL=(self.sans, 9),
            CAPTION=(self.sans, 8),
            MONO=(self.mono, 9),
            MONO_SMALL=(self.mono, 8),
            BUTTON=(self.sans, 10),
            BUTTON_PRIMARY=(self.sans, 10, "bold"),
            STATUS=(self.sans, 9),
        )


class _Fonts:
    """集中保存 GUI 使用的字体规格。"""

    __slots__ = (
        "HEADING", "SUBHEADING", "BODY", "BODY_BOLD", "SMALL", "CAPTION",
        "MONO", "MONO_SMALL", "BUTTON", "BUTTON_PRIMARY", "STATUS",
    )

    def __init__(self, **kwargs):
        for key in self.__slots__:
            setattr(self, key, kwargs.get(key))

# 设计系统：间距
class Spacing:
    """统一维护界面间距常量。"""

    XS = 2
    SM = 4
    MD = 8
    LG = 12
    XL = 16
    XXL = 24

    PANEL_PAD = 12
    SECTION_GAP = 10
    FIELD_GAP = 6
    GROUP_GAP = 10

# Constants
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".webm"}
SUBTITLE_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".lrc", ".json", ".txt", ".txt_ts"}
OVERWRITE_OPTIONS = ("skip", "force", "backup")
OUTPUT_MODE_OPTIONS = ("source_dir", "root_dir")
DEVICE_OPTIONS = ("auto", "cuda", "cpu")
COMPUTE_OPTIONS = ("auto", "float16", "int8")
TRANSCRIBE_LANGUAGE_OPTIONS = ("auto", "zh", "en", "ja", "ko", "fr", "de", "es", "ru")
ALIGN_MODE_OPTIONS = ("rule", "llm", "hybrid")
BILINGUAL_MODE_OPTIONS = ("inline", "split", "replace")
ACTION_OPTIONS = ("generate", "optimize", "translate", "extract", "convert")
CONVERT_TARGET_OPTIONS = ("srt", "ass", "vtt", "lrc", "json", "txt", "txt_ts")
CHAIN_MODE_OPTIONS = (
    "none",
    "generate_optimize",
    "generate_translate",
    "optimize_translate",
    "generate_optimize_translate",
)
CHAIN_MODE_OPTIONS_BY_ACTION = {
    "generate": ("none", "generate_optimize", "generate_translate", "generate_optimize_translate"),
    "optimize": ("none", "optimize_translate"),
    "translate": ("none",),
    "extract": ("none",),
    "convert": ("none",),
}
TRANSLATION_PROVIDER_OPTIONS = ("openai_compatible", "deepseek_compatible", "claude_compatible", "local_openai")
TRANSLATION_BASE_URL_OPTIONS = (
    "https://api.openai.com/v1",
    "https://api.siliconflow.cn/v1",
    "https://api.deepseek.com/v1",
    "http://127.0.0.1:11434/v1",
)
TRANSLATION_MODEL_OPTIONS = (
    "gpt-4.1-mini",
    "deepseek-ai/DeepSeek-V3.2",
    "deepseek-chat",
    "claude-3-5-sonnet",
    "qwen-plus",
)
TRANSLATION_API_KEY_ENV_OPTIONS = (
    "OPENAI_API_KEY",
    "SILICONFLOW_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
)
TRANSLATION_TARGET_LANG_OPTIONS = (
    "zh-CN",
    "en",
    "ja",
    "ko",
    "fr",
    "de",
    "es",
    "ru",
)
TRANSLATE_SOURCE_SUFFIX = "source"
UI_LANG_CODES = ("zh", "en")
UI_LANG_DISPLAY = {"zh": '中文', "en": "English"}
UI_LANG_DISPLAY_REVERSE = {v: k for k, v in UI_LANG_DISPLAY.items()}

OPTION_LABELS = {
    "overwrite": {
        "skip": {"zh": '跳过', "en": "Skip"},
        "force": {"zh": '覆盖', "en": "Overwrite"},
        "backup": {"zh": "备份后覆盖", "en": "Backup then overwrite"},
    },
    "output_mode": {
        "source_dir": {"zh": "源目录", "en": "Source directory"},
        "root_dir": {"zh": '统一输出目录', "en": "Output root directory"},
    },
    "device": {
        "auto": {"zh": '自动', "en": "Auto"},
        "cuda": {"zh": "CUDA", "en": "CUDA"},
        "cpu": {"zh": "CPU", "en": "CPU"},
    },
    "compute": {
        "auto": {"zh": '自动', "en": "Auto"},
        "float16": {"zh": "半精度", "en": "Float16"},
        "int8": {"zh": "INT8", "en": "Int8"},
    },
    "transcribe_language": {
        "auto": {"zh": '自动识别', "en": "Auto detect"},
        "zh": {"zh": '中文', "en": "Chinese"},
        "en": {"zh": '英文', "en": "English"},
        "ja": {"zh": '日文', "en": "Japanese"},
        "ko": {"zh": '韩文', "en": "Korean"},
        "fr": {"zh": '法文', "en": "French"},
        "de": {"zh": '德文', "en": "German"},
        "es": {"zh": '西班牙文', "en": "Spanish"},
        "ru": {"zh": '俄文', "en": "Russian"},
    },
    "align_mode": {
        "rule": {"zh": '规则', "en": "Rule"},
        "llm": {"zh": "LLM", "en": "LLM"},
        "hybrid": {"zh": '混合', "en": "Hybrid"},
    },
    "bilingual_mode": {
        "inline": {"zh": '双语同条', "en": "Inline bilingual"},
        "split": {"zh": "双文件", "en": "Split files"},
        "replace": {"zh": '替换原文', "en": "Replace source"},
    },
    "action": {
        "generate": {"zh": '生成字幕', "en": "Generate subtitles"},
        "optimize": {"zh": '优化字幕', "en": "Optimize subtitles"},
        "translate": {"zh": '翻译字幕', "en": "Translate subtitles"},
        "extract": {"zh": '提取字幕', "en": "Extract subtitles"},
        "convert": {"zh": '格式转换', "en": "Format convert"},
    },
    "chain_mode": {
        "none": {"zh": "不串联", "en": "No chain"},
        "generate_optimize": {"zh": "生成 → 优化", "en": "Generate -> Optimize"},
        "generate_translate": {"zh": "生成 → 翻译", "en": "Generate -> Translate"},
        "optimize_translate": {"zh": "优化 → 翻译", "en": "Optimize -> Translate"},
        "generate_optimize_translate": {"zh": '生成 → 优化 → 翻译', "en": "Generate -> Optimize -> Translate"},
    },
    "convert_target": {
        "srt": {"zh": "SRT", "en": "SRT"},
        "ass": {"zh": "ASS", "en": "ASS"},
        "vtt": {"zh": "VTT", "en": "VTT"},
        "lrc": {"zh": "LRC", "en": "LRC"},
        "json": {"zh": "JSON", "en": "JSON"},
        "txt": {"zh": "TXT", "en": "TXT"},
        "txt_ts": {"zh": "TXT_TS", "en": "TXT_TS"},
    },
    "provider": {
        "openai_compatible": {"zh": 'OpenAI 兼容', "en": "OpenAI compatible"},
        "deepseek_compatible": {"zh": 'DeepSeek 兼容', "en": "DeepSeek compatible"},
        "claude_compatible": {"zh": 'Claude 兼容', "en": "Claude compatible"},
        "local_openai": {"zh": '本机 OpenAI 兼容', "en": "Local OpenAI compatible"},
    },
    "target_language": {
        "zh-CN": {"zh": "简体中文", "en": "Simplified Chinese"},
        "en": {"zh": '英文', "en": "English"},
        "ja": {"zh": '日文', "en": "Japanese"},
        "ko": {"zh": '韩文', "en": "Korean"},
        "fr": {"zh": '法文', "en": "French"},
        "de": {"zh": '德文', "en": "German"},
        "es": {"zh": '西班牙文', "en": "Spanish"},
        "ru": {"zh": '俄文', "en": "Russian"},
    },
}

TEXTS = {
    "toggle_left_hide": {"zh": '隐藏左栏', "en": "Hide Left"},
    "toggle_left_show": {"zh": '展开左栏', "en": "Show Left"},
    "toggle_right_hide": {"zh": '隐藏右栏', "en": "Hide Right"},
    "toggle_right_show": {"zh": '展开右栏', "en": "Show Right"},
    "choose_folder": {"zh": "选择文件夹", "en": "Select Folder"},
    "choose_file": {"zh": '选择文件', "en": "Select File"},
    "clear_list": {"zh": '清空列表', "en": "Clear List"},
    "save_config": {"zh": '保存配置', "en": "Save Config"},
    "ui_language": {"zh": '界面语言', "en": "UI Language"},
    "path_hint_video": {"zh": "可拖拽视频文件/文件夹到窗口", "en": "Drag video files/folders into window"},
    "path_hint_extract": {"zh": "可拖拽视频文件（用于提取内封字幕）", "en": "Drag videos for subtitle extraction"},
    "path_hint_subtitle": {"zh": "可拖拽字幕文件/文件夹到窗口", "en": "Drag subtitle files/folders into window"},
    "left_panel": {"zh": '基础参数', "en": "Basic Settings"},
    "right_panel": {"zh": '高级参数', "en": "Advanced Settings"},
    "resume": {"zh": '续传模式 (--resume)', "en": "Resume mode (--resume)"},
    "recursive": {"zh": '递归扫描目录', "en": "Scan directories recursively"},
    "overwrite": {"zh": '覆盖策略', "en": "Overwrite policy"},
    "output_mode": {"zh": '输出模式', "en": "Output mode"},
    "output_root": {"zh": "输出根目录（root_dir 模式）", "en": "Output root (for root_dir mode)"},
    "output_formats": {"zh": '输出格式', "en": "Output formats"},
    "transcribe_language": {"zh": '转写语言', "en": "Transcription language"},
    "pending_files": {"zh": "待处理文件", "en": "Pending files"},
    "remove_selected": {"zh": '移除选中', "en": "Remove selected"},
    "run_logs": {"zh": '运行日志', "en": "Run logs"},
    "check_env": {"zh": "检测环境", "en": "Check Env"},
    "check_env_busy": {"zh": "环境检测正在进行，请稍候", "en": "Environment check is running"},
    "check_env_start": {"zh": "开始环境检测...", "en": "Starting environment check..."},
    "check_env_done_ok": {"zh": "环境检测完成（退出码 0）", "en": "Environment check completed (exit code 0)"},
    "check_env_done_fail": {"zh": "环境检测完成（退出码 {code}）", "en": "Environment check completed (exit code {code})"},
    "check_env_error": {"zh": "环境检测失败：{error}", "en": "Environment check failed: {error}"},
    "cuda_prepare_ok": {"zh": 'CUDA 运行库已就绪', "en": "CUDA runtime prepared"},
    "cuda_prepare_fail": {"zh": 'CUDA 运行库未就绪', "en": "CUDA runtime not ready"},
    "cuda_mode_ok": {"zh": 'CUDA 模式可用，可见设备数：{count}', "en": "CUDA mode available, visible devices: {count}"},
    "cuda_mode_fail": {"zh": "CUDA 模式当前不可用，将使用 CPU", "en": "CUDA mode unavailable, CPU fallback"},
    "session_restore_files": {"zh": "已恢复上次待处理文件：{count} 个", "en": "Restored {count} pending files from last session"},
    "session_restore_missing": {"zh": '恢复列表中有 {count} 个路径不存在，已自动跳过', "en": "{count} missing paths were skipped during restore"},
    "session_last_summary": {
        "zh": "上次运行摘要（{finished_at}）：{action}，总计 {total}，成功 {done}，失败 {failed}，跳过 {skipped}",
        "en": "Last run summary ({finished_at}): {action}, total {total}, done {done}, failed {failed}, skipped {skipped}",
    },
    "status_ready": {"zh": '就绪', "en": "Ready"},
    "status_running": {"zh": "运行中", "en": "Running"},
    "status_paused": {"zh": '暂停', "en": "Paused"},
    "status_completed": {"zh": '完成', "en": "Completed"},
    "status_error": {"zh": '失败', "en": "Failed"},
    "status_stopping": {"zh": "停止中", "en": "Stopping"},
    "mode": {"zh": '模式', "en": "Mode"},
    "chain_mode": {"zh": '串联方式', "en": "Chain mode"},
    "target_format": {"zh": '目标格式', "en": "Target format"},
    "run_selected": {"zh": "执行所选模式", "en": "Run Selected Mode"},
    "pause": {"zh": "暂停", "en": "Pause"},
    "resume_run": {"zh": "继续", "en": "Resume"},
    "stop": {"zh": "停止", "en": "Stop"},
    "group_runtime": {"zh": '运行参数', "en": "Runtime"},
    "group_history": {"zh": '历史记录', "en": "History"},
    "group_optimize": {"zh": '字幕优化', "en": "Subtitle Optimize"},
    "group_translate": {"zh": '字幕翻译', "en": "Subtitle Translate"},
    "group_extract": {"zh": '字幕提取', "en": "Subtitle Extract"},
    "history_pending": {"zh": "进行中/未成功记录", "en": "In-progress / Unsuccessful"},
    "history_succeeded": {"zh": "已成功记录", "en": "Succeeded"},
    "history_status": {
        "zh": "未成功 {pending} 条 | 已成功 {succeeded} 条 | 最近刷新 {refreshed_at}",
        "en": "Pending {pending} | Succeeded {succeeded} | Refreshed {refreshed_at}",
    },
    "history_status_disabled": {"zh": "状态库未启用", "en": "State DB disabled"},
    "history_status_error": {"zh": '历史读取失败：{error}', "en": "History load failed: {error}"},
    "history_refresh": {"zh": '刷新', "en": "Refresh"},
    "history_clear_succeeded": {"zh": "清理已成功", "en": "Clear Succeeded"},
    "history_clear_all": {"zh": "清理全部", "en": "Clear All"},
    "history_clear_confirm_title": {"zh": '确认清理', "en": "Confirm Clear"},
    "history_clear_confirm": {
        "zh": "仅清理已成功记录，未成功记录会保留用于续传。是否继续？",
        "en": "Only succeeded records will be cleared. Unsuccessful records are kept for resume. Continue?",
    },
    "history_clear_all_confirm": {
        "zh": "将清理全部历史记录（含未成功记录），续传检查点也会被清空。是否继续？",
        "en": "All history records will be removed, including unfinished checkpoints. Continue?",
    },
    "history_clear_none": {"zh": '没有可清理的成功记录', "en": "No succeeded records to clear"},
    "history_clear_done": {"zh": "已清理 {count} 条成功记录", "en": "Cleared {count} succeeded records"},
    "history_clear_all_none": {"zh": '没有可清理的历史记录', "en": "No history records to clear"},
    "history_clear_all_done": {"zh": "已清理全部历史记录：{count} 条", "en": "Cleared all history records: {count}"},
    "device": {"zh": '设备', "en": "Device"},
    "compute_type": {"zh": '计算精度', "en": "Compute type"},
    "extract_workers": {"zh": '提取并发 (auto/N)', "en": "Extract workers (auto/N)"},
    "transcribe_workers": {"zh": '转写并发 (auto/N)', "en": "Transcribe workers (auto/N)"},
    "write_workers": {"zh": '写入并发 (auto/N)', "en": "Write workers (auto/N)"},
    "queue_size": {"zh": '队列大小', "en": "Queue size"},
    "retry": {"zh": '失败重试次数', "en": "Retry on failure"},
    "timeout": {"zh": "单文件超时（秒）", "en": "Timeout per file (sec)"},
    "continue_on_error": {"zh": "失败后继续", "en": "Continue on error"},
    "state_enabled": {"zh": "启用状态库", "en": "Enable state DB"},
    "state_db_path": {"zh": "状态库路径", "en": "State DB path"},
    "shift_ms": {"zh": "时间轴偏移 (ms)", "en": "Shift (ms)"},
    "merge_ms": {"zh": "合并阈值 (ms)", "en": "Merge threshold (ms)"},
    "split_chars": {"zh": "最大分句字符数", "en": "Split max chars"},
    "align_mode": {"zh": '对齐模式', "en": "Align mode"},
    "optional_output_dir": {"zh": '输出目录（可选）', "en": "Output directory (optional)"},
    "provider": {"zh": "服务提供方", "en": "Provider"},
    "base_url": {"zh": '接口地址', "en": "Base URL"},
    "model": {"zh": '模型名称', "en": "Model"},
    "api_key": {"zh": "API Key（本机模型可填占位值）", "en": "API Key (placeholder allowed for local model)"},
    "api_key_env": {"zh": "API Key 环境变量名", "en": "API Key env var"},
    "target_lang": {"zh": '目标语言', "en": "Target language"},
    "bilingual_mode": {"zh": '双语模式', "en": "Bilingual mode"},
    "extract_lang": {"zh": '字幕语言（可选）', "en": "Subtitle language (optional)"},
    "theme_light": {"zh": "☀ 浅色", "en": "☀ Light"},
    "theme_dark": {"zh": '🌙 深色', "en": '🌙 Dark'},
}


class _ProxyEventPublisher:
    """事件代理：可过滤指定类型事件。"""

    def __init__(self, delegate, *, suppressed_types: set[str] | None = None):
        self._delegate = delegate
        self._suppressed = suppressed_types or set()

    def publish(self, event: Event) -> None:
        """转发未被屏蔽的事件。"""

        if event.type in self._suppressed:
            return
        self._delegate.publish(event)


try:
    import windnd  # type: ignore

    HAS_WINDND = True
except Exception:  # pragma: no cover - 依赖可选
    windnd = None
    HAS_WINDND = False


class SubtitleBatcherApp(tk.Tk):
    """字幕批处理 GUI 主窗口。"""

    POLL_INTERVAL_MS = 100
    PANE_LEFT_WEIGHT = 3
    PANE_CENTER_WEIGHT = 10
    PANE_RIGHT_WEIGHT = 5
    PANE_LEFT_MIN_WIDTH = 220
    PANE_CENTER_MIN_WIDTH = 520
    PANE_RIGHT_MIN_WIDTH = 260
    PANE_SASH_HIT_TOLERANCE = 12
    GUI_SESSION_STATE_FILE = ".batchsub-gui-session.json"
    GUI_SESSION_MAX_FILES = 2000
    HISTORY_LIST_MAX_ITEMS = 2000

    def __init__(self, config: AppConfig | None = None, test_mode: bool = False):
        super().__init__()
        self.title("batchsub GUI")
        self.geometry("1240x720")
        self.minsize(1024, 640)

        self._config = config
        self._test_mode = test_mode
        self._controller: BatchController | None = None
        self._worker_thread: threading.Thread | None = None
        self._state_store: StateStore | None = None
        self._event_queue: queue.Queue[Event] = queue.Queue()
        self._drop_queue: queue.Queue[list[Path]] = queue.Queue()
        self._last_collect_reason = ""

        self._left_visible = True
        self._right_visible = True

        self._run_total = 0
        self._run_done = 0
        self._run_failed = 0
        self._run_skipped = 0
        self._active_action = "generate"
        self._last_run_summary: dict[str, object] | None = None
        self._history_last_refreshed = "-"
        self._env_check_thread: threading.Thread | None = None
        self._status_state = "ready"
        self._status_text = ""

        self._theme = GRUVBOX_LIGHT
        self._fonts_state = _FontsState()
        self._fonts = self._fonts_state.into_fonts()
        self._check_indicator_images: dict[str, tk.PhotoImage] = {}
        self._check_indicator_element_ready = False
        self._pane_dragging = False
        self._pane_drag_sash_index: int | None = None
        self._pane_drag_bounds: tuple[int, int] | None = None
        self._pane_drag_pending_pos: int | None = None
        self._pane_drag_update_pending = False
        self._pane_constraint_update_pending = False
        self._pane_constraint_enforcing = False
        self._initial_pane_layout_applied = False
        self._right_scrollregion_update_pending = False
        self._pane_layout_snapshots: dict[tuple[bool, bool], tuple[float, ...]] = {}

        self._setup_styles()
        self._init_option_vars()
        self._build_ui()
        self._restore_gui_session_state()
        self._bind_drag_drop()

        if not test_mode:
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.after(self.POLL_INTERVAL_MS, self._poll_events)

    # ══ Style System ═══════════════════════════════════════════════════

    def _setup_styles(self) -> None:
        """初始化 ttk 样式系统。"""
        style = ttk.Style(self)

        available = style.theme_names()
        if "clam" in available:
            style.theme_use("clam")
        elif "alt" in available:
            style.theme_use("alt")

        self._ensure_check_indicator_assets(style)

        # 鍏ㄥ眬榛樿
        style.configure(
            ".",
            font=self._fonts.BODY,
            background=self._theme.BG_MAIN,
            foreground=self._theme.TEXT_PRIMARY,
        )

        # ══ Generic Frame ══
        style.configure("Surface.TFrame", background=self._theme.BG_SURFACE)

        # ══ Labelframe (for panel cards) ══
        style.configure(
            "Card.TLabelframe",
            background=self._theme.BG_SURFACE,
            bordercolor=self._theme.BORDER_LIGHT,
            relief="solid",
        )
        style.configure(
            "Card.TLabelframe.Label",
            background=self._theme.BG_SURFACE,
            foreground=self._theme.TEXT_PRIMARY,
            font=self._fonts.HEADING,
        )

        # ══ Top-level button bar Frame ══
        style.configure(
            "Toolbar.TFrame",
            background=self._theme.BG_SURFACE,
        )

        # 通用按钮
        style.configure(
            "TButton",
            font=self._fonts.BUTTON,
            background=self._theme.BG_SURFACE,
            foreground=self._theme.TEXT_PRIMARY,
            borderwidth=1,
            relief="solid",
            padding=(Spacing.LG, Spacing.SM),
        )
        style.map(
            "TButton",
            background=[
                ("active", self._theme.BG_HOVER),
                ("pressed", self._theme.BORDER_LIGHT),
                ("disabled", self._theme.BG_SURFACE),
            ],
            foreground=[
                ("disabled", self._theme.TEXT_MUTED),
            ],
            bordercolor=[
                ("active", self._theme.BORDER_FOCUS),
                ("disabled", self._theme.BORDER_LIGHT),
            ],
        )

        # ══ Primary Action Button ══
        style.configure(
            "Primary.TButton",
            font=self._fonts.BUTTON_PRIMARY,
            background=self._theme.PRIMARY,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.XL, Spacing.MD),
        )
        style.map(
            "Primary.TButton",
            background=[
                ("active", self._theme.PRIMARY_DARK),
                ("pressed", self._theme.PRIMARY_DARK),
                ("disabled", self._theme.BORDER),
            ],
            foreground=[
                ("disabled", self._theme.TEXT_MUTED),
            ],
        )

        # ══ Success Button ══
        style.configure(
            "Success.TButton",
            font=self._fonts.BUTTON_PRIMARY,
            background=self._theme.SUCCESS,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.XL, Spacing.MD),
        )
        style.map(
            "Success.TButton",
            background=[
                ("active", "#047857"),
                ("disabled", self._theme.BORDER),
            ],
        )

        # ══ Danger Button ══
        style.configure(
            "Danger.TButton",
            font=self._fonts.BUTTON,
            background=self._theme.DANGER,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.LG, Spacing.SM),
        )
        style.map(
            "Danger.TButton",
            background=[
                ("active", "#B91C1C"),
                ("disabled", self._theme.BORDER),
            ],
        )
        style.configure(
            "HistoryDanger.TButton",
            font=self._fonts.BUTTON,
            background=self._theme.DANGER,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.SM, 1),
        )
        style.map(
            "HistoryDanger.TButton",
            background=[
                ("active", "#B91C1C"),
                ("disabled", self._theme.BORDER),
            ],
        )

        # ══ Sidebar Toggle Button ══
        style.configure(
            "Toggle.TButton",
            font=self._fonts.SMALL,
            padding=(Spacing.MD, Spacing.SM),
            background=self._theme.OPTION_IDLE_BG,
            foreground=self._theme.OPTION_IDLE_TEXT,
            borderwidth=1,
            relief="solid",
        )
        style.map(
            "Toggle.TButton",
            background=[
                ("pressed", self._theme.OPTION_ACTIVE_BG),
                ("selected", self._theme.OPTION_ACTIVE_BG),
                ("active", self._theme.OPTION_HOVER_BG),
                ("disabled", self._theme.BG_HEADER),
            ],
            foreground=[
                ("pressed", self._theme.OPTION_ACTIVE_TEXT),
                ("selected", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("disabled", self._theme.TEXT_MUTED),
            ],
            bordercolor=[
                ("pressed", self._theme.OPTION_ACTIVE_BORDER),
                ("selected", self._theme.OPTION_ACTIVE_BORDER),
                ("active", self._theme.OPTION_HOVER_BORDER),
                ("disabled", self._theme.BORDER_LIGHT),
            ],
        )

        # 小按钮（日志区域的辅助操作）
        style.configure(
            "Small.TButton",
            font=self._fonts.SMALL,
            padding=(Spacing.MD, Spacing.XS),
        )
        style.configure(
            "Action.TButton",
            font=self._fonts.BUTTON,
            padding=(Spacing.MD, Spacing.XS),
        )
        style.configure(
            "HistoryAction.TButton",
            font=self._fonts.BUTTON,
            padding=(Spacing.SM, 1),
        )
        style.configure(
            "ActionPrimary.TButton",
            font=self._fonts.BUTTON,
            background=self._theme.PRIMARY,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.MD, Spacing.XS),
        )
        style.map(
            "ActionPrimary.TButton",
            background=[
                ("active", self._theme.PRIMARY_DARK),
                ("pressed", self._theme.PRIMARY_DARK),
                ("disabled", self._theme.BORDER),
            ],
            foreground=[
                ("disabled", self._theme.TEXT_MUTED),
            ],
        )
        style.configure(
            "ActionDanger.TButton",
            font=self._fonts.BUTTON,
            background=self._theme.DANGER,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.MD, Spacing.XS),
        )
        style.map(
            "ActionDanger.TButton",
            background=[
                ("active", "#B91C1C"),
                ("pressed", "#B91C1C"),
                ("disabled", self._theme.BORDER),
            ],
            foreground=[
                ("disabled", self._theme.TEXT_MUTED),
            ],
        )
        style.configure(
            "HistoryActionPrimary.TButton",
            font=self._fonts.BUTTON,
            background=self._theme.PRIMARY,
            foreground="#FFFFFF",
            borderwidth=0,
            relief="flat",
            padding=(Spacing.SM, 1),
        )
        style.map(
            "HistoryActionPrimary.TButton",
            background=[
                ("active", self._theme.PRIMARY_DARK),
                ("pressed", self._theme.PRIMARY_DARK),
                ("disabled", self._theme.BORDER),
            ],
            foreground=[
                ("disabled", self._theme.TEXT_MUTED),
            ],
        )

        # ══ Combobox ══
        style.configure(
            "TCombobox",
            font=self._fonts.BODY,
            padding=(Spacing.MD, Spacing.SM),
            arrowsize=12,
            background=self._theme.OPTION_IDLE_BG,
            fieldbackground=self._theme.OPTION_IDLE_BG,
            foreground=self._theme.OPTION_IDLE_TEXT,
            selectbackground=self._theme.OPTION_ACTIVE_BG,
            selectforeground=self._theme.OPTION_ACTIVE_TEXT,
            arrowcolor=self._theme.OPTION_IDLE_TEXT,
            bordercolor=self._theme.OPTION_IDLE_BORDER,
        )
        style.map(
            "TCombobox",
            fieldbackground=[
                ("active", self._theme.OPTION_HOVER_BG),
                ("readonly", self._theme.OPTION_IDLE_BG),
                ("disabled", self._theme.BG_HEADER),
            ],
            background=[
                ("active", self._theme.OPTION_HOVER_BG),
            ],
            foreground=[
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("disabled", self._theme.TEXT_MUTED),
            ],
            bordercolor=[
                ("focus", self._theme.OPTION_ACTIVE_BORDER),
                ("active", self._theme.OPTION_HOVER_BORDER),
            ],
            arrowcolor=[
                ("focus", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
            ],
        )

        # ══ Combobox Popup List ══
        style.configure(
            "TCombobox.Listbox",
            background=self._theme.OPTION_IDLE_BG,
            foreground=self._theme.OPTION_IDLE_TEXT,
            selectbackground=self._theme.OPTION_ACTIVE_BG,
            selectforeground=self._theme.OPTION_ACTIVE_TEXT,
        )

        # ══ Entry ══
        style.configure(
            "TEntry",
            font=self._fonts.BODY,
            padding=(Spacing.MD, Spacing.SM),
            fieldbackground=self._theme.BG_SURFACE,
            foreground=self._theme.TEXT_PRIMARY,
            insertcolor=self._theme.TEXT_PRIMARY,
        )
        style.map(
            "TEntry",
            fieldbackground=[
                ("disabled", self._theme.BG_HEADER),
            ],
            foreground=[
                ("disabled", self._theme.TEXT_MUTED),
            ],
            bordercolor=[
                ("focus", self._theme.BORDER_FOCUS),
            ],
        )

        # ══ Checkbutton (with custom checkmark indicator) ══
        style.configure(
            "TCheckbutton",
            font=self._fonts.BODY,
            background=self._theme.BG_SURFACE,
            foreground=self._theme.OPTION_IDLE_TEXT,
            indicatorsize=16,
        )
        style.map(
            "TCheckbutton",
            background=[
                ("active", self._theme.BG_SURFACE),
            ],
            foreground=[
                ("selected", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("!selected", self._theme.OPTION_IDLE_TEXT),
            ],
            indicatorbackground=[
                ("selected", self._theme.OPTION_ACTIVE_BG),
                ("active", self._theme.OPTION_HOVER_BG),
                ("!selected", self._theme.OPTION_IDLE_BG),
            ],
            indicatorforeground=[
                ("selected", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("!selected", self._theme.OPTION_IDLE_TEXT),
            ],
            bordercolor=[
                ("selected", self._theme.OPTION_ACTIVE_BORDER),
                ("active", self._theme.OPTION_HOVER_BORDER),
                ("!selected", self._theme.OPTION_IDLE_BORDER),
            ],
        )

        # ══ Radiobutton (uses same tri-state colors as Checkbutton) ══
        style.configure(
            "TRadiobutton",
            font=self._fonts.BODY,
            background=self._theme.BG_SURFACE,
            foreground=self._theme.OPTION_IDLE_TEXT,
            indicatorsize=16,
        )
        style.map(
            "TRadiobutton",
            foreground=[
                ("selected", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("!selected", self._theme.OPTION_IDLE_TEXT),
            ],
            indicatorbackground=[
                ("selected", self._theme.OPTION_ACTIVE_BG),
                ("active", self._theme.OPTION_HOVER_BG),
                ("!selected", self._theme.OPTION_IDLE_BG),
            ],
            indicatorforeground=[
                ("selected", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("!selected", self._theme.OPTION_IDLE_TEXT),
            ],
            bordercolor=[
                ("selected", self._theme.OPTION_ACTIVE_BORDER),
                ("active", self._theme.OPTION_HOVER_BORDER),
                ("!selected", self._theme.OPTION_IDLE_BORDER),
            ],
        )

        # ══ Notebook / Tab ══
        style.configure(
            "TNotebook",
            background=self._theme.BG_SURFACE,
            borderwidth=0,
            tabmargins=(0, 0, 0, 0),
        )
        style.configure(
            "TNotebook.Tab",
            font=self._fonts.BODY,
            background=self._theme.OPTION_IDLE_BG,
            foreground=self._theme.OPTION_IDLE_TEXT,
            padding=(Spacing.LG, Spacing.SM),
            borderwidth=1,
        )
        style.map(
            "TNotebook.Tab",
            background=[
                ("selected", self._theme.OPTION_ACTIVE_BG),
                ("active", self._theme.OPTION_HOVER_BG),
                ("!selected", self._theme.OPTION_IDLE_BG),
            ],
            foreground=[
                ("selected", self._theme.OPTION_ACTIVE_TEXT),
                ("active", self._theme.OPTION_HOVER_TEXT),
                ("!selected", self._theme.OPTION_IDLE_TEXT),
            ],
            bordercolor=[
                ("selected", self._theme.OPTION_ACTIVE_BORDER),
                ("active", self._theme.OPTION_HOVER_BORDER),
                ("!selected", self._theme.OPTION_IDLE_BORDER),
            ],
        )

        # ══ Label ══
        style.configure(
            "TLabel",
            font=self._fonts.BODY,
            background=self._theme.BG_SURFACE,
            foreground=self._theme.TEXT_PRIMARY,
        )

        # 小标签（提示文字）
        style.configure(
            "Caption.TLabel",
            font=self._fonts.CAPTION,
            foreground=self._theme.TEXT_MUTED,
            background=self._theme.BG_SURFACE,
        )

        # 灞呬腑鏍囩
        style.configure(
            "Center.TLabel",
            font=self._fonts.BODY,
            background=self._theme.BG_SURFACE,
            foreground=self._theme.TEXT_SECONDARY,
            anchor="center",
        )
        style.configure(
            "SectionTitle.TLabel",
            font=self._fonts.SUBHEADING,
            background=self._theme.BG_SURFACE,
            foreground=self._theme.TEXT_PRIMARY,
            anchor="w",
        )

        # ══ Progressbar ══
        style.configure(
            "TProgressbar",
            thickness=8,
            background=self._theme.PROGRESS_FILL,
            troughcolor=self._theme.PROGRESS_BG,
            borderwidth=0,
        )

        # ══ Vertical Scrollbar ══
        style.configure(
            "Vertical.TScrollbar",
            background=self._theme.BG_SURFACE,
            troughcolor=self._theme.SCROLLBAR_TRACK,
            arrowcolor=self._theme.TEXT_SECONDARY,
            arrowsize=14,
            borderwidth=0,
        )
        style.map(
            "Vertical.TScrollbar",
            background=[
                ("active", self._theme.SCROLLBAR_THUMB_HOVER),
            ],
        )
        style.configure(
            "Slim.Vertical.TScrollbar",
            background=self._theme.BG_SURFACE,
            troughcolor=self._theme.SCROLLBAR_TRACK,
            arrowcolor=self._theme.TEXT_SECONDARY,
            arrowsize=10,
            borderwidth=0,
            width=12,
        )
        style.map(
            "Slim.Vertical.TScrollbar",
            background=[
                ("active", self._theme.SCROLLBAR_THUMB_HOVER),
            ],
        )
        style.configure(
            "Slim.Vertical.TScrollbar",
            background=self._theme.BG_SURFACE,
            troughcolor=self._theme.SCROLLBAR_TRACK,
            arrowcolor=self._theme.TEXT_SECONDARY,
            arrowsize=10,
            borderwidth=0,
            width=12,
        )
        style.map(
            "Slim.Vertical.TScrollbar",
            background=[
                ("active", self._theme.SCROLLBAR_THUMB_HOVER),
            ],
        )

        # ══ Horizontal Scrollbar ══
        style.configure(
            "Horizontal.TScrollbar",
            background=self._theme.BG_SURFACE,
            troughcolor=self._theme.SCROLLBAR_TRACK,
            arrowcolor=self._theme.TEXT_SECONDARY,
            borderwidth=0,
        )
        style.configure(
            "Slim.Horizontal.TScrollbar",
            background=self._theme.BG_SURFACE,
            troughcolor=self._theme.SCROLLBAR_TRACK,
            arrowcolor=self._theme.TEXT_SECONDARY,
            arrowsize=10,
            borderwidth=0,
            width=12,
        )
        style.map(
            "Slim.Horizontal.TScrollbar",
            background=[
                ("active", self._theme.SCROLLBAR_THUMB_HOVER),
            ],
        )
        style.configure(
            "Slim.Horizontal.TScrollbar",
            background=self._theme.BG_SURFACE,
            troughcolor=self._theme.SCROLLBAR_TRACK,
            arrowcolor=self._theme.TEXT_SECONDARY,
            arrowsize=10,
            borderwidth=0,
            width=12,
        )
        style.map(
            "Slim.Horizontal.TScrollbar",
            background=[
                ("active", self._theme.SCROLLBAR_THUMB_HOVER),
            ],
        )

        # ══ Separator ══
        style.configure(
            "Separator.TSeparator",
            background=self._theme.BORDER_LIGHT,
        )

        # ══ Root Window Background ══
        self.configure(bg=self._theme.BG_MAIN)

        # ══ Combobox Popup List (tk.Listbox, non-ttk control, requires option database) ══
        self._set_popdown_option_colors()

    def _paint_check_indicator(
        self,
        image: tk.PhotoImage,
        *,
        background: str,
        border: str,
        mark: str | None = None,
    ) -> None:
        """绘制复选框指示器底图与勾选标记。"""
        size = 16
        image.put(background, to=(0, 0, size, size))
        image.put(border, to=(0, 0, size, 1))
        image.put(border, to=(0, size - 1, size, size))
        image.put(border, to=(0, 0, 1, size))
        image.put(border, to=(size - 1, 0, size, size))
        if not mark:
            return
        # 用像素折线绘制勾选标记，避免系统主题把符号渲染成乱码。
        check_pixels = (
            (4, 8), (5, 9), (6, 10), (7, 11),
            (8, 10), (9, 9), (10, 8), (11, 7), (12, 6),
        )
        for x, y in check_pixels:
            if 0 <= x < size and 0 <= y < size:
                image.put(mark, to=(x, y, x + 1, y + 1))
            if 0 <= x < size and 0 <= y + 1 < size:
                image.put(mark, to=(x, y + 1, x + 1, y + 2))

    def _ensure_check_indicator_assets(self, style: ttk.Style) -> None:
        """创建并更新 TCheckbutton 的自定义勾选指示器。"""
        names = (
            "unchecked",
            "hover",
            "checked",
            "checked_hover",
            "disabled_unchecked",
            "disabled_checked",
        )
        for key in names:
            if key not in self._check_indicator_images:
                self._check_indicator_images[key] = tk.PhotoImage(master=self, width=16, height=16)

        t = self._theme
        self._paint_check_indicator(
            self._check_indicator_images["unchecked"],
            background=t.OPTION_IDLE_BG,
            border=t.OPTION_IDLE_BORDER,
        )
        self._paint_check_indicator(
            self._check_indicator_images["hover"],
            background=t.OPTION_HOVER_BG,
            border=t.OPTION_HOVER_BORDER,
        )
        self._paint_check_indicator(
            self._check_indicator_images["checked"],
            background=t.OPTION_ACTIVE_BG,
            border=t.OPTION_ACTIVE_BORDER,
            mark=t.OPTION_ACTIVE_TEXT,
        )
        self._paint_check_indicator(
            self._check_indicator_images["checked_hover"],
            background=t.OPTION_ACTIVE_BG,
            border=t.OPTION_ACTIVE_BORDER,
            mark=t.OPTION_HOVER_TEXT,
        )
        self._paint_check_indicator(
            self._check_indicator_images["disabled_unchecked"],
            background=t.BG_HEADER,
            border=t.BORDER_LIGHT,
        )
        self._paint_check_indicator(
            self._check_indicator_images["disabled_checked"],
            background=t.BG_HEADER,
            border=t.BORDER_LIGHT,
            mark=t.TEXT_MUTED,
        )

        if not self._check_indicator_element_ready:
            try:
                style.element_create(
                    "GruvboxCheckbutton.indicator",
                    "image",
                    self._check_indicator_images["unchecked"],
                    ("disabled", "selected", self._check_indicator_images["disabled_checked"]),
                    ("disabled", self._check_indicator_images["disabled_unchecked"]),
                    ("pressed", "selected", self._check_indicator_images["checked_hover"]),
                    ("active", "selected", self._check_indicator_images["checked_hover"]),
                    ("selected", self._check_indicator_images["checked"]),
                    ("active", self._check_indicator_images["hover"]),
                )
            except tk.TclError:
                # 指示器元素可能已存在于当前 Tcl 解释器中，复用即可。
                pass
            self._check_indicator_element_ready = True

        style.layout(
            "TCheckbutton",
            [
                (
                    "Checkbutton.padding",
                    {
                        "sticky": "nswe",
                        "children": [
                            ("GruvboxCheckbutton.indicator", {"side": "left", "sticky": ""}),
                            (
                                "Checkbutton.focus",
                                {
                                    "side": "left",
                                    "sticky": "w",
                                    "children": [
                                        ("Checkbutton.label", {"sticky": "nswe"}),
                                    ],
                                },
                            ),
                        ],
                    },
                )
            ],
        )

    def _set_popdown_option_colors(self) -> None:
        """配置 Combobox 弹出下拉列表的 option 数据库颜色。"""
        t = self._theme
        opts = {
            "*Listbox.background": t.OPTION_IDLE_BG,
            "*Listbox.foreground": t.OPTION_IDLE_TEXT,
            "*Listbox.selectBackground": t.OPTION_ACTIVE_BG,
            "*Listbox.selectForeground": t.OPTION_ACTIVE_TEXT,
            "*Listbox.activeBackground": t.OPTION_HOVER_BG,
            "*Listbox.activeForeground": t.OPTION_HOVER_TEXT,
        }
        for key, val in opts.items():
            self.option_add(key, val)

    # 主题切换

    def _on_theme_toggle(self) -> None:
        """切换深色/浅色模式。"""
        if self._theme is GRUVBOX_DARK:
            self._theme = GRUVBOX_LIGHT
            self.btn_theme_toggle.configure(text=self._t("theme_dark"))
        else:
            self._theme = GRUVBOX_DARK
            self.btn_theme_toggle.configure(text=self._t("theme_light"))
        self._apply_theme()

    def _apply_theme(self) -> None:
        """实时应用当前主题到所有控件。"""
        self.configure(bg=self._theme.BG_MAIN)
        self._set_popdown_option_colors()
        self._setup_styles()

        # 鏇存柊 tk 鎺т欢
        if hasattr(self, "file_listbox"):
            self.file_listbox.configure(
                bg=self._theme.BG_SURFACE,
                fg=self._theme.TEXT_PRIMARY,
                selectbackground=self._theme.PRIMARY_LIGHT,
                selectforeground=self._theme.TEXT_PRIMARY,
            )
        if hasattr(self, "file_frame_container"):
            self.file_frame_container.configure(
                bg=self._theme.BG_SURFACE,
                highlightbackground=self._theme.BORDER_LIGHT,
            )

        if hasattr(self, "log_text"):
            self.log_text.configure(
                bg=self._theme.BG_SURFACE,
                fg=self._theme.TEXT_PRIMARY,
                insertbackground=self._theme.TEXT_SECONDARY,
                selectbackground=self._theme.PRIMARY_LIGHT,
                selectforeground=self._theme.TEXT_PRIMARY,
            )
            self.log_text.tag_configure("success", foreground=self._theme.SUCCESS)
            self.log_text.tag_configure("error", foreground=self._theme.DANGER)
            self.log_text.tag_configure("warning", foreground=self._theme.WARNING)
            self.log_text.tag_configure("info", foreground=self._theme.PRIMARY)
            self.log_text.tag_configure("skip", foreground=self._theme.TEXT_MUTED)
        if hasattr(self, "log_frame_container"):
            self.log_frame_container.configure(
                bg=self._theme.BG_SURFACE,
                highlightbackground=self._theme.BORDER_LIGHT,
            )

        if hasattr(self, "history_pending_listbox"):
            self.history_pending_listbox.configure(
                bg=self._theme.BG_SURFACE,
                fg=self._theme.TEXT_PRIMARY,
                selectbackground=self._theme.PRIMARY_LIGHT,
                selectforeground=self._theme.TEXT_PRIMARY,
            )
        if hasattr(self, "history_success_listbox"):
            self.history_success_listbox.configure(
                bg=self._theme.BG_SURFACE,
                fg=self._theme.TEXT_PRIMARY,
                selectbackground=self._theme.PRIMARY_LIGHT,
                selectforeground=self._theme.TEXT_PRIMARY,
            )
        if hasattr(self, "history_status_label"):
            self.history_status_label.configure(foreground=self._theme.TEXT_MUTED)

        if hasattr(self, "right_canvas"):
            self.right_canvas.configure(bg=self._theme.BG_SURFACE)

        # 鏇存柊鍙虫爮鎶樺彔缁勫ご閮?
        if hasattr(self, "right_content"):
            for wrapper in self.right_content.winfo_children():
                self._recolor_collapsible_header(wrapper)

        # 鏇存柊杩愯鐘舵€佸窘鏍囬鑹?        if hasattr(self, "lbl_run_state"):
            self._set_status(self._status_text, self._status_state)

    def _recolor_collapsible_header(self, wrapper) -> None:
        """递归为折叠组头部应用主题颜色。"""
        for child in wrapper.winfo_children():
            cls = child.winfo_class()
            if cls == "Frame":
                for sub in child.winfo_children():
                    scls = sub.winfo_class()
                    if scls == "Label":
                        text = sub.cget("text") or ""
                        if text in ("+", "-"):
                            sub.configure(bg=self._theme.PRIMARY_BG, fg=self._theme.PRIMARY)
                        else:
                            sub.configure(bg=self._theme.PRIMARY_BG, fg=self._theme.PRIMARY_DARK)
                child.configure(
                    bg=self._theme.PRIMARY_BG,
                    highlightbackground=self._theme.BORDER_LIGHT,
                )
            elif cls == "TFrame":
                self._recolor_collapsible_header(child)

    # ══ Internationalization Helper ═════════════════════════════════════

    def _effective_config(self) -> AppConfig:
        return self._config if self._config is not None else AppConfig()

    def _lang(self) -> str:
        code = (getattr(self, "ui_lang_code_var", tk.StringVar(value="zh")).get() or "zh").strip().lower()
        if code not in UI_LANG_CODES:
            return "zh"
        return code

    def _repair_ui_text(self, text: str) -> str:
        raw = str(text or "")
        if not raw:
            return raw
        marker_codes = {
            0x923B, 0x9234, 0x9359, 0x935A, 0x934A, 0x95C8,
            0x89D9, 0x6B0F, 0x59AF, 0x8FD9, 0x951B, 0x951F,
        }

        def _score(candidate: str) -> int:
            bad = 0
            good = 0
            for ch in candidate:
                code = ord(ch)
                if ch == "?":
                    bad += 3
                if 0xE000 <= code <= 0xF8FF:
                    bad += 4
                if code in marker_codes:
                    bad += 1
                if 0x4E00 <= code <= 0x9FFF:
                    good += 2
                elif ch.isascii() and (ch.isalnum() or ch in " -_.,:;()[]{}+/\\|@#%&*!?<>='\""):
                    good += 1
            return good - bad

        best = raw
        try:
            converted = raw.encode("gb18030").decode("utf-8")
            if _score(converted) > _score(best):
                best = converted
        except Exception:
            pass
        return best

    def _prefer_fallback_text(self, primary: str, fallback: str) -> str:
        text = self._repair_ui_text(primary)
        fallback_text = self._repair_ui_text(fallback)
        if not text:
            return fallback_text
        if self._lang() == "zh" and ("?" in text and any(ord(ch) > 127 for ch in text)):
            return fallback_text or text
        return text

    def _t(self, key: str) -> str:
        mapping = TEXTS.get(key)
        if not mapping:
            return key
        lang = self._lang()
        primary = mapping.get(lang, mapping.get("zh", key))
        fallback = mapping.get("en", key) if lang == "zh" else mapping.get("zh", key)
        return self._prefer_fallback_text(primary, fallback)

    def _panel_toggle_text(self, side: str, visible: bool) -> str:
        """统一生成左右栏切换按钮文本与箭头方向。"""
        is_left = side == "left"
        if visible:
            arrow = "◀" if is_left else "▶"
            label = self._t("toggle_left_hide" if is_left else "toggle_right_hide")
        else:
            arrow = "▶" if is_left else "◀"
            label = self._t("toggle_left_show" if is_left else "toggle_right_show")
        return f"{arrow} {label}"

    def _format_option_value(self, group: str, value: str) -> str:
        normalized = (value or "").strip()
        group_mapping = OPTION_LABELS.get(group, {})
        label_mapping = group_mapping.get(normalized)
        if label_mapping is None:
            return normalized
        lang = self._lang()
        primary = label_mapping.get(lang, label_mapping.get("zh", normalized))
        fallback = label_mapping.get("en", normalized) if lang == "zh" else label_mapping.get("zh", normalized)
        label = self._prefer_fallback_text(primary, fallback)
        return f"{label} ({normalized})"

    def _build_option_values(self, group: str, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(self._format_option_value(group, item) for item in values)

    def _parse_option_value(self, group: str, raw_text: str) -> str:
        text = (raw_text or "").strip()
        if not text:
            return ""

        group_mapping = OPTION_LABELS.get(group, {})
        if text in group_mapping:
            return text

        match = re.search(r"\(([^()]+)\)\s*$", text)
        if match:
            code = match.group(1).strip()
            if code in group_mapping:
                return code

        lowered = text.lower()
        for code, labels in group_mapping.items():
            zh_label = self._repair_ui_text(labels.get("zh") or "").strip().lower()
            en_label = self._repair_ui_text(labels.get("en") or "").strip().lower()
            if lowered in {zh_label, en_label, code.lower()}:
                return code
        return lowered

    def _set_option_var(self, var: tk.StringVar, group: str, value: str) -> None:
        var.set(self._format_option_value(group, value))

    def _option_plain_label(self, group: str, value: str) -> str:
        group_mapping = OPTION_LABELS.get(group, {})
        label_mapping = group_mapping.get((value or "").strip(), {})
        lang = self._lang()
        primary = label_mapping.get(lang, label_mapping.get("zh", value))
        fallback = label_mapping.get("en", value) if lang == "zh" else label_mapping.get("zh", value)
        return self._prefer_fallback_text(primary, fallback)

    def _parse_target_lang_value(self, raw_text: str) -> str:
        text = (raw_text or "").strip()
        if not text:
            return ""

        if text in TRANSLATION_TARGET_LANG_OPTIONS:
            return text

        group_mapping = OPTION_LABELS.get("target_language", {})
        match = re.search(r"\(([^()]+)\)\s*$", text)
        if match:
            code = match.group(1).strip()
            if code in TRANSLATION_TARGET_LANG_OPTIONS:
                return code

        lowered = text.lower()
        for code, labels in group_mapping.items():
            zh_label = self._repair_ui_text(labels.get("zh") or "").strip().lower()
            en_label = self._repair_ui_text(labels.get("en") or "").strip().lower()
            if lowered in {zh_label, en_label, code.lower()}:
                return code

        return text

    # 选项变量初始化

    def _refresh_option_vars_for_language(self) -> None:
        self._set_option_var(
            self.overwrite_var,
            "overwrite",
            self._parse_option_value("overwrite", self.overwrite_var.get()) or "skip",
        )
        self._set_option_var(
            self.output_mode_var,
            "output_mode",
            self._parse_option_value("output_mode", self.output_mode_var.get()) or "source_dir",
        )
        self._set_option_var(
            self.device_var,
            "device",
            self._parse_option_value("device", self.device_var.get()) or "auto",
        )
        self._set_option_var(
            self.compute_type_var,
            "compute",
            self._parse_option_value("compute", self.compute_type_var.get()) or "auto",
        )
        parsed_lang = self._parse_option_value("transcribe_language", self.language_var.get())
        if parsed_lang in TRANSCRIBE_LANGUAGE_OPTIONS:
            self._set_option_var(self.language_var, "transcribe_language", parsed_lang)
        self._set_option_var(
            self.optimize_align_mode_var,
            "align_mode",
            self._parse_option_value("align_mode", self.optimize_align_mode_var.get()) or "hybrid",
        )
        self._set_option_var(
            self.translate_bilingual_mode_var,
            "bilingual_mode",
            self._parse_option_value("bilingual_mode", self.translate_bilingual_mode_var.get()) or "inline",
        )
        parsed_target_lang = self._parse_target_lang_value(self.translate_target_lang_var.get())
        if parsed_target_lang in TRANSLATION_TARGET_LANG_OPTIONS:
            self._set_option_var(self.translate_target_lang_var, "target_language", parsed_target_lang)
        self._set_option_var(
            self.action_var,
            "action",
            self._parse_option_value("action", self.action_var.get()) or "generate",
        )
        chain_mode = self._parse_option_value("chain_mode", self.chain_mode_var.get()) or "none"
        if chain_mode not in CHAIN_MODE_OPTIONS:
            chain_mode = "none"
        self._set_option_var(self.chain_mode_var, "chain_mode", chain_mode)
        convert_target = self._parse_option_value("convert_target", self.convert_target_var.get()) or "srt"
        if convert_target not in CONVERT_TARGET_OPTIONS:
            convert_target = "srt"
        self._set_option_var(self.convert_target_var, "convert_target", convert_target)
        self._set_option_var(
            self.translate_provider_var,
            "provider",
            self._parse_option_value("provider", self.translate_provider_var.get()) or "openai_compatible",
        )

    def _init_option_vars(self) -> None:
        cfg = self._effective_config()

        self.ui_lang_code_var = tk.StringVar(value="zh")
        self.ui_lang_display_var = tk.StringVar(value=UI_LANG_DISPLAY["zh"])

        self.action_var = tk.StringVar(value="")
        self.chain_mode_var = tk.StringVar(value="")
        self.convert_target_var = tk.StringVar(value="")
        self.resume_var = tk.BooleanVar(value=True)
        self.recursive_var = tk.BooleanVar(value=bool(cfg.input.recursive))
        self.overwrite_var = tk.StringVar(value="")
        self.output_mode_var = tk.StringVar(value="")
        self.output_root_var = tk.StringVar(value=cfg.output.root or "")

        output_formats = {fmt.lower() for fmt in cfg.output.formats}
        self.format_vars = {
            "srt": tk.BooleanVar(value=True if not output_formats else "srt" in output_formats),
            "ass": tk.BooleanVar(value="ass" in output_formats),
            "vtt": tk.BooleanVar(value="vtt" in output_formats),
            "lrc": tk.BooleanVar(value="lrc" in output_formats),
            "json": tk.BooleanVar(value="json" in output_formats),
            "txt": tk.BooleanVar(value="txt" in output_formats),
            "txt_ts": tk.BooleanVar(value="txt_ts" in output_formats),
        }
        # 兼容既有测试与调用。
        self.format_srt_var = self.format_vars["srt"]
        self.format_txt_var = self.format_vars["txt"]

        self.language_var = tk.StringVar(value="")

        self.device_var = tk.StringVar(value="")
        self.compute_type_var = tk.StringVar(value="")

        self.extract_workers_var = tk.StringVar(value=str(cfg.runtime.pipeline.extract_workers))
        self.transcribe_workers_var = tk.StringVar(value=str(cfg.runtime.pipeline.transcribe_workers))
        self.write_workers_var = tk.StringVar(value=str(cfg.runtime.pipeline.write_workers))
        self.queue_size_var = tk.StringVar(value=str(cfg.runtime.pipeline.queue_size))

        self.retry_var = tk.StringVar(value=str(cfg.runtime.retry_on_failure))
        self.timeout_var = tk.StringVar(value=str(cfg.runtime.timeout_per_file))
        self.continue_on_error_var = tk.BooleanVar(value=bool(cfg.runtime.continue_on_error))

        self.state_enabled_var = tk.BooleanVar(value=bool(cfg.state.enabled))
        self.state_db_var = tk.StringVar(value=cfg.state.db_path or "auto")

        self.optimize_shift_ms_var = tk.StringVar(value=str(cfg.subtitle_tools.timing.shift_ms))
        self.optimize_merge_ms_var = tk.StringVar(value=str(cfg.subtitle_tools.timing.merge_threshold_ms))
        self.optimize_split_chars_var = tk.StringVar(value=str(cfg.subtitle_tools.timing.split_max_chars))
        self.optimize_align_mode_var = tk.StringVar(value="")
        self.optimize_output_dir_var = tk.StringVar(value="")

        self.translate_target_lang_var = tk.StringVar(
            value=cfg.subtitle_tools.translation.target_lang or "zh-CN"
        )
        self.translate_provider_var = tk.StringVar(value="")
        self.translate_base_url_var = tk.StringVar(
            value=cfg.subtitle_tools.translation.base_url or "https://api.openai.com/v1"
        )
        self.translate_model_var = tk.StringVar(
            value=cfg.subtitle_tools.translation.model or "gpt-4.1-mini"
        )
        self.translate_api_key_var = tk.StringVar(value=cfg.subtitle_tools.translation.api_key or "")
        self.translate_api_key_env_var = tk.StringVar(
            value=cfg.subtitle_tools.translation.api_key_env or "OPENAI_API_KEY"
        )
        self.translate_bilingual_mode_var = tk.StringVar(value="")
        self.translate_output_dir_var = tk.StringVar(value="")

        default_extract_lang = ""
        if cfg.subtitle_tools.extract.preferred_langs:
            default_extract_lang = str(cfg.subtitle_tools.extract.preferred_langs[0]).strip()
        self.extract_lang_var = tk.StringVar(value=default_extract_lang)
        self.extract_output_dir_var = tk.StringVar(value="")

        self._set_option_var(self.action_var, "action", "generate")
        self._set_option_var(self.overwrite_var, "overwrite", cfg.output.overwrite or "skip")
        self._set_option_var(self.output_mode_var, "output_mode", cfg.output.mode or "source_dir")
        self._set_option_var(self.language_var, "transcribe_language", cfg.transcribe.language or "auto")
        self._set_option_var(self.device_var, "device", cfg.model.device or "auto")
        self._set_option_var(self.compute_type_var, "compute", cfg.model.compute_type or "auto")
        self._set_option_var(self.optimize_align_mode_var, "align_mode", cfg.subtitle_tools.alignment.mode or "hybrid")
        self._set_option_var(self.translate_provider_var, "provider", cfg.subtitle_tools.translation.provider or "openai_compatible")
        self._set_option_var(self.translate_bilingual_mode_var, "bilingual_mode", "inline")
        self._set_option_var(self.chain_mode_var, "chain_mode", "none")
        self._set_option_var(self.convert_target_var, "convert_target", "srt")
        parsed_target_lang = self._parse_target_lang_value(self.translate_target_lang_var.get())
        if parsed_target_lang in TRANSLATION_TARGET_LANG_OPTIONS:
            self._set_option_var(self.translate_target_lang_var, "target_language", parsed_target_lang)

    # ══ Main UI Construction ════════════════════════════════════════════

    def _build_ui(self) -> None:
        """构建完整的用户界面结构。"""

        self._build_top_bar()
        self._build_main_pane_shell()
        self._build_main_pane_columns()
        self._bind_main_pane_layout_events()
        self._update_dynamic_inputs()

    def _build_main_pane_shell(self) -> None:
        """创建三栏区域外壳与 `Panedwindow` 容器。"""
        self.body = ttk.Frame(self, style="Surface.TFrame")
        self.body.pack(fill=tk.BOTH, expand=True, padx=Spacing.LG, pady=(0, Spacing.LG))

        self.main_pane = ttk.Panedwindow(self.body, orient=tk.HORIZONTAL)
        self.main_pane.pack(fill=tk.BOTH, expand=True)

    def _build_main_pane_columns(self) -> None:
        """创建左/中/右三栏控件并按标准顺序挂载。"""
        self.left_panel = self._create_main_side_panel("left_panel")
        self.center_panel = ttk.Frame(self.main_pane, style="Surface.TFrame")
        self.right_panel = self._create_main_side_panel("right_panel")
        self._build_left_panel(self.left_panel)
        self._build_center_panel(self.center_panel)
        self._build_right_panel(self.right_panel)
        self._rebuild_main_pane_children()
        self._initial_pane_layout_applied = False

    def _create_main_side_panel(self, text_key: str) -> ttk.Labelframe:
        """创建左右两侧统一风格的面板容器。"""
        return ttk.Labelframe(
            self.main_pane,
            text=self._t(text_key),
            style="Card.TLabelframe",
        )

    def _bind_main_pane_layout_events(self) -> None:
        """绑定三栏布局的尺寸约束与拖拽事件。"""
        self.main_pane.bind("<Configure>", self._on_main_pane_configure, add="+")
        self.main_pane.bind("<ButtonPress-1>", self._on_main_pane_press, add="+")
        self.main_pane.bind("<B1-Motion>", self._on_main_pane_drag_motion, add="+")
        self.main_pane.bind("<ButtonRelease-1>", self._on_main_pane_release, add="+")
        self.after_idle(self._apply_initial_pane_layout)
        self.after_idle(self._schedule_main_pane_constraint_update)

    def _build_top_bar(self) -> None:
        """构建顶栏工具栏。"""
        self.top_bar = ttk.Frame(self, style="Toolbar.TFrame")
        self.top_bar.pack(fill=tk.X)
        # 底部分隔线
        sep = ttk.Separator(self.top_bar, orient=tk.HORIZONTAL)
        sep.place(relx=0, rely=1.0, relwidth=1.0, anchor="sw", height=1)

        # 内边距容器
        inner = ttk.Frame(self.top_bar, style="Toolbar.TFrame")
        inner.pack(fill=tk.X, padx=Spacing.LG, pady=(Spacing.LG, Spacing.MD))

        # 最左侧：左栏切换按钮
        self.btn_toggle_left = ttk.Button(
            inner, text=self._panel_toggle_text("left", True),
            command=self._toggle_left_panel, style="Toggle.TButton",
        )
        self.btn_toggle_left.pack(side=tk.LEFT)

        # 左侧：文件操作
        left_group = ttk.Frame(inner, style="Toolbar.TFrame")
        left_group.pack(side=tk.LEFT, padx=(Spacing.LG, 0))

        # 文件操作按钮组
        self.btn_select_folder = ttk.Button(
            left_group, text='📁 ' + self._t("choose_folder"),
            command=self._select_folder,
        )
        self.btn_select_folder.pack(side=tk.LEFT)
        self.btn_select_files = ttk.Button(
            left_group, text='📂 ' + self._t("choose_file"),
            command=self._select_files,
        )
        self.btn_select_files.pack(side=tk.LEFT, padx=(Spacing.SM, 0))

        # 最右侧：右栏切换按钮
        right_edge_group = ttk.Frame(inner, style="Toolbar.TFrame")
        right_edge_group.pack(side=tk.RIGHT)
        self.btn_toggle_right = ttk.Button(
            right_edge_group, text=self._panel_toggle_text("right", True),
            command=self._toggle_right_panel, style="Toggle.TButton",
        )
        self.btn_toggle_right.pack(side=tk.RIGHT)

        # 右侧：保存配置 + 语言选择 + 主题切换
        right_group = ttk.Frame(inner, style="Toolbar.TFrame")
        right_group.pack(side=tk.RIGHT, padx=(0, Spacing.LG))

        self.lbl_ui_lang = ttk.Label(
            right_group, text=self._t("ui_language"),
            style="Caption.TLabel",
        )
        self.lbl_ui_lang.pack(side=tk.RIGHT, padx=(Spacing.LG, Spacing.SM))
        self.cmb_ui_lang = ttk.Combobox(
            right_group,
            textvariable=self.ui_lang_display_var,
            values=tuple(UI_LANG_DISPLAY.values()),
            state="readonly",
            width=8,
        )
        self.cmb_ui_lang.pack(side=tk.RIGHT)
        self.cmb_ui_lang.bind("<<ComboboxSelected>>", self._on_ui_language_changed)

        self.btn_theme_toggle = ttk.Button(
            right_group,
            text=self._t("theme_dark") if self._theme is GRUVBOX_LIGHT else self._t("theme_light"),
            command=self._on_theme_toggle,
            style="Toggle.TButton",
        )
        self.btn_theme_toggle.pack(side=tk.RIGHT, padx=(0, Spacing.LG))

        self.btn_save_config = ttk.Button(
            right_group,
            text='💾 ' + self._t("save_config"),
            command=self._on_save_config,
        )
        self.btn_save_config.pack(side=tk.RIGHT, padx=(0, Spacing.LG))

    # ══ Left Column: Basic Parameters ═══════════════════════════════════

    def _build_left_panel(self, parent: ttk.Labelframe) -> None:
        """构建左侧基础参数面板。"""
        frame = ttk.Frame(parent, style="Surface.TFrame")
        frame.pack(fill=tk.BOTH, expand=True, padx=Spacing.PANEL_PAD, pady=Spacing.PANEL_PAD)

        # 扫描设置组
        scan_group = self._create_section(frame, '扫描设置' if self._lang() == "zh" else "Scan Settings")
        self.chk_resume = ttk.Checkbutton(scan_group, text=self._t("resume"), variable=self.resume_var)
        self.chk_resume.pack(anchor=tk.W, pady=(0, Spacing.FIELD_GAP))
        self.chk_recursive = ttk.Checkbutton(scan_group, text=self._t("recursive"), variable=self.recursive_var)
        self.chk_recursive.pack(anchor=tk.W)

        ttk.Separator(frame, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=Spacing.SECTION_GAP)

        # ══ Output Settings Group ══
        output_group = self._create_section(frame, '输出设置' if self._lang() == "zh" else "Output Settings")

        self.lbl_overwrite = ttk.Label(output_group, text=self._t("overwrite"))
        self.lbl_overwrite.pack(anchor=tk.W, pady=(0, Spacing.XS))
        self.cmb_overwrite = ttk.Combobox(
            output_group,
            textvariable=self.overwrite_var,
            values=self._build_option_values("overwrite", OVERWRITE_OPTIONS),
            state="readonly",
            width=20,
        )
        self.cmb_overwrite.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))

        self.lbl_output_mode = ttk.Label(output_group, text=self._t("output_mode"))
        self.lbl_output_mode.pack(anchor=tk.W, pady=(0, Spacing.XS))
        self.mode_box = ttk.Combobox(
            output_group,
            textvariable=self.output_mode_var,
            values=self._build_option_values("output_mode", OUTPUT_MODE_OPTIONS),
            state="readonly",
            width=20,
        )
        self.mode_box.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self.mode_box.bind("<<ComboboxSelected>>", lambda _e: self._update_dynamic_inputs())

        self.lbl_output_root = ttk.Label(output_group, text=self._t("output_root"))
        self.lbl_output_root.pack(anchor=tk.W, pady=(0, Spacing.XS))
        self.entry_output_root = ttk.Entry(output_group, textvariable=self.output_root_var)
        self.entry_output_root.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))

        self.lbl_output_formats = ttk.Label(output_group, text=self._t("output_formats"))
        self.lbl_output_formats.pack(anchor=tk.W, pady=(0, Spacing.XS))
        fmt_grid = ttk.Frame(output_group, style="Surface.TFrame")
        fmt_grid.pack(anchor=tk.W, fill=tk.X)
        fmt_order = ("srt", "ass", "vtt", "lrc", "json", "txt", "txt_ts")
        for idx, fmt in enumerate(fmt_order):
            row = idx // 3
            col = idx % 3
            ttk.Checkbutton(
                fmt_grid, text=fmt.upper(), variable=self.format_vars[fmt],
            ).grid(row=row, column=col, sticky="w", padx=(0, Spacing.MD), pady=(0, Spacing.XS))

        ttk.Separator(frame, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=Spacing.SECTION_GAP)

        # 转写设置组
        trans_group = self._create_section(frame, '转写设置' if self._lang() == "zh" else "Transcription")
        self.lbl_transcribe_lang = ttk.Label(trans_group, text=self._t("transcribe_language"))
        self.lbl_transcribe_lang.pack(anchor=tk.W, pady=(0, Spacing.XS))
        self.cmb_language = ttk.Combobox(
            trans_group,
            textvariable=self.language_var,
            values=self._build_option_values("transcribe_language", TRANSCRIBE_LANGUAGE_OPTIONS),
            state="normal",
            width=24,
        )
        self.cmb_language.pack(anchor=tk.W, fill=tk.X)

    def _create_section(self, parent: ttk.Frame, title: str) -> ttk.Frame:
        """创建一个带标题的分组区域。"""
        group = ttk.Frame(parent, style="Surface.TFrame")
        group.pack(fill=tk.X, pady=(0, 0))
        lbl = ttk.Label(group, text=title, style="SectionTitle.TLabel")
        lbl.pack(anchor=tk.W, pady=(0, Spacing.FIELD_GAP))
        return group

    # 中栏：文件列表 + 日志 + 进度 + 操作

    def _build_center_panel(self, parent: ttk.Frame) -> None:
        """构建中部主内容区。"""
        parent.grid_rowconfigure(0, weight=1, uniform="center_main_rows")
        parent.grid_rowconfigure(1, weight=0)
        parent.grid_rowconfigure(2, weight=1, uniform="center_main_rows")
        parent.grid_rowconfigure(3, weight=0)
        parent.grid_columnconfigure(0, weight=1)

        # 文件列表面板（标题在框外）
        file_section = ttk.Frame(parent, style="Surface.TFrame")
        file_section.grid(row=0, column=0, sticky="nsew")
        file_section.grid_rowconfigure(1, weight=1)
        file_section.grid_columnconfigure(0, weight=1)

        file_header = ttk.Frame(file_section, style="Surface.TFrame")
        file_header.grid(row=0, column=0, sticky="ew")
        self.lbl_pending_files = ttk.Label(file_header, text=self._t("pending_files"), style="SectionTitle.TLabel")
        self.lbl_pending_files.pack(side=tk.LEFT)
        self.path_label = ttk.Label(
            file_header,
            text=f"({self._t('path_hint_video')})",
            style="Caption.TLabel",
        )
        self.path_label.pack(side=tk.LEFT, padx=(Spacing.SM, 0))

        file_frame = tk.Frame(
            file_section,
            bg=self._theme.BG_SURFACE,
            highlightbackground=self._theme.BORDER_LIGHT,
            highlightthickness=1,
            bd=0,
        )
        self.file_frame_container = file_frame
        file_frame.grid(row=1, column=0, sticky="nsew", pady=(Spacing.XS, 0))
        file_frame.grid_rowconfigure(0, weight=1)
        file_frame.grid_columnconfigure(0, weight=1)

        # 自定义 Listbox 样式
        self.file_listbox = tk.Listbox(
            file_frame,
            selectmode=tk.EXTENDED,
            font=self._fonts.BODY,
            bg=self._theme.BG_SURFACE,
            fg=self._theme.TEXT_PRIMARY,
            selectbackground=self._theme.PRIMARY_LIGHT,
            selectforeground=self._theme.TEXT_PRIMARY,
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
        )
        left_scroll = ttk.Scrollbar(
            file_frame, orient=tk.VERTICAL, command=self.file_listbox.yview,
            style="Vertical.TScrollbar",
        )
        self.file_listbox.configure(yscrollcommand=left_scroll.set)
        self.file_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(Spacing.XS, 0), pady=Spacing.XS)
        left_scroll.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, Spacing.XS), pady=Spacing.XS)

        # ══ File List Operation Bar ══
        list_actions = ttk.Frame(parent, style="Surface.TFrame")
        list_actions.grid(row=1, column=0, sticky="ew", pady=(Spacing.SM, 0))
        list_action_button_width = 12
        self.btn_remove_selected = ttk.Button(
            list_actions,
            text="✕ " + self._t("remove_selected"),
            command=self._remove_selected_files,
            style="Small.TButton",
            width=list_action_button_width,
        )
        self.btn_remove_selected.pack(side=tk.LEFT)
        self.btn_clear_list = ttk.Button(
            list_actions,
            text='🗑 ' + self._t("clear_list"),
            command=self._clear_file_list,
            style="Small.TButton",
            width=list_action_button_width,
        )
        self.btn_clear_list.pack(side=tk.LEFT, padx=(Spacing.SM, 0))

        # 日志面板（标题在框外）
        log_section = ttk.Frame(parent, style="Surface.TFrame")
        log_section.grid(row=2, column=0, sticky="nsew", pady=(Spacing.XS, 0))
        log_section.grid_rowconfigure(1, weight=1)
        log_section.grid_columnconfigure(0, weight=1)

        log_header = ttk.Frame(log_section, style="Surface.TFrame")
        log_header.grid(row=0, column=0, sticky="ew")
        self.lbl_run_logs = ttk.Label(log_header, text=self._t("run_logs"), style="SectionTitle.TLabel")
        self.lbl_run_logs.pack(side=tk.LEFT)
        self.btn_check_env = ttk.Button(
            log_header,
            text=self._t("check_env"),
            command=self._on_check_environment,
            style="Small.TButton",
        )
        self.btn_check_env.pack(side=tk.RIGHT)
        self.lbl_run_state = ttk.Label(
            log_header,
            text=f"({self._t('status_ready')})",
            font=self._fonts.STATUS,
            foreground=self._theme.TEXT_MUTED,
        )
        self.lbl_run_state.pack(side=tk.LEFT, padx=(Spacing.SM, 0))

        # 使用普通边框容器，避免 Labelframe 在空标题时仍预留标题槽高度。
        log_frame = tk.Frame(
            log_section,
            bg=self._theme.BG_SURFACE,
            highlightbackground=self._theme.BORDER_LIGHT,
            highlightthickness=1,
            bd=0,
        )
        self.log_frame_container = log_frame
        log_frame.grid(row=1, column=0, sticky="nsew", pady=(Spacing.XS, 0))
        log_frame.grid_rowconfigure(0, weight=1)
        log_frame.grid_columnconfigure(0, weight=1)

        self.log_text = tk.Text(
            log_frame,
            state=tk.DISABLED,
            wrap=tk.WORD,
            height=8,
            font=self._fonts.MONO,
            bg=self._theme.BG_SURFACE,
            fg=self._theme.TEXT_PRIMARY,
            insertbackground=self._theme.TEXT_SECONDARY,
            selectbackground=self._theme.PRIMARY_LIGHT,
            selectforeground=self._theme.TEXT_PRIMARY,
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
            padx=Spacing.SM,
            pady=Spacing.SM,
        )
        right_scroll = ttk.Scrollbar(
            log_frame, orient=tk.VERTICAL, command=self.log_text.yview,
            style="Vertical.TScrollbar",
        )
        self.log_text.configure(yscrollcommand=right_scroll.set)
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=(Spacing.XS, 0), pady=Spacing.XS)
        right_scroll.grid(row=0, column=1, sticky="ns", padx=(0, Spacing.XS), pady=Spacing.XS)

        # 日志文字标签（彩色日志标记）
        self.log_text.tag_configure("success", foreground="#059669")
        self.log_text.tag_configure("error", foreground="#DC2626")
        self.log_text.tag_configure("warning", foreground="#D97706")
        self.log_text.tag_configure("info", foreground=self._theme.PRIMARY)
        self.log_text.tag_configure("skip", foreground=self._theme.TEXT_MUTED)

        # ══ Progress and Operation Area ══
        progress_frame = ttk.Frame(parent, style="Surface.TFrame")
        progress_frame.grid(row=3, column=0, sticky="ew", pady=(Spacing.LG, 0))

        # 进度条
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ttk.Progressbar(progress_frame, variable=self.progress_var, maximum=100.0)
        self.progress_bar.pack(fill=tk.X)

        # 操作行：模式选择 + 串联开关，再下一行放主控制按钮。
        action_area = ttk.Frame(progress_frame, style="Surface.TFrame")
        action_area.pack(fill=tk.X, pady=(Spacing.XS, 0))

        action_row1 = ttk.Frame(action_area, style="Surface.TFrame")
        action_row1.pack(fill=tk.X)
        action_selector_width = 16

        self.lbl_action_mode = ttk.Label(action_row1, text=self._t("mode"))
        self.lbl_action_mode.pack(side=tk.LEFT)
        self.action_box = ttk.Combobox(
            action_row1,
            textvariable=self.action_var,
            values=self._build_option_values("action", ACTION_OPTIONS),
            state="readonly",
            width=action_selector_width,
        )
        self.action_box.pack(side=tk.LEFT, padx=(Spacing.SM, Spacing.LG))
        self.action_box.bind("<<ComboboxSelected>>", lambda _e: self._update_dynamic_inputs())

        self.lbl_action_aux = ttk.Label(action_row1, text=self._t("chain_mode"))
        self.lbl_action_aux.pack(side=tk.LEFT)
        self.action_aux_box = ttk.Combobox(
            action_row1,
            textvariable=self.chain_mode_var,
            values=self._build_option_values("chain_mode", CHAIN_MODE_OPTIONS_BY_ACTION["generate"]),
            state="readonly",
            width=action_selector_width,
        )
        self.action_aux_box.pack(side=tk.LEFT, padx=(Spacing.SM, 0))

        # 主控制按钮栏
        button_bar = ttk.Frame(progress_frame, style="Surface.TFrame")
        button_bar.pack(fill=tk.X, pady=(Spacing.LG, 0))
        main_action_button_width = 12

        self.btn_start = ttk.Button(
            button_bar,
            text=self._t("run_selected"),
            command=self._on_start,
            style="ActionPrimary.TButton",
            width=main_action_button_width,
        )
        self.btn_start.pack(side=tk.LEFT)

        self.btn_pause = ttk.Button(
            button_bar,
            text=self._t("pause"),
            command=self._on_pause,
            state=tk.DISABLED,
            style="Action.TButton",
            width=main_action_button_width,
        )
        self.btn_pause.pack(side=tk.LEFT, padx=(Spacing.MD, 0))

        self.btn_stop = ttk.Button(
            button_bar,
            text=self._t("stop"),
            command=self._on_stop,
            state=tk.DISABLED,
            style="ActionDanger.TButton",
            width=main_action_button_width,
        )
        self.btn_stop.pack(side=tk.LEFT, padx=(Spacing.MD, 0))

        # 鍗犱綅寮规€х┖闂?
        spacer = ttk.Frame(button_bar, style="Surface.TFrame")
        spacer.pack(side=tk.LEFT, fill=tk.X, expand=True)

    # ══ Right Column: Advanced Parameters ═══════════════════════════════

    def _build_right_panel(self, parent: ttk.Labelframe) -> None:
        """构建右侧高级参数面板（可滚动）。"""
        container = ttk.Frame(parent, style="Surface.TFrame")
        container.pack(fill=tk.BOTH, expand=True, padx=Spacing.PANEL_PAD, pady=Spacing.PANEL_PAD)

        self.right_canvas = tk.Canvas(
            container,
            highlightthickness=0,
            bg=self._theme.BG_SURFACE,
        )
        scrollbar = ttk.Scrollbar(
            container, orient=tk.VERTICAL, command=self.right_canvas.yview,
            style="Vertical.TScrollbar",
        )
        self.right_canvas.configure(yscrollcommand=scrollbar.set)
        self.right_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.right_content = ttk.Frame(self.right_canvas, style="Surface.TFrame")
        self._right_canvas_window = self.right_canvas.create_window((0, 0), window=self.right_content, anchor="nw")

        self.right_content.bind("<Configure>", self._on_right_content_configure)
        self.right_canvas.bind("<Configure>", self._sync_right_panel_width)

        # 运行参数组
        runtime_group = self._create_collapsible_group(self.right_content, self._t("group_runtime"), expanded=False)
        self._add_form_field(runtime_group, self._t("device"), is_first=True)
        self.cmb_device = ttk.Combobox(
            runtime_group,
            textvariable=self.device_var,
            values=self._build_option_values("device", DEVICE_OPTIONS),
            state="readonly",
            width=18,
        )
        self.cmb_device.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))

        self._add_form_field(runtime_group, self._t("compute_type"))
        self.cmb_compute_type = ttk.Combobox(
            runtime_group,
            textvariable=self.compute_type_var,
            values=self._build_option_values("compute", COMPUTE_OPTIONS),
            state="readonly",
            width=18,
        )
        self.cmb_compute_type.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))

        self._add_form_field(runtime_group, self._t("extract_workers"))
        ttk.Entry(runtime_group, textvariable=self.extract_workers_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        self._add_form_field(runtime_group, self._t("transcribe_workers"))
        ttk.Entry(runtime_group, textvariable=self.transcribe_workers_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        self._add_form_field(runtime_group, self._t("write_workers"))
        ttk.Entry(runtime_group, textvariable=self.write_workers_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        self._add_form_field(runtime_group, self._t("queue_size"))
        ttk.Entry(runtime_group, textvariable=self.queue_size_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        self._add_form_field(runtime_group, self._t("retry"))
        ttk.Entry(runtime_group, textvariable=self.retry_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        self._add_form_field(runtime_group, self._t("timeout"))
        ttk.Entry(runtime_group, textvariable=self.timeout_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        ttk.Separator(runtime_group, orient=tk.HORIZONTAL).pack(
            fill=tk.X, pady=(Spacing.SM, Spacing.FIELD_GAP),
        )

        self.chk_continue_on_error = ttk.Checkbutton(
            runtime_group,
            text=self._t("continue_on_error"),
            variable=self.continue_on_error_var,
        )
        self.chk_continue_on_error.pack(anchor=tk.W, pady=(0, Spacing.FIELD_GAP))

        self.chk_state_enabled = ttk.Checkbutton(
            runtime_group,
            text=self._t("state_enabled"),
            variable=self.state_enabled_var,
            command=self._update_dynamic_inputs,
        )
        self.chk_state_enabled.pack(anchor=tk.W, pady=(0, Spacing.FIELD_GAP))

        self._add_form_field(runtime_group, self._t("state_db_path"))
        self.entry_state_db = ttk.Entry(runtime_group, textvariable=self.state_db_var)
        self.entry_state_db.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))

        # ══ History Records Group ══
        history_group = self._create_collapsible_group(self.right_content, self._t("group_history"), expanded=False)

        history_top = ttk.Frame(history_group, style="Surface.TFrame")
        history_top.pack(fill=tk.X, pady=(0, Spacing.SM))

        pending_frame = ttk.Labelframe(history_top, text=self._t("history_pending"), style="Card.TLabelframe")
        pending_frame.pack(fill=tk.BOTH, pady=(0, Spacing.SM))
        pending_body = ttk.Frame(pending_frame, style="Surface.TFrame")
        pending_body.pack(fill=tk.BOTH, expand=True, padx=Spacing.SM, pady=Spacing.SM)
        pending_body.grid_columnconfigure(0, weight=1)
        pending_body.grid_rowconfigure(0, weight=1)
        self.history_pending_listbox = tk.Listbox(
            pending_body,
            height=7,
            bg=self._theme.BG_SURFACE,
            fg=self._theme.TEXT_PRIMARY,
            selectbackground=self._theme.PRIMARY_LIGHT,
            selectforeground=self._theme.TEXT_PRIMARY,
            activestyle="none",
            relief=tk.FLAT,
            borderwidth=0,
            highlightthickness=0,
            font=self._fonts.SMALL,
        )
        self.history_pending_listbox.grid(row=0, column=0, sticky="nsew")
        self.history_pending_vscroll = ttk.Scrollbar(
            pending_body,
            orient=tk.VERTICAL,
            command=self.history_pending_listbox.yview,
            style="Slim.Vertical.TScrollbar",
        )
        self.history_pending_vscroll.grid(row=0, column=1, sticky="ns", padx=(Spacing.XS, 0))
        self.history_pending_hscroll = ttk.Scrollbar(
            pending_body,
            orient=tk.HORIZONTAL,
            command=self.history_pending_listbox.xview,
            style="Slim.Horizontal.TScrollbar",
        )
        self.history_pending_hscroll.grid(row=1, column=0, sticky="ew", pady=(Spacing.XS, 0))
        self.history_pending_listbox.configure(
            yscrollcommand=self.history_pending_vscroll.set,
            xscrollcommand=self.history_pending_hscroll.set,
        )

        success_frame = ttk.Labelframe(history_top, text=self._t("history_succeeded"), style="Card.TLabelframe")
        success_frame.pack(fill=tk.BOTH, pady=(0, Spacing.SM))
        success_body = ttk.Frame(success_frame, style="Surface.TFrame")
        success_body.pack(fill=tk.BOTH, expand=True, padx=Spacing.SM, pady=Spacing.SM)
        success_body.grid_columnconfigure(0, weight=1)
        success_body.grid_rowconfigure(0, weight=1)
        self.history_success_listbox = tk.Listbox(
            success_body,
            height=7,
            bg=self._theme.BG_SURFACE,
            fg=self._theme.TEXT_PRIMARY,
            selectbackground=self._theme.PRIMARY_LIGHT,
            selectforeground=self._theme.TEXT_PRIMARY,
            activestyle="none",
            relief=tk.FLAT,
            borderwidth=0,
            highlightthickness=0,
            font=self._fonts.SMALL,
        )
        self.history_success_listbox.grid(row=0, column=0, sticky="nsew")
        self.history_success_vscroll = ttk.Scrollbar(
            success_body,
            orient=tk.VERTICAL,
            command=self.history_success_listbox.yview,
            style="Slim.Vertical.TScrollbar",
        )
        self.history_success_vscroll.grid(row=0, column=1, sticky="ns", padx=(Spacing.XS, 0))
        self.history_success_hscroll = ttk.Scrollbar(
            success_body,
            orient=tk.HORIZONTAL,
            command=self.history_success_listbox.xview,
            style="Slim.Horizontal.TScrollbar",
        )
        self.history_success_hscroll.grid(row=1, column=0, sticky="ew", pady=(Spacing.XS, 0))
        self.history_success_listbox.configure(
            yscrollcommand=self.history_success_vscroll.set,
            xscrollcommand=self.history_success_hscroll.set,
        )
        self._bind_history_listbox_mousewheel(self.history_pending_listbox)
        self._bind_history_listbox_mousewheel(self.history_success_listbox)

        self.history_status_var = tk.StringVar(value=self._t("history_status_disabled"))
        self.history_status_label = ttk.Label(
            history_group,
            textvariable=self.history_status_var,
            style="Caption.TLabel",
        )
        self.history_status_label.pack(anchor=tk.W, pady=(0, Spacing.SM))

        history_tools = ttk.Frame(history_group, style="Surface.TFrame")
        history_tools.pack(fill=tk.X)
        history_tools.grid_columnconfigure(0, weight=1, uniform="history-tools")
        history_tools.grid_columnconfigure(1, weight=1, uniform="history-tools")
        history_tools.grid_columnconfigure(2, weight=1, uniform="history-tools")
        self.btn_history_refresh = ttk.Button(
            history_tools,
            text=self._t("history_refresh"),
            command=self._refresh_history_records,
            style="HistoryAction.TButton",
        )
        self.btn_history_refresh.grid(row=0, column=0, sticky="ew", padx=(0, Spacing.XS))
        self.btn_history_clear = ttk.Button(
            history_tools,
            text=self._t("history_clear_succeeded"),
            command=self._clear_succeeded_history_records,
            style="HistoryActionPrimary.TButton",
        )
        self.btn_history_clear.grid(row=0, column=1, sticky="ew", padx=(Spacing.XS, Spacing.XS))
        self.btn_history_clear_all = ttk.Button(
            history_tools,
            text=self._t("history_clear_all"),
            command=self._clear_all_history_records,
            style="HistoryDanger.TButton",
        )
        self.btn_history_clear_all.grid(row=0, column=2, sticky="ew", padx=(Spacing.XS, 0))

        # ══ Subtitle Optimization Group ══
        optimize_group = self._create_collapsible_group(self.right_content, self._t("group_optimize"), expanded=False)
        self._add_form_field(optimize_group, self._t("shift_ms"), is_first=True)
        ttk.Entry(optimize_group, textvariable=self.optimize_shift_ms_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )
        self._add_form_field(optimize_group, self._t("merge_ms"))
        ttk.Entry(optimize_group, textvariable=self.optimize_merge_ms_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )
        self._add_form_field(optimize_group, self._t("split_chars"))
        ttk.Entry(optimize_group, textvariable=self.optimize_split_chars_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )
        self._add_form_field(optimize_group, self._t("align_mode"))
        self.cmb_align_mode = ttk.Combobox(
            optimize_group,
            textvariable=self.optimize_align_mode_var,
            values=self._build_option_values("align_mode", ALIGN_MODE_OPTIONS),
            state="readonly",
            width=18,
        )
        self.cmb_align_mode.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(optimize_group, self._t("optional_output_dir"))
        ttk.Entry(optimize_group, textvariable=self.optimize_output_dir_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        # ══ Subtitle Translation Group ══
        translate_group = self._create_collapsible_group(self.right_content, self._t("group_translate"), expanded=False)
        self._add_form_field(translate_group, self._t("provider"), is_first=True)
        self.cmb_provider = ttk.Combobox(
            translate_group,
            textvariable=self.translate_provider_var,
            values=self._build_option_values("provider", TRANSLATION_PROVIDER_OPTIONS),
            state="normal",
            width=26,
        )
        self.cmb_provider.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("base_url"))
        self.cmb_translate_base_url = ttk.Combobox(
            translate_group,
            textvariable=self.translate_base_url_var,
            values=TRANSLATION_BASE_URL_OPTIONS,
            state="normal",
            width=26,
        )
        self.cmb_translate_base_url.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("model"))
        self.cmb_translate_model = ttk.Combobox(
            translate_group,
            textvariable=self.translate_model_var,
            values=TRANSLATION_MODEL_OPTIONS,
            state="normal",
            width=26,
        )
        self.cmb_translate_model.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("api_key"))
        ttk.Entry(
            translate_group,
            textvariable=self.translate_api_key_var,
            show="*",
        ).pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("api_key_env"))
        self.cmb_translate_api_key_env = ttk.Combobox(
            translate_group,
            textvariable=self.translate_api_key_env_var,
            values=TRANSLATION_API_KEY_ENV_OPTIONS,
            state="normal",
            width=26,
        )
        self.cmb_translate_api_key_env.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("target_lang"))
        self.cmb_translate_target_lang = ttk.Combobox(
            translate_group,
            textvariable=self.translate_target_lang_var,
            values=self._build_option_values("target_language", TRANSLATION_TARGET_LANG_OPTIONS),
            state="normal",
            width=24,
        )
        self.cmb_translate_target_lang.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("bilingual_mode"))
        self.cmb_bilingual_mode = ttk.Combobox(
            translate_group,
            textvariable=self.translate_bilingual_mode_var,
            values=self._build_option_values("bilingual_mode", BILINGUAL_MODE_OPTIONS),
            state="readonly",
            width=18,
        )
        self.cmb_bilingual_mode.pack(anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP))
        self._add_form_field(translate_group, self._t("optional_output_dir"))
        ttk.Entry(translate_group, textvariable=self.translate_output_dir_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        # ══ Subtitle Extraction Group ══
        extract_group = self._create_collapsible_group(self.right_content, self._t("group_extract"), expanded=False)
        self._add_form_field(extract_group, self._t("extract_lang"), is_first=True)
        ttk.Entry(extract_group, textvariable=self.extract_lang_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )
        self._add_form_field(extract_group, self._t("optional_output_dir"))
        ttk.Entry(extract_group, textvariable=self.extract_output_dir_var).pack(
            anchor=tk.W, fill=tk.X, pady=(0, Spacing.FIELD_GAP),
        )

        self._refresh_history_records()
        self._bind_right_panel_mousewheel()

    def _add_form_field(self, parent: ttk.Frame, label: str, *, is_first: bool = False) -> None:
        """添加一个表单标签，统一间距。"""
        pady_top = (0, Spacing.XS) if is_first else (Spacing.FIELD_GAP, Spacing.XS)
        ttk.Label(parent, text=label).pack(anchor=tk.W, pady=pady_top)

    # 可折叠分组

    def _create_collapsible_group(
        self,
        parent: ttk.Frame,
        title: str,
        *,
        expanded: bool,
    ) -> ttk.Frame:
        """创建带折叠功能的分组，使用自定义头部样式。"""
        wrapper = ttk.Frame(parent, style="Surface.TFrame")
        wrapper.pack(fill=tk.X, pady=(0, Spacing.GROUP_GAP))

        # 折叠体
        body = ttk.Frame(wrapper, style="Surface.TFrame")
        state = {"expanded": bool(expanded)}

        # 折叠头部：使用自定义 Frame + Label 模拟更现代的标题区。
        header_frame = tk.Frame(
            wrapper,
            bg=self._theme.PRIMARY_BG,
            highlightbackground=self._theme.BORDER_LIGHT,
            highlightthickness=1,
            cursor="hand2",
        )

        indicator = tk.Label(
            header_frame,
            text="-" if expanded else "+",
            bg=self._theme.PRIMARY_BG,
            fg=self._theme.PRIMARY,
            font=self._fonts.SMALL,
            cursor="hand2",
        )
        indicator.pack(side=tk.LEFT, padx=(Spacing.MD, Spacing.SM), pady=Spacing.SM)

        title_label = tk.Label(
            header_frame,
            text=title,
            bg=self._theme.PRIMARY_BG,
            fg=self._theme.PRIMARY_DARK,
            font=self._fonts.BODY_BOLD,
            cursor="hand2",
        )
        title_label.pack(side=tk.LEFT, pady=Spacing.SM)

        def _toggle(event=None) -> None:
            state["expanded"] = not state["expanded"]
            if state["expanded"]:
                body.pack(fill=tk.X, padx=(Spacing.LG, 0), pady=(0, Spacing.SM))
                indicator.configure(text="-")
            else:
                body.pack_forget()
                indicator.configure(text="+")
            self._schedule_right_scrollregion_update()

        # 点击标题区任意元素都可折叠/展开当前分组。
        for w in (header_frame, indicator, title_label):
            w.bind("<Button-1>", _toggle)

        header_frame.pack(fill=tk.X)
        if expanded:
            body.pack(fill=tk.X, padx=(Spacing.LG, 0), pady=(0, Spacing.SM))
        return body

    # ══ Scrolling and Layout Helper ═════════════════════════════════════

    def _on_main_pane_configure(self, _event=None) -> None:
        if self._pane_dragging:
            return
        self._schedule_main_pane_constraint_update()

    def _schedule_main_pane_constraint_update(self) -> None:
        if self._pane_constraint_update_pending:
            return
        self._pane_constraint_update_pending = True
        self.after_idle(self._run_main_pane_constraint_update)

    def _run_main_pane_constraint_update(self) -> None:
        self._pane_constraint_update_pending = False
        if self._pane_dragging:
            return
        self._enforce_main_pane_constraints()

    def _apply_initial_pane_layout(self) -> None:
        """首次构建 UI 后按权重设置三栏初始宽度比例。"""
        if self._initial_pane_layout_applied or not hasattr(self, "main_pane"):
            return

        if self._pane_visibility_key() != (True, True):
            self._initial_pane_layout_applied = True
            return

        total_width = self._main_pane_total_width()
        if total_width <= 1:
            # 几何尺寸尚未稳定，稍后重试一次。
            self.after(30, self._apply_initial_pane_layout)
            return

        self._apply_visible_pane_widths(self._default_visible_pane_widths(total_width, True, True))
        self._initial_pane_layout_applied = True
        self._capture_visible_pane_layout_snapshot()
        self._schedule_main_pane_constraint_update()

    def _pane_visibility_key(self) -> tuple[bool, bool]:
        """返回当前左右栏可见性，用于选择布局快照。"""
        return self._left_visible, self._right_visible

    def _main_pane_total_width(self) -> int:
        """读取当前主分栏总宽度。"""
        if not hasattr(self, "main_pane"):
            return 0
        return int(self.main_pane.winfo_width())

    def _rebuild_main_pane_children(self) -> None:
        """按左/中/右固定顺序重建当前可见分栏。"""
        if not hasattr(self, "main_pane"):
            return

        panes = (
            (self._left_visible, self.left_panel, self.PANE_LEFT_WEIGHT),
            (True, self.center_panel, self.PANE_CENTER_WEIGHT),
            (self._right_visible, self.right_panel, self.PANE_RIGHT_WEIGHT),
        )
        for _visible, widget, _weight in panes:
            with contextlib.suppress(tk.TclError):
                self.main_pane.forget(widget)
        for visible, widget, weight in panes:
            if visible:
                self.main_pane.add(widget, weight=weight)

    def _capture_visible_pane_layout_snapshot(self) -> None:
        """记录当前可见组合对应的 sash 比例。"""
        if not hasattr(self, "main_pane"):
            return

        key = self._pane_visibility_key()
        total_width = self._main_pane_total_width()
        if total_width <= 1 or key == (False, False):
            return

        try:
            if key == (True, True):
                sash0 = int(self.main_pane.sashpos(0))
                sash1 = int(self.main_pane.sashpos(1))
                if sash1 <= sash0:
                    return
                ratios = (
                    min(max(float(sash0) / float(total_width), 0.0), 1.0),
                    min(max(float(sash1) / float(total_width), 0.0), 1.0),
                )
            else:
                sash0 = int(self.main_pane.sashpos(0))
                ratios = (min(max(float(sash0) / float(total_width), 0.0), 1.0),)
        except tk.TclError:
            return

        self._pane_layout_snapshots[key] = ratios

    def _apply_visible_pane_layout_snapshot(self) -> bool:
        """按当前可见组合恢复最近一次手动布局。"""
        if not hasattr(self, "main_pane"):
            return False

        key = self._pane_visibility_key()
        ratios = self._pane_layout_snapshots.get(key)
        total_width = self._main_pane_total_width()
        if not ratios or total_width <= 1:
            return False

        try:
            if key == (True, True) and len(ratios) == 2:
                sash0 = max(0, min(int(round(total_width * ratios[0])), total_width - 1))
                sash1 = max(sash0, min(int(round(total_width * ratios[1])), total_width - 1))
                self.main_pane.sashpos(0, sash0)
                self.main_pane.sashpos(1, sash1)
                return True
            if key in {(True, False), (False, True)} and len(ratios) == 1:
                sash0 = max(0, min(int(round(total_width * ratios[0])), total_width - 1))
                self.main_pane.sashpos(0, sash0)
                return True
        except tk.TclError:
            return False
        return False

    def _default_visible_pane_widths(
        self,
        total_width: int,
        has_left: bool,
        has_right: bool,
    ) -> tuple[int, ...]:
        """按最小宽度与权重计算当前可见组合的默认宽度。"""

        left_min, center_min, right_min = self._effective_pane_min_widths(
            total_width,
            has_left,
            has_right,
        )

        def _allocate_pair(min_a: int, min_b: int, weight_a: int, weight_b: int) -> tuple[int, int]:
            weight_sum = max(1, int(weight_a) + int(weight_b))
            extra = max(0, total_width - (min_a + min_b))
            width_a = min_a + round(extra * int(weight_a) / weight_sum)
            width_b = total_width - width_a
            if width_b < min_b:
                shortage = min_b - width_b
                width_a -= min(shortage, width_a - min_a)
                width_b = total_width - width_a
            if width_a < min_a:
                shortage = min_a - width_a
                width_b -= min(shortage, width_b - min_b)
                width_a = total_width - width_b
            return max(0, int(width_a)), max(0, int(width_b))

        if has_left and has_right:
            weight_sum = self.PANE_LEFT_WEIGHT + self.PANE_CENTER_WEIGHT + self.PANE_RIGHT_WEIGHT
            extra = max(0, total_width - (left_min + center_min + right_min))
            left_width = left_min + round(extra * self.PANE_LEFT_WEIGHT / max(1, weight_sum))
            center_width = center_min + round(extra * self.PANE_CENTER_WEIGHT / max(1, weight_sum))
            right_width = total_width - left_width - center_width

            if right_width < right_min:
                shortage = right_min - right_width
                take = min(shortage, left_width - left_min)
                left_width -= take
                shortage -= take
                if shortage > 0:
                    center_width -= min(shortage, center_width - center_min)
                right_width = total_width - left_width - center_width

            if left_width < left_min:
                shortage = left_min - left_width
                take = min(shortage, right_width - right_min)
                right_width -= take
                shortage -= take
                if shortage > 0:
                    center_width -= min(shortage, center_width - center_min)
                left_width = total_width - center_width - right_width

            return max(0, int(left_width)), max(0, int(center_width)), max(0, int(right_width))

        if has_left and not has_right:
            return _allocate_pair(
                left_min,
                center_min,
                self.PANE_LEFT_WEIGHT,
                self.PANE_CENTER_WEIGHT,
            )

        if has_right and not has_left:
            return _allocate_pair(
                center_min,
                right_min,
                self.PANE_CENTER_WEIGHT,
                self.PANE_RIGHT_WEIGHT,
            )

        return (max(0, total_width),)

    def _apply_visible_pane_widths(self, widths: tuple[int, ...]) -> None:
        """将计算出的宽度写回当前可见分栏。"""
        if not hasattr(self, "main_pane"):
            return

        key = self._pane_visibility_key()
        try:
            if key == (True, True) and len(widths) >= 3:
                self.main_pane.sashpos(0, max(0, int(widths[0])))
                self.main_pane.sashpos(1, max(int(widths[0]), int(widths[0] + widths[1])))
            elif key in {(True, False), (False, True)} and len(widths) >= 2:
                self.main_pane.sashpos(0, max(0, int(widths[0])))
        except tk.TclError:
            return

    def _rebalance_main_pane_layout(self) -> None:
        """根据当前可见组合恢复默认布局，避免显隐后宽度漂移。"""
        total_width = self._main_pane_total_width()
        panes = list(self.main_pane.panes()) if hasattr(self, "main_pane") else []
        if total_width <= 1 or len(panes) < 2:
            return
        self._apply_visible_pane_widths(
            self._default_visible_pane_widths(total_width, self._left_visible, self._right_visible)
        )

    def _refresh_main_pane_after_toggle(self) -> None:
        """在 pane 可见性变更完成后统一重排并立即收敛边界。"""
        if not hasattr(self, "main_pane"):
            return

        expected_panes = 1 + int(self._left_visible) + int(self._right_visible)
        if self._main_pane_total_width() <= 1 or len(self.main_pane.panes()) < expected_panes:
            self.after_idle(self._refresh_main_pane_after_toggle)
            return

        if not self._apply_visible_pane_layout_snapshot():
            self._rebalance_main_pane_layout()
        self._enforce_main_pane_constraints()

    def _on_right_content_configure(self, _event=None) -> None:
        if self._pane_dragging:
            return
        self._schedule_right_scrollregion_update()

    def _schedule_right_scrollregion_update(self) -> None:
        if self._right_scrollregion_update_pending:
            return
        self._right_scrollregion_update_pending = True
        self.after_idle(self._run_right_scrollregion_update)

    def _run_right_scrollregion_update(self) -> None:
        self._right_scrollregion_update_pending = False
        if self._pane_dragging:
            return
        self._refresh_right_scrollregion()

    def _effective_pane_min_widths(self, total_width: int, has_left: bool, has_right: bool) -> tuple[int, int, int]:
        left_min = self.PANE_LEFT_MIN_WIDTH if has_left else 0
        center_min = self.PANE_CENTER_MIN_WIDTH
        right_min = self.PANE_RIGHT_MIN_WIDTH if has_right else 0
        required = left_min + center_min + right_min
        if required <= total_width:
            return left_min, center_min, right_min

        # 当窗口过窄时，优先压缩左右栏，再压缩中栏，避免约束互相打架。
        overflow = required - total_width
        if has_left:
            reducible_left = max(0, left_min - 120)
            cut = min(reducible_left, overflow)
            left_min -= cut
            overflow -= cut
        if has_right and overflow > 0:
            reducible_right = max(0, right_min - 120)
            cut = min(reducible_right, overflow)
            right_min -= cut
            overflow -= cut
        if overflow > 0:
            reducible_center = max(0, center_min - 260)
            cut = min(reducible_center, overflow)
            center_min -= cut
            overflow -= cut
        if overflow > 0:
            # 最后兜底：保证至少还能形成有效的 sash 范围。
            center_min = max(1, total_width - left_min - right_min)
        return left_min, center_min, right_min

    def _main_pane_sash_bounds(self, sash_index: int) -> tuple[int, int] | None:
        if not hasattr(self, "main_pane"):
            return None
        panes = list(self.main_pane.panes())
        if len(panes) < 2:
            return None
        total_width = int(self.main_pane.winfo_width())
        if total_width <= 1:
            return None
        pane_max = max(1, total_width - 1)

        left_name = str(self.left_panel) if hasattr(self, "left_panel") else ""
        center_name = str(self.center_panel) if hasattr(self, "center_panel") else ""
        right_name = str(self.right_panel) if hasattr(self, "right_panel") else ""
        if center_name not in panes:
            return None
        has_left = left_name in panes
        has_right = right_name in panes
        left_min, center_min, right_min = self._effective_pane_min_widths(total_width, has_left, has_right)

        if has_left and has_right and len(panes) >= 3:
            if sash_index == 0:
                right_pos = int(self.main_pane.sashpos(1))
                low = left_min
                high = right_pos - center_min
            elif sash_index == 1:
                left_pos = int(self.main_pane.sashpos(0))
                low = left_pos + center_min
                high = total_width - right_min
            else:
                return None
        elif has_left and not has_right and len(panes) >= 2:
            if sash_index != 0:
                return None
            low = left_min
            high = total_width - center_min
        elif has_right and not has_left and len(panes) >= 2:
            if sash_index != 0:
                return None
            low = center_min
            high = total_width - right_min
        else:
            return None

        low = max(0, min(int(low), pane_max))
        high = max(0, min(int(high), pane_max))
        if high < low:
            high = low
        return low, high

    def _pick_main_pane_sash(self, x: int) -> int | None:
        if not hasattr(self, "main_pane"):
            return None
        sash_count = max(0, len(self.main_pane.panes()) - 1)
        if sash_count <= 0:
            return None
        nearest: tuple[int, int] | None = None
        for idx in range(sash_count):
            pos = int(self.main_pane.sashpos(idx))
            dist = abs(int(x) - pos)
            if nearest is None or dist < nearest[1]:
                nearest = (idx, dist)
        if nearest is None or nearest[1] > self.PANE_SASH_HIT_TOLERANCE:
            return None
        return nearest[0]

    def _on_main_pane_press(self, event) -> None:
        sash_index = self._pick_main_pane_sash(event.x)
        if sash_index is None:
            return
        self._pane_dragging = True
        self._pane_drag_sash_index = sash_index
        self._pane_drag_bounds = None
        self._pane_drag_pending_pos = None
        self._pane_drag_update_pending = False

    def _on_main_pane_drag_motion(self, event) -> None:
        if not self._pane_dragging or self._pane_drag_sash_index is None:
            return
        self._pane_drag_pending_pos = int(event.x)
        if self._pane_drag_update_pending:
            return
        self._pane_drag_update_pending = True
        self.after_idle(self._apply_main_pane_drag_motion)

    def _apply_main_pane_drag_motion(self) -> None:
        self._pane_drag_update_pending = False
        if not self._pane_dragging or self._pane_drag_sash_index is None:
            return
        bounds = self._main_pane_sash_bounds(self._pane_drag_sash_index)
        if bounds is None:
            return
        self._pane_drag_bounds = bounds
        target = self._pane_drag_pending_pos
        if target is None:
            return
        low, high = bounds
        new_pos = min(max(int(target), low), high)
        cur_pos = int(self.main_pane.sashpos(self._pane_drag_sash_index))
        if new_pos != cur_pos:
            self.main_pane.sashpos(self._pane_drag_sash_index, new_pos)

    def _on_main_pane_release(self, event) -> None:
        had_drag = self._pane_drag_sash_index is not None
        self._pane_dragging = False
        self._pane_drag_sash_index = None
        self._pane_drag_bounds = None
        self._pane_drag_pending_pos = None
        self._pane_drag_update_pending = False
        self._schedule_main_pane_constraint_update()
        if had_drag:
            self.after_idle(self._capture_visible_pane_layout_snapshot)
        self._schedule_right_scrollregion_update()

    def _enforce_main_pane_constraints(self) -> None:
        """在非拖拽阶段统一收拢分栏位置。"""
        if self._pane_constraint_enforcing or not hasattr(self, "main_pane"):
            return
        self._pane_constraint_enforcing = True
        try:
            sash_count = max(0, len(self.main_pane.panes()) - 1)
            for sash_index in range(sash_count):
                bounds = self._main_pane_sash_bounds(sash_index)
                if bounds is None:
                    continue
                low, high = bounds
                cur = int(self.main_pane.sashpos(sash_index))
                new_pos = min(max(cur, low), high)
                if new_pos != cur:
                    self.main_pane.sashpos(sash_index, new_pos)
        finally:
            self._pane_constraint_enforcing = False

    def _sync_right_panel_width(self, event) -> None:
        self.right_canvas.itemconfigure(self._right_canvas_window, width=event.width)
        if not self._pane_dragging:
            self._schedule_right_scrollregion_update()

    def _bind_right_panel_mousewheel(self) -> None:
        self._bind_mousewheel_recursive(self.right_canvas)
        self._bind_mousewheel_recursive(self.right_content)

    def _bind_mousewheel_recursive(self, widget) -> None:
        if widget.winfo_class() == "Listbox":
            return
        widget.bind("<MouseWheel>", self._on_right_mousewheel, add="+")
        widget.bind("<Button-4>", self._on_right_mousewheel_up, add="+")
        widget.bind("<Button-5>", self._on_right_mousewheel_down, add="+")
        for child in widget.winfo_children():
            self._bind_mousewheel_recursive(child)

    def _bind_history_listbox_mousewheel(self, widget: tk.Listbox) -> None:
        widget.bind("<MouseWheel>", self._on_history_listbox_mousewheel, add="+")
        widget.bind("<Shift-MouseWheel>", self._on_history_listbox_shift_mousewheel, add="+")
        widget.bind("<Button-4>", self._on_history_listbox_mousewheel_up, add="+")
        widget.bind("<Button-5>", self._on_history_listbox_mousewheel_down, add="+")
        widget.bind("<Shift-Button-4>", self._on_history_listbox_shift_left, add="+")
        widget.bind("<Shift-Button-5>", self._on_history_listbox_shift_right, add="+")

    def _on_history_listbox_mousewheel(self, event):
        widget = event.widget
        if not isinstance(widget, tk.Listbox):
            return None
        delta = int(event.delta / 120) if event.delta else 0
        if delta == 0:
            return None
        widget.yview_scroll(-delta, "units")
        return "break"

    def _on_history_listbox_shift_mousewheel(self, event):
        widget = event.widget
        if not isinstance(widget, tk.Listbox):
            return None
        delta = int(event.delta / 120) if event.delta else 0
        if delta == 0:
            return None
        widget.xview_scroll(-delta, "units")
        return "break"

    def _on_history_listbox_mousewheel_up(self, event):
        widget = event.widget
        if not isinstance(widget, tk.Listbox):
            return None
        widget.yview_scroll(-1, "units")
        return "break"

    def _on_history_listbox_mousewheel_down(self, event):
        widget = event.widget
        if not isinstance(widget, tk.Listbox):
            return None
        widget.yview_scroll(1, "units")
        return "break"

    def _on_history_listbox_shift_left(self, event):
        widget = event.widget
        if not isinstance(widget, tk.Listbox):
            return None
        widget.xview_scroll(-1, "units")
        return "break"

    def _on_history_listbox_shift_right(self, event):
        widget = event.widget
        if not isinstance(widget, tk.Listbox):
            return None
        widget.xview_scroll(1, "units")
        return "break"

    def _on_right_mousewheel(self, event):
        if not self._can_scroll_right_panel():
            return "break"
        delta = int(event.delta / 120) if event.delta else 0
        if delta == 0:
            return None
        self.right_canvas.yview_scroll(-delta, "units")
        return "break"

    def _on_right_mousewheel_up(self, _event):
        if not self._can_scroll_right_panel():
            return "break"
        self.right_canvas.yview_scroll(-1, "units")
        return "break"

    def _on_right_mousewheel_down(self, _event):
        if not self._can_scroll_right_panel():
            return "break"
        self.right_canvas.yview_scroll(1, "units")
        return "break"

    def _can_scroll_right_panel(self) -> bool:
        if not hasattr(self, "right_canvas"):
            return False
        bbox = self.right_canvas.bbox("all")
        if not bbox:
            return False
        content_height = max(0, bbox[3] - bbox[1])
        viewport_height = max(1, int(self.right_canvas.winfo_height()))
        return content_height > viewport_height + 1

    def _refresh_right_scrollregion(self) -> None:
        if not hasattr(self, "right_canvas"):
            return
        bbox = self.right_canvas.bbox("all")
        if not bbox:
            self.right_canvas.configure(scrollregion=(0, 0, 0, 0))
            self.right_canvas.yview_moveto(0.0)
            return

        self.right_canvas.configure(scrollregion=bbox)
        if not self._can_scroll_right_panel():
            self.right_canvas.yview_moveto(0.0)

    # ══ Panel Switching ═════════════════════════════════════════════════

    def _toggle_left_panel(self) -> None:
        self._capture_visible_pane_layout_snapshot()
        self._left_visible = not self._left_visible
        self._rebuild_main_pane_children()
        self.update_idletasks()
        self.btn_toggle_left.configure(text=self._panel_toggle_text("left", self._left_visible))
        self._refresh_main_pane_after_toggle()
        self.after_idle(self._refresh_main_pane_after_toggle)
        self._schedule_main_pane_constraint_update()

    def _toggle_right_panel(self) -> None:
        self._capture_visible_pane_layout_snapshot()
        self._right_visible = not self._right_visible
        self._rebuild_main_pane_children()
        self.update_idletasks()
        if self._right_visible:
            self._schedule_right_scrollregion_update()
        self.btn_toggle_right.configure(text=self._panel_toggle_text("right", self._right_visible))
        self._refresh_main_pane_after_toggle()
        self.after_idle(self._refresh_main_pane_after_toggle)
        self._schedule_main_pane_constraint_update()

    # ══ Dynamic Input State ═════════════════════════════════════════════

    def _update_dynamic_inputs(self) -> None:
        mode = self._parse_option_value("output_mode", self.output_mode_var.get()) or "source_dir"
        if mode == "root_dir":
            self.entry_output_root.configure(state=tk.NORMAL)
        else:
            self.entry_output_root.configure(state=tk.DISABLED)

        if self.state_enabled_var.get():
            self.entry_state_db.configure(state=tk.NORMAL)
        else:
            self.entry_state_db.configure(state=tk.DISABLED)

        action = self._resolve_action(self.action_var.get())
        self._active_action = action
        if action == "generate":
            self.resume_var.set(bool(self.resume_var.get()))
            self.path_label.configure(text=f"({self._t('path_hint_video')})")
        elif action == "extract":
            self.path_label.configure(text=f"({self._t('path_hint_extract')})")
        else:
            self.path_label.configure(text=f"({self._t('path_hint_subtitle')})")

        if action == "convert":
            selected_format = self._parse_option_value("convert_target", self.convert_target_var.get()) or "srt"
            if selected_format not in CONVERT_TARGET_OPTIONS:
                selected_format = "srt"
            self.lbl_action_aux.configure(text=self._t("target_format"))
            self.action_aux_box.configure(
                textvariable=self.convert_target_var,
                values=self._build_option_values("convert_target", CONVERT_TARGET_OPTIONS),
                state="readonly",
            )
            self._set_option_var(self.convert_target_var, "convert_target", selected_format)
        else:
            allowed_chain_modes = CHAIN_MODE_OPTIONS_BY_ACTION.get(action, ("none",))
            selected_chain_mode = self._parse_option_value("chain_mode", self.chain_mode_var.get()) or "none"
            if selected_chain_mode not in allowed_chain_modes:
                selected_chain_mode = "none"
            self.lbl_action_aux.configure(text=self._t("chain_mode"))
            self.action_aux_box.configure(
                textvariable=self.chain_mode_var,
                values=self._build_option_values("chain_mode", allowed_chain_modes),
                state="readonly" if action in {"generate", "optimize"} else tk.DISABLED,
            )
            self._set_option_var(self.chain_mode_var, "chain_mode", selected_chain_mode)

        if hasattr(self, "history_status_var"):
            self._refresh_history_records()

    # 界面语言切换

    def _on_ui_language_changed(self, _event=None) -> None:
        selected_display = (self.ui_lang_display_var.get() or "").strip()
        selected_code = UI_LANG_DISPLAY_REVERSE.get(selected_display, "zh")
        if selected_code == self._lang():
            return

        if self._worker_thread is not None and self._worker_thread.is_alive():
            self.ui_lang_display_var.set(UI_LANG_DISPLAY[self._lang()])
            messagebox.showwarning('提示', "任务运行中暂不支持切换界面语言")
            return

        file_items = list(self.file_listbox.get(0, tk.END)) if hasattr(self, "file_listbox") else []
        self.ui_lang_code_var.set(selected_code)
        self._refresh_option_vars_for_language()

        if hasattr(self, "top_bar"):
            self.top_bar.destroy()
        if hasattr(self, "body"):
            self.body.destroy()

        self._build_ui()
        for item in file_items:
            self.file_listbox.insert(tk.END, item)

    # 拖拽支持

    def _resolve_gui_session_state_path(self) -> Path | None:
        if self._config is None:
            return None

        if self._config.config_file_path:
            base = Path(self._config.config_file_path).expanduser().resolve().parent
            return base / self.GUI_SESSION_STATE_FILE

        input_root = (self._config.input.root or "").strip()
        if not input_root:
            return None

        try:
            root_path = Path(input_root).expanduser().resolve()
        except OSError:
            return None

        base = root_path if root_path.is_dir() else root_path.parent
        return base / self.GUI_SESSION_STATE_FILE

    def _normalize_last_run_summary(self, raw_summary: object) -> dict[str, object] | None:
        if not isinstance(raw_summary, dict):
            return None

        action = str(raw_summary.get("action") or "generate").strip().lower()
        if action not in ACTION_OPTIONS:
            action = "generate"

        def _safe_int(value: object) -> int:
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                return 0

        finished_at = str(raw_summary.get("finished_at") or "").strip() or "-"
        return {
            "action": action,
            "total": _safe_int(raw_summary.get("total")),
            "done": _safe_int(raw_summary.get("done")),
            "failed": _safe_int(raw_summary.get("failed")),
            "skipped": _safe_int(raw_summary.get("skipped")),
            "finished_at": finished_at,
        }

    def _build_last_run_summary(self, action: str) -> dict[str, object]:
        normalized_action = self._resolve_action(action)
        return {
            "action": normalized_action,
            "total": int(self._run_total),
            "done": int(self._run_done),
            "failed": int(self._run_failed),
            "skipped": int(self._run_skipped),
            "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _format_last_run_summary(self, summary: dict[str, object]) -> str:
        action_label = self._option_plain_label("action", str(summary.get("action", "generate")))
        return self._t("session_last_summary").format(
            finished_at=summary.get("finished_at", "-"),
            action=action_label,
            total=summary.get("total", 0),
            done=summary.get("done", 0),
            failed=summary.get("failed", 0),
            skipped=summary.get("skipped", 0),
        )

    def _restore_gui_session_state(self) -> None:
        session_path = self._resolve_gui_session_state_path()
        if session_path is None or not session_path.exists():
            return

        try:
            payload = json.loads(session_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("璇诲彇 GUI 浼氳瘽鐘舵€佸け璐? %s", exc)
            return

        if not isinstance(payload, dict):
            return

        restored_count = 0
        missing_count = 0
        raw_files = payload.get("pending_files")
        if isinstance(raw_files, list):
            current_files = set(self.file_listbox.get(0, tk.END))
            for item in raw_files[: self.GUI_SESSION_MAX_FILES]:
                if not isinstance(item, str):
                    continue
                file_text = item.strip()
                if not file_text:
                    continue
                path = Path(file_text).expanduser()
                if not path.exists() or not path.is_file():
                    missing_count += 1
                    continue

                resolved = str(path.resolve())
                if resolved in current_files:
                    continue
                self.file_listbox.insert(tk.END, resolved)
                current_files.add(resolved)
                restored_count += 1

        if restored_count > 0:
            self._append_log(self._t("session_restore_files").format(count=restored_count), tag="info")
        if missing_count > 0:
            self._append_log(self._t("session_restore_missing").format(count=missing_count), tag="warning")

        summary = self._normalize_last_run_summary(payload.get("last_run_summary"))
        if summary is not None:
            self._last_run_summary = summary
            self._append_log(self._format_last_run_summary(summary), tag="info")

    def _persist_gui_session_state(self) -> None:
        session_path = self._resolve_gui_session_state_path()
        if session_path is None:
            return

        pending_files: list[str] = []
        if hasattr(self, "file_listbox"):
            pending_files = [str(item) for item in self.file_listbox.get(0, tk.END)]

        payload: dict[str, object] = {
            "version": 1,
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "pending_files": pending_files[: self.GUI_SESSION_MAX_FILES],
        }
        if self._last_run_summary is not None:
            payload["last_run_summary"] = self._last_run_summary

        try:
            session_path.parent.mkdir(parents=True, exist_ok=True)
            session_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("淇濆瓨 GUI 浼氳瘽鐘舵€佸け璐? %s", exc)

    def _bind_drag_drop(self) -> None:
        if HAS_WINDND:
            windnd.hook_dropfiles(self, func=self._on_drop)

    def _on_drop(self, raw_paths) -> None:
        """windnd 回调里不直接触碰 Tk 组件，避免线程不安全导致崩溃。"""

        try:
            decoded_paths: list[Path] = []
            for raw in raw_paths:
                path = self._decode_drop_path(raw)
                if path is None:
                    continue
                decoded_paths.append(path)

            if not decoded_paths:
                return

            self._drop_queue.put(decoded_paths)
            if self._test_mode:
                self._drain_drop_queue()
        except Exception:
            logger.exception('拖拽导入处理失败')
            self._event_queue.put(
                Event(
                    type="error",
                    payload={"message": '拖拽导入失败，请改用选择文件/文件夹按钮重试'},
                )
            )

    def _decode_drop_path(self, raw) -> Path | None:
        def _normalize(text: str) -> Path | None:
            cleaned = text.strip().strip("\x00").strip().strip('"')
            if cleaned.startswith("{") and cleaned.endswith("}"):
                cleaned = cleaned[1:-1].strip()
            if not cleaned:
                return None
            try:
                return Path(cleaned)
            except Exception:
                return None

        if isinstance(raw, bytes):
            for encoding in ("utf-8", "utf-16-le", "gbk", "mbcs"):
                try:
                    decoded = raw.decode(encoding)
                except Exception:
                    continue
                normalized = _normalize(decoded)
                if normalized is not None:
                    return normalized
            return None

        return _normalize(str(raw))

    # 文件选择与列表管理

    def _select_folder(self) -> None:
        action = self._resolve_action(self.action_var.get())
        if self._lang() == "en":
            title = "Select video directory" if action in ("generate", "extract") else "Select subtitle directory"
        else:
            title = '选择视频目录' if action in ("generate", "extract") else '选择字幕目录'
        folder = filedialog.askdirectory(title=title)
        if folder:
            self._add_path(Path(folder))

    def _select_files(self) -> None:
        action = self._resolve_action(self.action_var.get())
        if action in ("generate", "extract"):
            if self._lang() == "en":
                filetypes = [("Video files", "*.mp4 *.mkv *.mov *.avi *.flv *.webm"), ("All files", "*.*")]
                title = "Select video files"
            else:
                filetypes = [('视频文件', "*.mp4 *.mkv *.mov *.avi *.flv *.webm"), ("所有文件", "*.*")]
                title = '选择视频文件'
            files = filedialog.askopenfilenames(
                title=title,
                filetypes=filetypes,
            )
        else:
            if self._lang() == "en":
                filetypes = [
                    ("Subtitle files", "*.srt *.ass *.ssa *.vtt *.lrc *.json *.txt *.txt_ts"),
                    ("All files", "*.*"),
                ]
                title = "Select subtitle files"
            else:
                filetypes = [
                    ('字幕文件', "*.srt *.ass *.ssa *.vtt *.lrc *.json *.txt *.txt_ts"),
                    ("所有文件", "*.*"),
                ]
                title = '选择字幕文件'
            files = filedialog.askopenfilenames(
                title=title,
                filetypes=filetypes,
            )
        for item in files:
            self._add_path(Path(item))

    def _resolve_action(self, value: str | None) -> str:
        action = self._parse_option_value("action", value or "generate").strip().lower()
        if action not in ACTION_OPTIONS:
            return "generate"
        return action

    def _resolve_chain_mode(self, action: str) -> str:
        chain_mode = self._parse_option_value("chain_mode", self.chain_mode_var.get()) or "none"
        allowed_modes = CHAIN_MODE_OPTIONS_BY_ACTION.get(action, ("none",))
        if chain_mode not in allowed_modes:
            return "none"
        return chain_mode

    def _resolve_convert_target(self) -> str:
        target = self._parse_option_value("convert_target", self.convert_target_var.get()) or "srt"
        if target not in CONVERT_TARGET_OPTIONS:
            return "srt"
        return target

    def _allowed_suffixes(self, action: str) -> set[str]:
        if action in ("generate", "extract"):
            return VIDEO_EXTS
        return SUBTITLE_EXTS

    def _add_path(self, path: Path) -> None:
        try:
            path = path.expanduser()
            if not path.exists():
                return

            action = self._resolve_action(self.action_var.get())
            allowed_exts = self._allowed_suffixes(action)

            if path.is_dir():
                files = [p for p in sorted(path.rglob("*")) if p.is_file() and p.suffix.lower() in allowed_exts]
                for file_path in files:
                    self._append_file(file_path.resolve())
                return

            if path.suffix.lower() in allowed_exts:
                self._append_file(path.resolve())
        except Exception:
            logger.exception('添加路径失败: %s', path)

    def _append_file(self, file_path: Path) -> None:
        target = str(file_path)
        current = set(self.file_listbox.get(0, tk.END))
        if target not in current:
            self.file_listbox.insert(tk.END, target)
            self._persist_gui_session_state()

    def _remove_selected_files(self) -> None:
        selected = list(self.file_listbox.curselection())
        if not selected:
            return
        for idx in reversed(selected):
            self.file_listbox.delete(idx)
        self._persist_gui_session_state()

    def _clear_file_list(self) -> None:
        self.file_listbox.delete(0, tk.END)
        self._persist_gui_session_state()

    # ══ Configuration Apply and Save ════════════════════════════════════

    def _apply_gui_config(self) -> bool:
        if self._config is None:
            return False

        cfg = self._config

        def _require_positive_int(name: str, value: str, minimum: int = 1) -> int:
            text = (value or "").strip()
            try:
                parsed = int(text)
            except ValueError as exc:
                raise ValueError(f"{name} 必须是整数") from exc
            if parsed < minimum:
                raise ValueError(f"{name} 蹇呴』澶т簬绛変簬 {minimum}")
            return parsed

        def _normalize_worker(name: str, value: str) -> str:
            text = (value or "").strip().lower()
            if text == "auto":
                return "auto"
            parsed = _require_positive_int(name, text, minimum=1)
            return str(parsed)

        def _resolve_user_path(value: str) -> str:
            p = Path(value).expanduser()
            if p.is_absolute():
                return str(p.resolve())
            base = Path.cwd()
            if cfg.config_file_path:
                base = Path(cfg.config_file_path).expanduser().resolve().parent
            return str((base / p).resolve())

        try:
            mode = self._parse_option_value("output_mode", self.output_mode_var.get()) or "source_dir"
            if mode not in OUTPUT_MODE_OPTIONS:
                raise ValueError("输出模式仅支持 source_dir 或 root_dir")

            overwrite = self._parse_option_value("overwrite", self.overwrite_var.get()) or "skip"
            if overwrite not in OVERWRITE_OPTIONS:
                raise ValueError("覆盖策略仅支持 skip/force/backup")

            formats: list[str] = []
            for fmt, var in self.format_vars.items():
                if var.get():
                    formats.append(fmt)
            if not formats:
                raise ValueError("至少选择一种输出格式")

            device = self._parse_option_value("device", self.device_var.get()) or "auto"
            if device not in DEVICE_OPTIONS:
                raise ValueError("设备仅支持 auto/cuda/cpu")

            compute_type = self._parse_option_value("compute", self.compute_type_var.get()) or "auto"
            if compute_type not in COMPUTE_OPTIONS:
                raise ValueError("计算精度仅支持 auto/float16/int8")

            cfg.input.recursive = bool(self.recursive_var.get())
            cfg.output.overwrite = overwrite
            cfg.output.mode = mode
            cfg.output.formats = formats

            if mode == "root_dir":
                output_root = (self.output_root_var.get() or "").strip()
                if not output_root:
                    raise ValueError("root_dir 模式下输出根目录不能为空")
                cfg.output.root = _resolve_user_path(output_root)

            transcribe_lang = self._parse_option_value("transcribe_language", self.language_var.get()) or "auto"
            cfg.transcribe.language = transcribe_lang
            cfg.model.device = device
            cfg.model.compute_type = compute_type

            cfg.runtime.pipeline.extract_workers = _normalize_worker(
                "extract_workers", self.extract_workers_var.get()
            )
            cfg.runtime.pipeline.transcribe_workers = _normalize_worker(
                "transcribe_workers", self.transcribe_workers_var.get()
            )
            cfg.runtime.pipeline.write_workers = _normalize_worker(
                "write_workers", self.write_workers_var.get()
            )
            cfg.runtime.pipeline.queue_size = _require_positive_int(
                "queue_size", self.queue_size_var.get(), minimum=1
            )

            cfg.runtime.retry_on_failure = _require_positive_int(
                "retry_on_failure", self.retry_var.get(), minimum=1
            )
            cfg.runtime.timeout_per_file = _require_positive_int(
                "timeout_per_file", self.timeout_var.get(), minimum=1
            )
            cfg.runtime.continue_on_error = bool(self.continue_on_error_var.get())

            cfg.state.enabled = bool(self.state_enabled_var.get())
            db_raw = (self.state_db_var.get() or "auto").strip()
            if cfg.state.enabled and not db_raw:
                raise ValueError("启用状态库时 db_path 不能为空")
            if db_raw.lower() == "auto":
                cfg.state.db_path = "auto"
            else:
                cfg.state.db_path = _resolve_user_path(db_raw)

            cfg.subtitle_tools.timing.shift_ms = int(self.optimize_shift_ms_var.get().strip() or "0")
            cfg.subtitle_tools.timing.merge_threshold_ms = _require_positive_int(
                "merge_threshold_ms",
                self.optimize_merge_ms_var.get(),
                minimum=0,
            )
            cfg.subtitle_tools.timing.split_max_chars = _require_positive_int(
                "split_max_chars",
                self.optimize_split_chars_var.get(),
                minimum=1,
            )

            align_mode = self._parse_option_value("align_mode", self.optimize_align_mode_var.get()) or "hybrid"
            if align_mode not in ALIGN_MODE_OPTIONS:
                raise ValueError("align_mode 仅支持 rule/llm/hybrid")
            cfg.subtitle_tools.alignment.mode = align_mode

            target_lang = self._parse_target_lang_value(self.translate_target_lang_var.get())
            if not target_lang:
                raise ValueError("target_lang 不能为空")
            provider = self._parse_option_value("provider", self.translate_provider_var.get())
            base_url = (self.translate_base_url_var.get() or "").strip()
            model = (self.translate_model_var.get() or "").strip()
            api_key_env = (self.translate_api_key_env_var.get() or "").strip()

            if not provider:
                raise ValueError("provider 不能为空")
            if not base_url:
                raise ValueError("base_url 不能为空")
            if not model:
                raise ValueError("model 不能为空")
            if not api_key_env:
                raise ValueError("api_key_env 不能为空")

            cfg.subtitle_tools.translation.provider = provider
            cfg.subtitle_tools.translation.base_url = base_url
            cfg.subtitle_tools.translation.model = model
            cfg.subtitle_tools.translation.api_key = (self.translate_api_key_var.get() or "").strip()
            cfg.subtitle_tools.translation.api_key_env = api_key_env
            cfg.subtitle_tools.translation.target_lang = target_lang
            if target_lang in TRANSLATION_TARGET_LANG_OPTIONS:
                self._set_option_var(self.translate_target_lang_var, "target_language", target_lang)

            bilingual_mode = self._parse_option_value("bilingual_mode", self.translate_bilingual_mode_var.get()) or "inline"
            if bilingual_mode not in BILINGUAL_MODE_OPTIONS:
                raise ValueError("bilingual_mode 仅支持 inline/split/replace")

            return True
        except ValueError as exc:
            messagebox.showerror('参数错误', str(exc))
            return False

    def _on_save_config(self) -> None:
        if self._config is None:
            messagebox.showerror("错误", "未加载配置文件")
            return
        if not self._apply_gui_config():
            return

        try:
            target, backup = save_config_file(self._config, create_backup=True)
        except Exception as exc:
            messagebox.showerror('保存失败', f"淇濆瓨閰嶇疆澶辫触: {exc}")
            return

        if backup is not None:
            messagebox.showinfo('保存成功', f"配置已保存：{target}\n已备份：{backup}")
        else:
            messagebox.showinfo('保存成功', f"配置已保存：{target}")

    # ══ File Collection ═════════════════════════════════════════════════

    def _collect_videos(self) -> list[Path]:
        self._last_collect_reason = ""
        listed = [Path(item) for item in self.file_listbox.get(0, tk.END)]
        existing = [p for p in listed if p.exists() and p.is_file()]

        if existing:
            resume = bool(self.resume_var.get())
            store = self._build_state_store()
            try:
                videos = filter_videos(
                    self._config,
                    existing,
                    state_store=store,
                    resume=resume,
                )
                if videos:
                    return videos

                self._last_collect_reason = self._build_collect_reason(existing, store, resume)
                return []
            finally:
                if store is not None:
                    store.close()

        if listed:
            self._last_collect_reason = '未检测到可处理视频：列表中的路径不存在或不是文件'
            return []

        if self._config is None:
            return []

        store = self._build_state_store()
        try:
            videos = scan_videos(
                self._config,
                state_store=store,
                resume=bool(self.resume_var.get()),
            )
            if not videos:
                self._last_collect_reason = '未检测到可处理视频：目录中无匹配视频，或已被覆盖/续传策略过滤'
            return videos
        finally:
            if store is not None:
                store.close()

    def _collect_files_for_action(self, action: str) -> list[Path]:
        self._last_collect_reason = ""
        listed = [Path(item) for item in self.file_listbox.get(0, tk.END)]
        existing = [p.resolve() for p in listed if p.exists() and p.is_file()]

        suffixes = self._allowed_suffixes(action)
        matched = [p for p in existing if p.suffix.lower() in suffixes]
        if matched:
            return matched

        if listed:
            kind = '视频' if action in ("generate", "extract") else '字幕'
            self._last_collect_reason = f"未检测到可处理的{kind}文件，请检查文件后缀是否匹配当前模式"
            return []

        # 为避免误处理隐式目录数据，字幕相关动作要求显式导入文件。
        if action in {"optimize", "translate", "convert"}:
            self._last_collect_reason = "请先导入字幕文件后再执行该模式"
            return []

        if self._config is None:
            return []

        base = Path(self._config.input.root or "").expanduser()
        if not base.exists() or not base.is_dir():
            kind = '视频' if action in ("generate", "extract") else '字幕'
            self._last_collect_reason = f"未检测到可处理的{kind}文件，input.root 不存在或不是目录"
            return []

        candidates = base.rglob("*") if self._config.input.recursive else base.glob("*")
        collected = [p.resolve() for p in candidates if p.is_file() and p.suffix.lower() in suffixes]
        collected.sort(key=lambda p: (p.name.lower(), str(p).lower()))
        if not collected:
            kind = '视频' if action in ("generate", "extract") else '字幕'
            self._last_collect_reason = f"未检测到可处理的{kind}文件，目录中无匹配文件"
        return collected

    def _build_collect_reason(
        self,
        existing: list[Path],
        store: StateStore | None,
        resume: bool,
    ) -> str:
        if self._config is None:
            return "未检测到可处理的视频"

        candidates = [p.resolve() for p in existing if p.exists() and p.is_file()]
        if not candidates:
            return '未检测到可处理视频：文件不存在或不可访问'

        skipped_by_overwrite = 0
        after_overwrite: list[Path] = []
        if self._config.output.overwrite == "skip":
            for video in candidates:
                output_path = get_output_path(video, self._config, "srt")
                if output_path.exists():
                    skipped_by_overwrite += 1
                else:
                    after_overwrite.append(video)
        else:
            after_overwrite = candidates

        skipped_by_resume = 0
        if resume and store is not None:
            for video in after_overwrite:
                if self._can_resume_skip(video, store):
                    skipped_by_resume += 1

        parts: list[str] = []
        if skipped_by_overwrite:
            parts.append(f"{skipped_by_overwrite} 个文件已存在同名字幕")
        if skipped_by_resume:
            parts.append(f"{skipped_by_resume} 个文件已在续传状态中标记成功")

        if parts:
            return "未检测到可处理的视频：" + "；".join(parts)
        return "未检测到可处理视频：请检查文件格式、路径权限或覆盖策略"

    def _can_resume_skip(self, video: Path, store: StateStore) -> bool:
        try:
            stat = video.stat()
            fingerprint = build_fingerprint(video, stat.st_size, stat.st_mtime_ns)
        except OSError:
            return False

        row = store.get_latest_file(str(video.resolve()), fingerprint)
        if not row or row.get("status") != "succeeded":
            return False

        output_path = row.get("output_path")
        if not output_path:
            return False

        return Path(output_path).exists()

    def _build_state_store(self) -> StateStore | None:
        if self._config is None:
            return None

        state_enabled = bool(self._config.state.enabled)
        if hasattr(self, "state_enabled_var"):
            state_enabled = bool(self.state_enabled_var.get())
        if not state_enabled:
            return None

        db_path = self._config.state.db_path
        if hasattr(self, "state_db_var"):
            db_path = (self.state_db_var.get() or db_path).strip()
        db_path = (db_path or "").strip()
        if not db_path:
            return None
        if db_path.lower() == "auto":
            base = Path.cwd()
            if self._config.config_file_path:
                base = Path(self._config.config_file_path).expanduser().resolve().parent
            db_path = str((base / ".batchsub-state.db").resolve())

        return StateStore(Path(db_path))

    def _refresh_history_records(self) -> None:
        if not hasattr(self, "history_pending_listbox"):
            return

        self.history_pending_listbox.delete(0, tk.END)
        self.history_success_listbox.delete(0, tk.END)

        if not self.state_enabled_var.get():
            self.history_status_var.set(self._t("history_status_disabled"))
            self.btn_history_refresh.configure(state=tk.DISABLED)
            self.btn_history_clear.configure(state=tk.DISABLED)
            self.btn_history_clear_all.configure(state=tk.DISABLED)
            return

        self.btn_history_refresh.configure(state=tk.NORMAL)

        store = self._build_state_store()
        if store is None:
            self.history_status_var.set(self._t("history_status_disabled"))
            self.btn_history_clear.configure(state=tk.DISABLED)
            self.btn_history_clear_all.configure(state=tk.DISABLED)
            return

        try:
            latest_rows = store.get_latest_files()
        except Exception as exc:
            logger.exception('读取历史记录失败: %s', exc)
            self.history_status_var.set(self._t("history_status_error").format(error=str(exc)))
            self.btn_history_clear.configure(state=tk.DISABLED)
            self.btn_history_clear_all.configure(state=tk.DISABLED)
            return
        finally:
            store.close()

        pending_items: list[str] = []
        succeeded_items: list[str] = []
        for row in latest_rows[: self.HISTORY_LIST_MAX_ITEMS]:
            status = str(row.get("status") or "").strip().lower()
            video_path = str(row.get("video_path") or "").strip()
            if not video_path:
                continue

            if status == "succeeded":
                output_path = str(row.get("output_path") or "").strip()
                succeeded_items.append(output_path or video_path)
            else:
                pending_items.append(f"[{status or '-'}] {video_path}")

        for item in pending_items:
            self.history_pending_listbox.insert(tk.END, item)
        for item in succeeded_items:
            self.history_success_listbox.insert(tk.END, item)

        self._history_last_refreshed = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.history_status_var.set(
            self._t("history_status").format(
                pending=len(pending_items),
                succeeded=len(succeeded_items),
                refreshed_at=self._history_last_refreshed,
            )
        )
        self.btn_history_clear.configure(state=tk.NORMAL if succeeded_items else tk.DISABLED)
        has_any = bool(pending_items or succeeded_items)
        self.btn_history_clear_all.configure(state=tk.NORMAL if has_any else tk.DISABLED)

    def _clear_succeeded_history_records(self) -> None:
        if not self.state_enabled_var.get():
            self.history_status_var.set(self._t("history_status_disabled"))
            return

        if not messagebox.askyesno(
            self._t("history_clear_confirm_title"),
            self._t("history_clear_confirm"),
        ):
            return

        store = self._build_state_store()
        if store is None:
            self.history_status_var.set(self._t("history_status_disabled"))
            return

        try:
            deleted = int(store.clear_latest_succeeded())
        except Exception as exc:
            logger.exception("娓呯悊宸叉垚鍔熷巻鍙插け璐? %s", exc)
            messagebox.showerror('错误', self._t("history_status_error").format(error=str(exc)))
            return
        finally:
            store.close()

        if deleted <= 0:
            self._append_log(self._t("history_clear_none"), tag="info")
        else:
            self._append_log(self._t("history_clear_done").format(count=deleted), tag="warning")

        self._refresh_history_records()

    def _clear_all_history_records(self) -> None:
        if not self.state_enabled_var.get():
            self.history_status_var.set(self._t("history_status_disabled"))
            return

        if not messagebox.askyesno(
            self._t("history_clear_confirm_title"),
            self._t("history_clear_all_confirm"),
        ):
            return

        store = self._build_state_store()
        if store is None:
            self.history_status_var.set(self._t("history_status_disabled"))
            return

        try:
            deleted = int(store.clear_all_files())
        except Exception as exc:
            logger.exception('清理全部历史失败: %s', exc)
            messagebox.showerror('错误', self._t("history_status_error").format(error=str(exc)))
            return
        finally:
            store.close()

        if deleted <= 0:
            self._append_log(self._t("history_clear_all_none"), tag="info")
        else:
            self._append_log(self._t("history_clear_all_done").format(count=deleted), tag="warning")

        self._refresh_history_records()

    # 任务启动与控制

    def _sync_check_env_button_state(self) -> None:
        if not hasattr(self, "btn_check_env") or not self.winfo_exists():
            return
        worker_running = self._worker_thread is not None and self._worker_thread.is_alive()
        env_running = self._env_check_thread is not None and self._env_check_thread.is_alive()
        self.btn_check_env.configure(state=tk.DISABLED if (worker_running or env_running) else tk.NORMAL)

    def _on_check_environment(self) -> None:
        if self._env_check_thread is not None and self._env_check_thread.is_alive():
            self._append_log(self._t("check_env_busy"), tag="warning")
            return

        if self._config is None:
            self._config = self._effective_config()
        if not self._apply_gui_config():
            return

        config_snapshot = copy.deepcopy(self._config)
        self._append_log(self._t("check_env_start"), tag="info")
        self._env_check_thread = threading.Thread(
            target=self._run_check_environment_thread,
            args=(config_snapshot,),
            daemon=True,
        )
        self._env_check_thread.start()
        self._sync_check_env_button_state()

    def _run_check_environment_thread(self, config_snapshot: AppConfig) -> None:
        exit_code = 1
        try:
            from .doctor import run_doctor
            from .runtime_env import describe_cuda_runtime_source, prepare_cuda_runtime
            from .transcriber import get_cuda_device_count

            cuda_ready = prepare_cuda_runtime()
            self._append_log_async(f"CUDA 运行库来源： {describe_cuda_runtime_source()}", tag="info")
            self._append_log_async(
                self._t("cuda_prepare_ok") if cuda_ready else self._t("cuda_prepare_fail"),
                tag="info" if cuda_ready else "warning",
            )

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = run_doctor(config_snapshot)

            for raw_line in output.getvalue().splitlines():
                line = (raw_line or "").strip()
                if not line:
                    continue
                self._append_log_async(line, tag=self._doctor_line_tag(line))

            cuda_count = get_cuda_device_count()
            if cuda_count > 0:
                self._append_log_async(self._t("cuda_mode_ok").format(count=cuda_count), tag="success")
            else:
                self._append_log_async(self._t("cuda_mode_fail"), tag="warning")

            if exit_code == 0:
                self._append_log_async(self._t("check_env_done_ok"), tag="success")
            else:
                self._append_log_async(self._t("check_env_done_fail").format(code=exit_code), tag="warning")
        except Exception as exc:
            self._append_log_async(self._t("check_env_error").format(error=str(exc)), tag="error")
        finally:
            self._event_queue.put(Event(type="env_check_done", payload={}))

    @staticmethod
    def _doctor_line_tag(line: str) -> str:
        text = (line or "").strip()
        if text.startswith("[FAIL]") or "閫€鍑虹爜: 1" in text:
            return "error"
        if text.startswith("[WARN]"):
            return "warning"
        if text.startswith("[OK]") or "閫€鍑虹爜: 0" in text:
            return "success"
        return "info"

    def _append_log_async(self, text: str, tag: str | None = None) -> None:
        self._event_queue.put(
            Event(
                type="append_log",
                payload={
                    "text": text,
                    "tag": tag or "",
                },
            )
        )

    def _on_start(self, action: str | None = None) -> None:
        if self._config is None:
            messagebox.showerror("错误", "未加载配置文件")
            return
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        if not self._apply_gui_config():
            return

        selected_action = self._resolve_action(action or self.action_var.get())
        self._set_option_var(self.action_var, "action", selected_action)
        self._active_action = selected_action

        if selected_action == "generate":
            targets = self._collect_videos()
        else:
            targets = self._collect_files_for_action(selected_action)

        if not targets:
            kind = '视频' if selected_action in ("generate", "extract") else '字幕'
            reason = self._last_collect_reason or f"未检测到可处理的{kind}"
            messagebox.showwarning('提示', reason)
            self._append_log(reason, tag="warning")
            return

        self._run_total = len(targets)
        self._run_done = 0
        self._run_failed = 0
        self._run_skipped = 0
        self.progress_var.set(0.0)

        self._controller = BatchController()
        self._state_store = self._build_state_store() if selected_action == "generate" else None

        self._set_running_state(False)
        self.btn_pause.configure(state=tk.NORMAL, text=self._t("pause"))
        self.btn_stop.configure(state=tk.NORMAL)
        action_label = self._option_plain_label("action", selected_action)
        self._set_status(f"{action_label} 运行中（共 {len(targets)} 个）", "running")
        self._append_log(f"开始{action_label}，共 {len(targets)} 个文件", tag="info")

        publisher = QueueEventPublisher(self._event_queue)
        self._worker_thread = threading.Thread(
            target=self._run_action_thread,
            args=(selected_action, targets, publisher),
            daemon=True,
        )
        self._worker_thread.start()

    def _set_status(self, text: str, state: str = "ready") -> None:
        """设置运行状态徽标（运行日志标题右侧）的文本和颜色。"""
        self._status_text = text or ""
        self._status_state = state or "ready"
        colors = {
            "ready": self._theme.TEXT_MUTED,
            "running": self._theme.PRIMARY,
            "paused": self._theme.WARNING,
            "completed": self._theme.SUCCESS,
            "error": self._theme.DANGER,
            "stopping": self._theme.DANGER,
        }
        status_key_by_state = {
            "ready": "status_ready",
            "running": "status_running",
            "paused": "status_paused",
            "completed": "status_completed",
            "error": "status_error",
            "stopping": "status_stopping",
        }
        display_key = status_key_by_state.get(self._status_state, "status_ready")
        display_text = f"({self._t(display_key)})"
        if hasattr(self, "lbl_run_state"):
            self.lbl_run_state.configure(
                text=display_text,
                foreground=colors.get(self._status_state, self._theme.TEXT_MUTED),
            )

    def _run_action_thread(
        self,
        action: str,
        targets: list[Path],
        publisher: QueueEventPublisher,
    ) -> None:
        try:
            chain_mode = self._resolve_chain_mode(action)
            if action == "generate":
                generated_outputs = self._execute_generate(targets, publisher)
                if not self._controller.is_stopped():
                    subtitle_outputs = [path for path in generated_outputs if path.suffix.lower() in SUBTITLE_EXTS]
                    if chain_mode == "generate_optimize" and subtitle_outputs:
                        publisher.publish(Event(type="stage_done", payload={"stage": "chain", "video": "寮€濮?optimize"}))
                        self._execute_optimize(subtitle_outputs, publisher, phase_name='串联优化')
                    elif chain_mode == "generate_translate" and subtitle_outputs:
                        publisher.publish(Event(type="stage_done", payload={"stage": "chain", "video": "寮€濮?translate"}))
                        self._execute_translate(subtitle_outputs, publisher, phase_name='串联翻译')
                    elif chain_mode == "generate_optimize_translate" and subtitle_outputs:
                        publisher.publish(Event(type="stage_done", payload={"stage": "chain", "video": "寮€濮?optimize"}))
                        optimized_outputs = self._execute_optimize(subtitle_outputs, publisher, phase_name='串联优化')
                        if optimized_outputs and not self._controller.is_stopped():
                            publisher.publish(
                                Event(type="stage_done", payload={"stage": "chain", "video": "寮€濮?translate"})
                            )
                            self._execute_translate(optimized_outputs, publisher, phase_name='串联翻译')
            elif action == "optimize":
                optimized_outputs = self._execute_optimize(targets, publisher)
                if (
                    chain_mode == "optimize_translate"
                    and optimized_outputs
                    and not self._controller.is_stopped()
                ):
                    publisher.publish(Event(type="stage_done", payload={"stage": "chain", "video": "寮€濮?translate"}))
                    self._execute_translate(optimized_outputs, publisher, phase_name='串联翻译')
            elif action == "translate":
                self._execute_translate(targets, publisher)
            elif action == "extract":
                self._execute_extract(targets, publisher)
            elif action == "convert":
                self._execute_convert(targets, publisher)
            else:
                raise ValueError(f"不支持的动作: {action}")
        except Exception as exc:
            publisher.publish(Event(type="error", payload={"message": str(exc)}))
        finally:
            if self._state_store is not None:
                self._state_store.close()
                self._state_store = None
            publisher.publish(Event(type="batch_done", payload={"action": action}))

    def _execute_generate(self, videos: list[Path], publisher: QueueEventPublisher) -> list[Path]:
        event_proxy = _ProxyEventPublisher(publisher, suppressed_types={"batch_done"})
        results = run_batch(
            self._config,
            videos,
            controller=self._controller,
            state_store=self._state_store,
            event_publisher=event_proxy,
        )
        outputs: list[Path] = []
        for item in results:
            if item.success and item.output_path is not None:
                outputs.append(item.output_path.resolve())
        return outputs

    def _execute_optimize(
        self,
        subtitle_files: list[Path],
        publisher: QueueEventPublisher,
        *,
        phase_name: str = '优化字幕',
    ) -> list[Path]:
        self._publish_phase_started(publisher, phase_name, len(subtitle_files))
        align_mode = self._parse_option_value(
            "align_mode",
            self.optimize_align_mode_var.get() or self._config.subtitle_tools.alignment.mode or "rule",
        )
        align_client = None
        if align_mode in {"llm", "hybrid"}:
            try:
                align_client = self._build_translation_client()
            except Exception as exc:
                if align_mode == "llm":
                    raise RuntimeError(f"优化客户端初始化失败（align_mode=llm）： {exc}") from exc
                self._append_log(f"[警告] align_mode=hybrid 的 LLM 不可用，自动降级规则优化: {exc}", tag="warning")

        outputs: list[Path] = []
        for index, src in enumerate(subtitle_files, start=1):
            if self._controller.is_stopped():
                publisher.publish(
                    Event(
                        type="task_skipped",
                        payload={"video": src.name, "reason": "stopped", "index": index, "total": len(subtitle_files)},
                    )
                )
                break
            self._controller.wait_if_paused(timeout=0.2)

            try:
                entries = load_subtitle_entries(src)
                optimized = optimize_entries(
                    entries,
                    shift_ms=int(self.optimize_shift_ms_var.get().strip() or "0"),
                    merge_threshold_ms=int(self.optimize_merge_ms_var.get().strip() or "300"),
                    split_max_chars=int(self.optimize_split_chars_var.get().strip() or "42"),
                    align_mode=align_mode,
                    align_client=align_client,
                    stop_requested=self._controller.is_stopped,
                )
                output_path = self._build_optimize_output_path(src)
                writable, reason = self._prepare_tool_output_path(output_path)
                if not writable:
                    publisher.publish(
                        Event(
                            type="task_skipped",
                            payload={"video": src.name, "reason": reason, "index": index, "total": len(subtitle_files)},
                        )
                    )
                    continue

                save_subtitle_entries(optimized, output_path)
                outputs.append(output_path.resolve())
                publisher.publish(
                    Event(
                        type="task_done",
                        payload={"video": src.name, "output": str(output_path), "index": index, "total": len(subtitle_files)},
                    )
                )
            except Exception as exc:
                publisher.publish(
                    Event(
                        type="task_failed",
                        payload={"video": src.name, "error": str(exc), "index": index, "total": len(subtitle_files)},
                    )
                )
        return outputs

    def _execute_translate(
        self,
        subtitle_files: list[Path],
        publisher: QueueEventPublisher,
        *,
        phase_name: str = '翻译字幕',
    ) -> list[Path]:
        self._publish_phase_started(publisher, phase_name, len(subtitle_files))
        translation_cfg = self._config.subtitle_tools.translation
        client = self._build_translation_client()

        outputs: list[Path] = []
        target_lang = self._parse_target_lang_value(self.translate_target_lang_var.get()) or translation_cfg.target_lang
        bilingual_mode = self._parse_option_value("bilingual_mode", self.translate_bilingual_mode_var.get() or "inline")
        for index, src in enumerate(subtitle_files, start=1):
            if self._controller.is_stopped():
                publisher.publish(
                    Event(
                        type="task_skipped",
                        payload={"video": src.name, "reason": "stopped", "index": index, "total": len(subtitle_files)},
                    )
                )
                break
            self._controller.wait_if_paused(timeout=0.2)

            try:
                entries = load_subtitle_entries(src)
                result = translate_entries(
                    entries,
                    target_lang=target_lang,
                    bilingual_mode=bilingual_mode,
                    batch_token_limit=int(translation_cfg.batch_token_limit),
                    client=client,
                    stop_requested=self._controller.is_stopped,
                )
                output_path = self._build_translate_output_path(src, target_lang, bilingual_mode)
                write_targets: list[tuple[list[SubtitleEntry], Path, str]] = []
                if bilingual_mode == "split":
                    source_output_path = self._build_translate_source_output_path(src)
                    if source_output_path.resolve() == output_path.resolve():
                        source_output_path = source_output_path.with_name(
                            f"{source_output_path.stem}.{TRANSLATE_SOURCE_SUFFIX}{source_output_path.suffix}"
                        )
                    write_targets.append((entries, source_output_path, '原文'))
                    write_targets.append((result.entries, output_path, '译文'))
                else:
                    write_targets.append((result.entries, output_path, '输出'))

                denied_reasons: list[str] = []
                for _, path, label in write_targets:
                    writable, reason = self._prepare_tool_output_path(path)
                    if not writable:
                        denied_reasons.append(f"{label}: {reason}")
                if denied_reasons:
                    publisher.publish(
                        Event(
                            type="task_skipped",
                            payload={
                                "video": src.name,
                                "reason": "；".join(denied_reasons),
                                "index": index,
                                "total": len(subtitle_files),
                            },
                        )
                    )
                    continue

                for payload_entries, path, _ in write_targets:
                    save_subtitle_entries(payload_entries, path)
                    outputs.append(path.resolve())
                message = ""
                if result.failed_batches > 0:
                    reason = result.failed_errors[0] if result.failed_errors else '未知错误'
                    message = (
                        f"失败批次 {result.failed_batches}/{result.total_batches}"
                        f"（已保留原文；首个失败原因：{reason}）"
                    )
                output_label = str(output_path)
                if bilingual_mode == "split":
                    output_label = f"鍘熸枃:{write_targets[0][1]} | 璇戞枃:{write_targets[1][1]}"
                publisher.publish(
                    Event(
                        type="task_done",
                        payload={
                            "video": src.name,
                            "output": output_label,
                            "index": index,
                            "total": len(subtitle_files),
                            "detail": message,
                        },
                    )
                )
            except Exception as exc:
                publisher.publish(
                    Event(
                        type="task_failed",
                        payload={"video": src.name, "error": str(exc), "index": index, "total": len(subtitle_files)},
                    )
                )
        return outputs

    def _execute_convert(
        self,
        subtitle_files: list[Path],
        publisher: QueueEventPublisher,
        *,
        phase_name: str = '格式转换',
    ) -> list[Path]:
        self._publish_phase_started(publisher, phase_name, len(subtitle_files))
        target_fmt = self._resolve_convert_target()
        ass_style_fallback = self._config.subtitle_tools.convert.ass_style_fallback
        outputs: list[Path] = []
        for index, src in enumerate(subtitle_files, start=1):
            if self._controller.is_stopped():
                publisher.publish(
                    Event(
                        type="task_skipped",
                        payload={"video": src.name, "reason": "stopped", "index": index, "total": len(subtitle_files)},
                    )
                )
                break
            self._controller.wait_if_paused(timeout=0.2)

            try:
                entries = load_subtitle_entries(src)
                output_path = self._build_convert_output_path(src, target_fmt)
                writable, reason = self._prepare_tool_output_path(output_path)
                if not writable:
                    publisher.publish(
                        Event(
                            type="task_skipped",
                            payload={"video": src.name, "reason": reason, "index": index, "total": len(subtitle_files)},
                        )
                    )
                    continue

                save_subtitle_entries(entries, output_path, fmt=target_fmt, ass_style_fallback=ass_style_fallback)
                outputs.append(output_path.resolve())
                publisher.publish(
                    Event(
                        type="task_done",
                        payload={
                            "video": src.name,
                            "output": str(output_path),
                            "index": index,
                            "total": len(subtitle_files),
                        },
                    )
                )
            except Exception as exc:
                publisher.publish(
                    Event(
                        type="task_failed",
                        payload={"video": src.name, "error": str(exc), "index": index, "total": len(subtitle_files)},
                    )
                )
        return outputs

    def _build_translation_client(self) -> OpenAICompatibleClient:
        translation_cfg = self._config.subtitle_tools.translation
        llm_config = LLMClientConfig(
            base_url=translation_cfg.base_url,
            model=translation_cfg.model,
            api_key=translation_cfg.api_key,
            api_key_env=translation_cfg.api_key_env,
            request_timeout_sec=int(translation_cfg.request_timeout_sec),
            max_retries=int(translation_cfg.max_retries),
            backoff_base_sec=float(translation_cfg.backoff_base_sec),
            backoff_max_sec=float(translation_cfg.backoff_max_sec),
        )
        return OpenAICompatibleClient(llm_config)

    def _execute_extract(self, video_files: list[Path], publisher: QueueEventPublisher) -> list[Path]:
        self._publish_phase_started(publisher, '提取字幕', len(video_files))
        outputs: list[Path] = []
        raw_lang = (self.extract_lang_var.get() or "").strip()
        preferred_langs = [raw_lang] if raw_lang else None
        output_dir = self._resolve_optional_output_dir(self.extract_output_dir_var.get())
        for index, src in enumerate(video_files, start=1):
            if self._controller.is_stopped():
                publisher.publish(
                    Event(
                        type="task_skipped",
                        payload={"video": src.name, "reason": "stopped", "index": index, "total": len(video_files)},
                    )
                )
                break
            self._controller.wait_if_paused(timeout=0.2)

            try:
                extracted = extract_subtitles(
                    src,
                    self._config,
                    output_dir=output_dir,
                    preferred_langs=preferred_langs,
                )
                if not extracted:
                    publisher.publish(
                        Event(
                            type="task_skipped",
                            payload={
                                "video": src.name,
                                "reason": "未找到可提取文本字幕流", "index": index,
                                "total": len(video_files),
                            },
                        )
                    )
                    continue

                outputs.extend(extracted)
                publisher.publish(
                    Event(
                        type="task_done",
                        payload={
                            "video": src.name,
                            "output": ",".join(str(item) for item in extracted),
                            "index": index,
                            "total": len(video_files),
                        },
                    )
                )
            except Exception as exc:
                publisher.publish(
                    Event(
                        type="task_failed",
                        payload={"video": src.name, "error": str(exc), "index": index, "total": len(video_files)},
                    )
                )
        return outputs

    def _publish_phase_started(
        self,
        publisher: QueueEventPublisher,
        phase_name: str,
        total: int,
    ) -> None:
        publisher.publish(Event(type="phase_started", payload={"phase": phase_name, "total": total}))

    def _build_optimize_output_path(self, src: Path) -> Path:
        out_dir = self._resolve_optional_output_dir(self.optimize_output_dir_var.get())
        filename = f"{src.stem}.optimized{src.suffix}"
        if out_dir is None:
            return src.with_name(filename)
        return out_dir / filename

    def _build_convert_output_path(self, src: Path, target_fmt: str) -> Path:
        normalized = (target_fmt or "srt").strip().lower()
        ext = ".txt_ts" if normalized == "txt_ts" else f".{normalized}"
        suffix = self._config.subtitle_tools.output_naming.converted_suffix
        filename = f"{src.stem}.{suffix}{ext}"
        return src.with_name(filename)

    @staticmethod
    def _append_suffix_once(stem: str, suffix: str) -> str:
        normalized_stem = (stem or "").strip()
        normalized_suffix = (suffix or "").strip()
        if not normalized_suffix:
            return normalized_stem
        if normalized_stem.lower().endswith(f".{normalized_suffix.lower()}"):
            return normalized_stem
        return f"{normalized_stem}.{normalized_suffix}"

    def _build_translate_output_path(self, src: Path, target_lang: str, bilingual_mode: str) -> Path:
        if bilingual_mode == "inline":
            suffix = self._config.subtitle_tools.output_naming.bilingual_suffix
        else:
            template = self._config.subtitle_tools.output_naming.translation_suffix_template
            suffix = template.format(lang=target_lang)

        filename = f"{self._append_suffix_once(src.stem, suffix)}{src.suffix}"
        out_dir = self._resolve_optional_output_dir(self.translate_output_dir_var.get())
        if out_dir is None:
            return src.with_name(filename)
        return out_dir / filename

    def _build_translate_source_output_path(self, src: Path) -> Path:
        filename = f"{self._append_suffix_once(src.stem, TRANSLATE_SOURCE_SUFFIX)}{src.suffix}"
        out_dir = self._resolve_optional_output_dir(self.translate_output_dir_var.get())
        if out_dir is None:
            return src.with_name(filename)
        return out_dir / filename

    def _resolve_optional_output_dir(self, value: str) -> Path | None:
        text = (value or "").strip()
        if not text:
            return None
        path = Path(text).expanduser()
        if path.is_absolute():
            return path.resolve()
        base = Path.cwd()
        if self._config is not None and self._config.config_file_path:
            base = Path(self._config.config_file_path).expanduser().resolve().parent
        return (base / path).resolve()

    def _prepare_tool_output_path(self, output_path: Path) -> tuple[bool, str]:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if not output_path.exists():
            return True, ""

        if self._config.subtitle_tools.output_naming.never_overwrite:
            return False, f"宸插瓨鍦ㄤ笖 never_overwrite=true: {output_path}"

        strategy = self._config.output.overwrite
        if strategy == "skip":
            return False, f"宸插瓨鍦ㄤ笖 overwrite=skip: {output_path}"
        if strategy == "backup":
            backup_path = output_path.with_suffix(output_path.suffix + ".bak")
            shutil.copy2(output_path, backup_path)
        return True, ""

    # 运行状态管理

    def _set_running_state(self, enabled: bool) -> None:
        state = tk.NORMAL if enabled else tk.DISABLED
        self.btn_start.configure(state=state)
        self.btn_save_config.configure(state=state)
        self.action_box.configure(state="readonly" if enabled else tk.DISABLED)
        if not enabled:
            self.action_aux_box.configure(state=tk.DISABLED)
        elif self._active_action == "convert":
            self.action_aux_box.configure(state="readonly")
        elif self._active_action in {"generate", "optimize"}:
            self.action_aux_box.configure(state="readonly")
        else:
            self.action_aux_box.configure(state=tk.DISABLED)
        self._sync_check_env_button_state()

    def _on_pause(self) -> None:
        if self._controller is None:
            return

        if self._controller.is_paused():
            self._controller.resume()
            self.btn_pause.configure(text=self._t("pause"))
            self._set_status("运行中", "running")
            self._append_log('继续执行', tag="info")
        else:
            self._controller.pause()
            self.btn_pause.configure(text=self._t("resume_run"))
            self._set_status("已暂停", "paused")
            self._append_log("已暂停", tag="warning")

    def _on_stop(self) -> None:
        if self._controller is None:
            return

        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._set_running_state(True)
            self.btn_pause.configure(state=tk.DISABLED)
            self.btn_stop.configure(state=tk.DISABLED)
            self._set_status("已结束", "ready")
            return

        self._controller.stop()
        self.btn_pause.configure(state=tk.DISABLED)
        self.btn_stop.configure(state=tk.DISABLED)
        self._set_status('正在停止...', "stopping")
        self._append_log('收到停止请求', tag="warning")

    def _on_close(self) -> None:
        if self._worker_thread is not None and self._worker_thread.is_alive():
            if not messagebox.askyesno('确认', "任务仍在运行，是否停止并退出？"):
                return
            self._on_stop()
            self._worker_thread.join(timeout=5.0)
            if self._worker_thread.is_alive():
                self._append_log("后台线程未在 5 秒内结束，窗口关闭后将随进程退出", tag="warning")
        self._persist_gui_session_state()
        self.quit()
        self.destroy()

    # 事件轮询与处理

    def _poll_events(self) -> None:
        self._drain_drop_queue()
        while True:
            try:
                event = self._event_queue.get_nowait()
            except queue.Empty:
                break
            self._handle_event(event)

        if not self._test_mode:
            self.after(self.POLL_INTERVAL_MS, self._poll_events)

    def _drain_drop_queue(self) -> None:
        while True:
            try:
                dropped = self._drop_queue.get_nowait()
            except queue.Empty:
                break

            for path in dropped:
                try:
                    self._add_path(path)
                except Exception:
                    logger.exception('拖拽路径加入列表失败: %s', path)

    def _handle_event(self, event: Event) -> None:
        payload = event.payload
        if event.type == "phase_started":
            self._run_total = int(payload.get("total", 0))
            self._run_done = 0
            self._run_failed = 0
            self._run_skipped = 0
            self.progress_var.set(0.0)
            phase = payload.get("phase", "")
            if phase:
                self._set_status(f"{phase} 运行中（共 {self._run_total} 个）", "running")
                self._append_log(f"{phase} 开始，共 {self._run_total} 个文件", tag="info")
        elif event.type == "task_done":
            self._run_done += 1
            detail = (payload.get("detail") or "").strip()
            output = (payload.get("output") or "").strip()
            message = f"✓ 完成: {payload.get('video', '')}"
            if detail:
                message += f" - {detail}"
            if output:
                message += f" -> {output}"
            self._append_log(message, tag="success")
            self._refresh_progress()
        elif event.type == "task_failed":
            self._run_failed += 1
            self._append_log(
                f"✗ 失败: {payload.get('video', '')} - {payload.get('error', '')}",
                tag="error",
            )
            self._refresh_progress()
        elif event.type == "task_skipped":
            self._run_skipped += 1
            self._append_log(
                f"- 跳过: {payload.get('video', '')} - {payload.get('reason', '')}",
                tag="skip",
            )
            self._refresh_progress()
        elif event.type == "batch_done":
            self._controller = None
            self._set_running_state(True)
            self._update_dynamic_inputs()
            self.btn_pause.configure(state=tk.DISABLED, text=self._t("pause"))
            self.btn_stop.configure(state=tk.DISABLED)
            if self._run_failed > 0:
                self._set_status(
                    f"完成：成功 {self._run_done}，失败 {self._run_failed}，跳过 {self._run_skipped}",
                    "error",
                )
            else:
                self._set_status(
                    f"完成：成功 {self._run_done}，跳过 {self._run_skipped}",
                    "completed",
                )
            self._append_log("批处理完成", tag="info")
            action = str(payload.get("action") or self._active_action or "generate")
            self._last_run_summary = self._build_last_run_summary(action)
            self._persist_gui_session_state()
        elif event.type == "error":
            self._set_running_state(True)
            self._update_dynamic_inputs()
            self.btn_pause.configure(state=tk.DISABLED, text=self._t("pause"))
            self.btn_stop.configure(state=tk.DISABLED)
            messagebox.showerror('运行错误', payload.get("message", '未知错误'))
            self._set_status('运行失败', "error")
        elif event.type == "batch_started":
            self._run_total = int(payload.get("total", 0))
            self._run_done = 0
            self._run_failed = 0
            self._run_skipped = 0
            self.progress_var.set(0.0)
        elif event.type == "stage_done":
            stage = payload.get("stage", "")
            video = payload.get("video", "")
            self._append_log(f"阶段完成: {stage} - {video}", tag="info")
        elif event.type == "append_log":
            text = str(payload.get("text", "")).strip()
            if text:
                raw_tag = str(payload.get("tag", "")).strip()
                self._append_log(text, tag=raw_tag or None)
        elif event.type == "env_check_done":
            self._env_check_thread = None
            self._sync_check_env_button_state()

    def _refresh_progress(self) -> None:
        if self._run_total <= 0:
            return

        finished = self._run_done + self._run_failed + self._run_skipped
        percent = min(100.0, (finished / self._run_total) * 100.0)
        self.progress_var.set(percent)
        self._set_status(
            f"运行中：成功 {self._run_done}，失败 {self._run_failed}，"
            f"跳过 {self._run_skipped} / 总计 {self._run_total}",
            "running",
        )

    def _append_log(self, text: str, tag: str | None = None) -> None:
        """追加日志文本，支持彩色标签。"""
        self.log_text.configure(state=tk.NORMAL)
        if tag:
            self.log_text.insert(tk.END, text + os.linesep, tag)
        else:
            self.log_text.insert(tk.END, text + os.linesep)
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)


def create_app(config: AppConfig | None = None, test_mode: bool = False) -> SubtitleBatcherApp:
    """创建 GUI 应用实例。"""

    return SubtitleBatcherApp(config=config, test_mode=test_mode)



