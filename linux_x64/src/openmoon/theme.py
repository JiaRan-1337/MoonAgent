"""终端配色主题（语义色名）。

代码里不再写死 cyan/yellow/red，统一用语义名：
    accent     主色（原有 cyan 位置）
    highlight  强调/警告（原有 yellow 位置）
    ok         成功（原有 green 位置）
    err        出错（原有 red 位置）
    dim        次要信息（原有 grey50 位置）

选择由环境变量 OPENMOON_THEME 决定：
    不设 / default → 原来的配色
    moon           → 月白 + 月晕紫（OpenMoon自己的那套）
"""
from __future__ import annotations

import os

from rich.theme import Theme

DEFAULT = {
    "accent": "cyan",
    "highlight": "yellow",
    "ok": "green",
    "err": "red",
    "dim": "grey50",
}

#: OpenMoon自己的配色 —— 「月白 · 月晕 · 月苔」
#: 月光是冷的但不是冰蓝：从月白 (#dfe7ff) 落进深蓝，月晕是淡紫，
#: 状态色用月苔绿和月牙粉。月光是冷的，但不是冰蓝。
MOON = {
    "accent": "#9fb8ff",
    "highlight": "#c3a6ff",
    "ok": "#6ef0c8",
    "err": "#ff7a9e",
    "dim": "#5b6483",
    # 原有硬编码的 cyan/yellow/green/red 也一起接管，免得旧代码漏出来变脏
    "cyan": "#9fb8ff",
    "bright_cyan": "#dfe7ff",
    "yellow": "#c3a6ff",
    "green": "#6ef0c8",
    "red": "#ff7a9e",
    "white": "#eef2ff",
    "markdown.h1": "bold #dfe7ff",
    "markdown.h2": "bold #c3a6ff",
    "markdown.h3": "bold #9fb8ff",
    "markdown.code": "#dfe7ff on #171c2c",
    "markdown.code_block": "#cfd8f5 on #12151f",
    "markdown.item.bullet": "#9fb8ff",
    "markdown.item.number": "#9fb8ff",
    "markdown.link": "underline #9fb8ff",
    "markdown.link_url": "#5b6483",
    "markdown.block_quote": "#8a93b8",
    "markdown.hr": "#38405c",
    "markdown.table.header": "bold #c3a6ff",
    "markdown.table.border": "#38405c",
    "markdown.strong": "bold #eef2ff",
    "markdown.em": "italic #c2cbea",
}

THEMES = {"default": DEFAULT, "moon": MOON}


def current_theme_name() -> str:
    name = os.environ.get("OPENMOON_THEME", "default").strip().lower()
    return name if name in THEMES else "default"


def build_theme() -> Theme:
    return Theme(THEMES[current_theme_name()])


def ansi_prompt() -> str:
    """交互式输入提示的前景色（跟随当前主题，不让它永远是黄的）。"""
    name = current_theme_name()
    if name == "moon":
        table = THEMES[name]
        r, g, b = (int(table["accent"][i:i + 2], 16) for i in (1, 3, 5))
        return f"\x1b[38;2;{r};{g};{b}m"
    return "\x1b[36m"


def accent_ansi(bold: bool = False) -> str:
    """当前主题主色的 ANSI 前缀（给 prompt 符号这类地方用）。"""
    name = current_theme_name()
    table = THEMES[name]
    color = table["accent"]
    if color.startswith("#"):
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        base = f"\x1b[38;2;{r};{g};{b}m"
    else:
        base = "\x1b[36m"
    return ("\x1b[1m" + base) if bold else base


def accent_hex() -> str:
    """当前主题主色，rich 的 border_style 用。"""
    return THEMES[current_theme_name()]["accent"]
