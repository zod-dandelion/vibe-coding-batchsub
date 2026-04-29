"""GUI 三栏布局回归测试。"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from batchsub.config import AppConfig
from batchsub.gui_app import create_app


def _create_test_app():
    """创建用于布局回归的测试应用。"""
    config = AppConfig()
    config.state.enabled = False
    config.state.db_path = ""
    try:
        app = create_app(config=config, test_mode=True)
    except tk.TclError as exc:
        pytest.skip(f"当前环境不可用 Tk：{exc}")
    _flush_ui(app)
    return app


def _flush_ui(app, cycles: int = 3) -> None:
    """刷新 Tk 事件循环，等待几何信息稳定。"""
    for _ in range(cycles):
        app.update_idletasks()
        app.update()


def _drag_sash(app, sash_index: int, target_x: int) -> None:
    """模拟用户拖拽指定分界线到目标位置。"""
    press_x = int(app.main_pane.sashpos(sash_index))
    app._on_main_pane_press(SimpleNamespace(x=press_x))
    app._on_main_pane_drag_motion(SimpleNamespace(x=target_x))
    _flush_ui(app)
    app._on_main_pane_release(SimpleNamespace(x=target_x))
    _flush_ui(app)


def _pane_positions(app) -> tuple[int, ...]:
    """读取当前所有 sash 位置。"""
    return tuple(int(app.main_pane.sashpos(idx)) for idx in range(len(app.main_pane.panes()) - 1))


def test_three_pane_layout_restores_after_toggle_cycle() -> None:
    """三栏模式下，手动拖拽后的布局在左右栏显隐后应恢复。"""
    app = _create_test_app()
    try:
        _drag_sash(app, 0, 320)
        _drag_sash(app, 1, 910)
        expected = _pane_positions(app)

        app._toggle_left_panel()
        _flush_ui(app)
        app._toggle_left_panel()
        _flush_ui(app)
        assert _pane_positions(app) == pytest.approx(expected, abs=2)

        app._toggle_right_panel()
        _flush_ui(app)
        app._toggle_right_panel()
        _flush_ui(app)
        assert _pane_positions(app) == pytest.approx(expected, abs=2)
    finally:
        app.destroy()


def test_pair_layout_memory_restores_after_repeated_hide_show() -> None:
    """双栏模式下的手动宽度也应被记住，而不是每次回到默认值。"""
    app = _create_test_app()
    try:
        app._toggle_left_panel()
        _flush_ui(app)

        _drag_sash(app, 0, 700)
        expected = _pane_positions(app)

        app._toggle_left_panel()
        _flush_ui(app)
        app._toggle_left_panel()
        _flush_ui(app)
        assert _pane_positions(app) == pytest.approx(expected, abs=2)
    finally:
        app.destroy()


def test_main_pane_order_stays_stable_after_visibility_switches() -> None:
    """无论显隐顺序如何变化，分栏顺序都应保持左/中/右。"""
    app = _create_test_app()
    try:
        app._toggle_left_panel()
        _flush_ui(app)
        app._toggle_right_panel()
        _flush_ui(app)
        app._toggle_left_panel()
        _flush_ui(app)
        app._toggle_right_panel()
        _flush_ui(app)

        assert tuple(app.main_pane.panes()) == (
            str(app.left_panel),
            str(app.center_panel),
            str(app.right_panel),
        )
    finally:
        app.destroy()
