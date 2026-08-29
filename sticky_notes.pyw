#!/usr/bin/env python3
"""Sticky notes for Windows with hidden chrome and no taskbar slot."""

from __future__ import annotations

import base64
import contextlib
import copy
import ctypes
import hashlib
import inspect
import io
import json
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import tkinter as tk
import unicodedata
import webbrowser
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from html import unescape as html_unescape
from html.parser import HTMLParser
from pathlib import Path
from tkinter import filedialog, messagebox
from tkinter import font as tkfont
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

try:
    import msvcrt
except Exception:
    msvcrt = None

try:
    import mistune
except Exception:
    mistune = None

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except Exception:
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageTk = None

try:
    from PIL import ImageGrab
except Exception:
    ImageGrab = None

try:
    import pystray
except Exception:
    pystray = None


_SAFE_TK_SWALLOWED_ERRORS: list[dict[str, object]] = []
_SAFE_TK_ALLOWED_DEPTH = 0


def reset_safe_tk_swallowed_errors() -> None:
    _SAFE_TK_SWALLOWED_ERRORS.clear()


def safe_tk_swallowed_errors(*, include_allowed: bool = False) -> list[dict[str, object]]:
    if include_allowed:
        return list(_SAFE_TK_SWALLOWED_ERRORS)
    return [entry for entry in _SAFE_TK_SWALLOWED_ERRORS if not entry.get("allowed")]


@contextlib.contextmanager
def allow_swallowed_tk():
    global _SAFE_TK_ALLOWED_DEPTH
    _SAFE_TK_ALLOWED_DEPTH += 1
    try:
        yield
    finally:
        _SAFE_TK_ALLOWED_DEPTH -= 1


def _safe_tk(callback, *args, default=None, **kwargs):
    try:
        return callback(*args, **kwargs)
    except tk.TclError as exc:
        _SAFE_TK_SWALLOWED_ERRORS.append(
            {
                "callback": getattr(callback, "__qualname__", repr(callback)),
                "error": repr(exc),
                "allowed": _SAFE_TK_ALLOWED_DEPTH > 0,
            }
        )
        return default


def resolve_app_dir() -> Path:
    """Return the directory that holds notes, backups, attachments and the log.

    The default is the directory of this file, which keeps a clone portable and
    self-contained. Set GHOSTSTICKY_HOME to move that state somewhere writable
    when the app itself lives on a read-only or shared path.
    """
    override = os.environ.get("GHOSTSTICKY_HOME", "").strip()
    if override:
        directory = Path(override).expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            return directory.resolve()
        except Exception:
            pass
    return Path(__file__).resolve().parent


APP_LOG_PATH = resolve_app_dir() / "ghoststicky.log"
MAX_LOG_BYTES = 256 * 1024
MAX_LOG_MESSAGE_CHARS = 400


def log_event(site: str, message: str) -> bool:
    """Append one diagnostic line the owner can read on their own schedule.

    This is the always-on half of error delivery. It never blocks, never raises
    and never opens a window, so it stays usable before the event loop starts and
    while the process is shutting down. Callers pass fixed strings or exception
    reprs only; note text must never reach this file.
    """
    try:
        text = " ".join(str(message).split())[:MAX_LOG_MESSAGE_CHARS]
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{site}\t{text}\n"
        if APP_LOG_PATH.exists() and APP_LOG_PATH.stat().st_size > MAX_LOG_BYTES:
            os.replace(APP_LOG_PATH, APP_LOG_PATH.with_name(f"{APP_LOG_PATH.name}.old"))
        with open(APP_LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(line)
        return True
    except Exception:
        return False


APP_NAME = "GhostSticky"
DEFAULT_WIDTH = 320
DEFAULT_BODY_HEIGHT = 250
BASE_MIN_WIDTH = 210
MIN_BODY_HEIGHT = 120
HEADER_EXPANDED_HEIGHT = 28
HEADER_COLLAPSED_HEIGHT = 8
COLLAPSED_NOTE_HEADER_HEIGHT = 24
WINDOW_FRAME_PADDING = 2
EDITOR_EMOJI_TAG = "edit_emoji"
SAVE_DEBOUNCE_MS = 300
AUTOSAVE_INTERVAL_MS = 5000
DAILY_BACKUP_DIR_NAME = "daily-backups"
MINIMIZE_GUARD_INTERVAL_MS = 300
FOCUS_TRANSITION_GRACE_MS = 900
SHELL_COVER_STREAK_REQUIRED = 2
DESKTOP_OVERRIDE_STREAK_REQUIRED = 2
DESKTOP_OVERRIDE_REAPPLY_MIN_INTERVAL_MS = 3000
DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED = 3
DEFAULT_HEIGHT = DEFAULT_BODY_HEIGHT + HEADER_COLLAPSED_HEIGHT + WINDOW_FRAME_PADDING
LIVE_MARKDOWN_EDITOR_MIN_OVERLAY_LINES = 3
LIVE_MARKDOWN_EDITOR_MAX_OVERLAY_LINES = 5
LIVE_MARKDOWN_EDITOR_EDGE_PAD_PX = 4
INSTANCE_SIGNAL_HOST = "127.0.0.1"
INSTANCE_SIGNAL_POLL_MS = 100
INSTANCE_SIGNAL_RETRY_COUNT = 20
INSTANCE_COMMAND_POLL_MS = 120
TRAY_ICON_SIZE = 64
TRAY_ICON_OVERSAMPLE = 4
TRAY_START_TIMEOUT_SECONDS = 5.0
TRAY_STOP_TIMEOUT_SECONDS = 5.0
BIN_NOTE_LABEL_MAX_CHARS = 72
BIN_EMPTY_NOTE_LABEL = "Untitled note"
RUNTIME_COMMAND_NEW_NOTE = "new_note"
RUNTIME_COMMAND_SHOW_BIN = "show_bin"
RUNTIME_COMMAND_SHOW_NOTES = "show_notes"
RUNTIME_COMMAND_EXIT = "exit"
RUNTIME_COMMAND_TRAY_ERROR = "tray_error"
EXIT_SAVE_ERROR_MESSAGE = (
    "GhostSticky could not save your notes, so it stayed open. "
    "Check available disk space and folder access, then try Exit again."
)
TRAY_START_ERROR_MESSAGE = (
    "GhostSticky could not create its notification-area icon. "
    "Reinstall the runtime requirements, then restart GhostSticky."
)
NO_BACKUP_COPY_MESSAGE = "No backup copy is available yet."
NOTIFICATION_BANNER_DURATION_MS = 12000
NOTIFICATION_BANNER_WRAP_PIXELS = 360
ATTACHMENTS_DIR_NAME = "attachments"
ATTACHMENTS_TRASH_DIR_NAME = ".trash"
ATTACHMENT_ORPHAN_GRACE_SECONDS = 24 * 60 * 60
MAX_MARKDOWN_PREVIEW_IMAGE_BYTES = 5 * 1024 * 1024

TASK_UNCHECKED_SYMBOL = "⬜️"
TASK_CHECKED_SYMBOL = "✅"
BUTTON_LABEL_NEW_NOTE = "+"
BUTTON_LABEL_LINK = "🔗"
BUTTON_LABEL_IMAGE = "🖼"
BUTTON_LABEL_COLOR = "◐"
BUTTON_LABEL_LAYER_OVER = "↑"
BUTTON_LABEL_LAYER_UNDER = "↓"
BUTTON_LABEL_CLOSE = "×"
EMOJI_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "seguiemj.ttf"
UI_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf"
UI_SEMIBOLD_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "seguisb.ttf"
UI_ITALIC_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeuii.ttf"
UI_SYMBOL_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "seguisym.ttf"
UI_ICON_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "SegoeIcons.ttf"
UI_ICON_FALLBACK_FONT_PATH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segmdl2.ttf"
EMOJI_IMAGE_FONT_SIZE = 18
TITLE_BUTTON_ICON_WIDTH_PX = 26
TITLE_BUTTON_ICON_HEIGHT_PX = 22
TITLE_BUTTON_GLYPH_SIZE = 13
TITLE_BUTTON_ICON_FONT_SIZE = 15
TITLE_BUTTON_STROKE_WIDTH = 2
TITLE_BUTTON_ICON_OVERSAMPLE = 4
TITLE_BUTTON_ROW_MIN_WIDTH = 310
MIN_WIDTH = max(BASE_MIN_WIDTH, TITLE_BUTTON_ROW_MIN_WIDTH)
TITLE_BUTTON_ICON_GLYPH_LINK = "\ue71b"
TITLE_BUTTON_ICON_GLYPH_IMAGE = "\ue91b"
TITLE_BUTTON_ICON_GLYPH_COLOR = "\ue790"
TITLE_BUTTON_ICON_GLYPH_LAYER_OVER = "\ue74a"
TITLE_BUTTON_ICON_GLYPH_LAYER_UNDER = "\ue74b"
TITLE_BUTTON_ICON_GLYPH_NEW = "\ue710"
TITLE_BUTTON_ICON_GLYPH_CLOSE = "\ue711"
RESIZE_EDGE_HIT_PX = 5


def _new_icon_canvas(size: int | tuple[int, int]) -> object | None:
    if Image is None:
        return None
    if isinstance(size, tuple):
        width, height = size
    else:
        width = height = int(size)
    return Image.new("RGBA", (int(width), int(height)), (0, 0, 0, 0))


def _rounded_rectangle(draw: object, box: tuple[int, int, int, int], *, radius: int, fill: str, outline: str | None = None, width: int = 1) -> None:
    try:
        draw.rounded_rectangle(box, radius=int(radius), fill=fill, outline=outline, width=int(width))
    except AttributeError:
        draw.rectangle(box, fill=fill, outline=outline, width=int(width))


def _photo_image_from_pil(image: object | None) -> object | None:
    if image is None or ImageTk is None:
        return None
    return ImageTk.PhotoImage(image)


def _pil_lanczos_resample() -> object | None:
    if Image is None:
        return None
    resampling = getattr(Image, "Resampling", None)
    if resampling is not None:
        return resampling.LANCZOS
    return getattr(Image, "LANCZOS", None)


_UI_FONT_CACHE: dict[tuple[tuple[str, ...], int], object] = {}


def _ui_font(size: int, *paths: Path) -> object | None:
    if ImageFont is None:
        return None
    key = (tuple(str(path) for path in paths), int(size))
    cached = _UI_FONT_CACHE.get(key)
    if cached is not None:
        return cached
    for path in paths:
        try:
            if path.exists():
                font = ImageFont.truetype(str(path), int(size))
                _UI_FONT_CACHE[key] = font
                return font
        except Exception:
            continue
    try:
        font = ImageFont.load_default()
    except Exception:
        return None
    _UI_FONT_CACHE[key] = font
    return font


def _emoji_base_char(value: str) -> bool:
    if not value:
        return False
    codepoint = ord(value)
    return (
        0x1F000 <= codepoint <= 0x1FAFF
        or 0x2600 <= codepoint <= 0x27BF
        or 0x2B00 <= codepoint <= 0x2BFF
    )


def _emoji_modifier_char(value: str) -> bool:
    if not value:
        return False
    codepoint = ord(value)
    return (
        value == "\ufe0f"
        or value == "\u20e3"
        or 0x1F3FB <= codepoint <= 0x1F3FF
    )


def split_rich_emoji_runs(value: str) -> list[tuple[bool, str]]:
    segments: list[tuple[bool, str]] = []
    text_buffer: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if not _emoji_base_char(char):
            text_buffer.append(char)
            index += 1
            continue
        if text_buffer:
            segments.append((False, "".join(text_buffer)))
            text_buffer = []
        start = index
        index += 1
        while index < len(value) and _emoji_modifier_char(value[index]):
            index += 1
        while index + 1 < len(value) and value[index] == "\u200d" and _emoji_base_char(value[index + 1]):
            index += 2
            while index < len(value) and _emoji_modifier_char(value[index]):
                index += 1
        segments.append((True, value[start:index]))
    if text_buffer:
        segments.append((False, "".join(text_buffer)))
    return segments


_EMOJI_FONT_CACHE: dict[int, object] = {}


def _browser_emoji_font(size: int) -> object | None:
    if ImageFont is None or not EMOJI_FONT_PATH.exists():
        return None
    size = int(size)
    cached = _EMOJI_FONT_CACHE.get(size)
    if cached is not None:
        return cached
    try:
        font = ImageFont.truetype(str(EMOJI_FONT_PATH), size)
    except Exception:
        return None
    _EMOJI_FONT_CACHE[size] = font
    return font


def _browser_emoji_image(value: str, size: int = EMOJI_IMAGE_FONT_SIZE) -> object | None:
    if Image is None or ImageDraw is None:
        return None
    font = _browser_emoji_font(size)
    if font is None:
        return None
    probe = Image.new("RGBA", (size * 4, size * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(probe)
    try:
        bbox = draw.textbbox((0, 0), value, font=font, embedded_color=True)
    except Exception:
        return None
    if bbox is None:
        return None
    width = max(1, int(bbox[2] - bbox[0] + 4))
    height = max(1, int(bbox[3] - bbox[1] + 4))
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    try:
        draw.text((2 - int(bbox[0]), 2 - int(bbox[1])), value, font=font, embedded_color=True)
    except Exception:
        return None
    return image


def _task_status_icon(checked: bool, size: int = 16) -> object | None:
    image = _new_icon_canvas(size)
    if image is None or ImageDraw is None:
        return None
    draw = ImageDraw.Draw(image)
    if checked:
        _rounded_rectangle(draw, (1, 1, size - 2, size - 2), radius=4, fill="#27b35f", outline="#168141", width=1)
        draw.line(
            [(size * 0.25, size * 0.52), (size * 0.43, size * 0.69), (size * 0.76, size * 0.31)],
            fill="white",
            width=max(2, size // 7),
            joint="curve",
        )
    else:
        _rounded_rectangle(draw, (1, 1, size - 2, size - 2), radius=4, fill="#ffffff", outline="#4f8fe8", width=2)
        _rounded_rectangle(draw, (3, 3, size - 4, size - 4), radius=3, fill="#eef5ff")
    return image


def _title_button_text_icon(
    text: str,
    color: str,
    *,
    size: int = TITLE_BUTTON_GLYPH_SIZE,
    underline: bool = False,
    strikethrough: bool = False,
    font_paths: tuple[Path, ...] = (),
    x_offset: float = 0,
    y_offset: float = -1,
) -> object | None:
    image = _new_icon_canvas((TITLE_BUTTON_ICON_WIDTH_PX, TITLE_BUTTON_ICON_HEIGHT_PX))
    if image is None or ImageDraw is None:
        return None
    draw = ImageDraw.Draw(image)
    font = _ui_font(int(size), *font_paths) if font_paths else _ui_font(int(size), UI_FONT_PATH)
    if font is None:
        return None
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
    except Exception:
        return None
    width = int(bbox[2] - bbox[0])
    height = int(bbox[3] - bbox[1])
    x = int(round((TITLE_BUTTON_ICON_WIDTH_PX - width) / 2 - bbox[0] + x_offset))
    y = int(round((TITLE_BUTTON_ICON_HEIGHT_PX - height) / 2 - bbox[1] + y_offset))
    try:
        draw.text((x, y), text, font=font, fill=color)
    except Exception:
        return None
    if underline:
        line_y = min(TITLE_BUTTON_ICON_HEIGHT_PX - 5, y + height + 1)
        draw.line([(6, line_y), (TITLE_BUTTON_ICON_WIDTH_PX - 6, line_y)], fill=color, width=1)
    if strikethrough:
        line_y = int(round(y + height / 2 + 1))
        draw.line([(6, line_y), (TITLE_BUTTON_ICON_WIDTH_PX - 6, line_y)], fill=color, width=1)
    return image


def _title_button_vector_icon(draw_callback, *, scale: int = TITLE_BUTTON_ICON_OVERSAMPLE) -> object | None:
    if Image is None or ImageDraw is None:
        return None
    scale = max(1, int(scale))
    image = _new_icon_canvas((TITLE_BUTTON_ICON_WIDTH_PX * scale, TITLE_BUTTON_ICON_HEIGHT_PX * scale))
    if image is None:
        return None
    draw = ImageDraw.Draw(image)
    draw_callback(draw, scale)
    resample = _pil_lanczos_resample()
    try:
        if resample is not None:
            return image.resize((TITLE_BUTTON_ICON_WIDTH_PX, TITLE_BUTTON_ICON_HEIGHT_PX), resample=resample)
        return image.resize((TITLE_BUTTON_ICON_WIDTH_PX, TITLE_BUTTON_ICON_HEIGHT_PX))
    except Exception:
        return None


def _new_note_icon(color: str, size: int = 18) -> object | None:
    text_icon = _title_button_text_icon(
        TITLE_BUTTON_ICON_GLYPH_NEW,
        color,
        size=TITLE_BUTTON_ICON_FONT_SIZE,
        font_paths=(UI_ICON_FONT_PATH, UI_ICON_FALLBACK_FONT_PATH, UI_SYMBOL_FONT_PATH, UI_FONT_PATH),
        y_offset=0,
    )
    if text_icon is not None:
        return text_icon

    def _draw(draw: object, scale: int) -> None:
        stroke = max(1, int(round(1.75 * scale)))
        center_x = TITLE_BUTTON_ICON_WIDTH_PX * scale / 2.0
        center_y = TITLE_BUTTON_ICON_HEIGHT_PX * scale / 2.0
        arm = 5 * scale
        draw.line([(center_x, center_y - arm), (center_x, center_y + arm)], fill=color, width=stroke)
        draw.line([(center_x - arm, center_y), (center_x + arm, center_y)], fill=color, width=stroke)

    return _title_button_vector_icon(_draw)


def _link_icon(color: str, size: int = 18) -> object | None:
    text_icon = _title_button_text_icon(
        TITLE_BUTTON_ICON_GLYPH_LINK,
        color,
        size=TITLE_BUTTON_ICON_FONT_SIZE,
        font_paths=(UI_ICON_FONT_PATH, UI_ICON_FALLBACK_FONT_PATH, UI_SYMBOL_FONT_PATH, UI_FONT_PATH),
        y_offset=0,
    )
    if text_icon is not None:
        return text_icon

    def _draw(draw: object, scale: int) -> None:
        stroke = max(1, int(round(1.6 * scale)))
        _rounded_rectangle(
            draw,
            (5 * scale, 9 * scale, 13 * scale, 16 * scale),
            radius=3 * scale,
            fill=(0, 0, 0, 0),
            outline=color,
            width=stroke,
        )
        _rounded_rectangle(
            draw,
            (13 * scale, 6 * scale, 21 * scale, 13 * scale),
            radius=3 * scale,
            fill=(0, 0, 0, 0),
            outline=color,
            width=stroke,
        )
        draw.line([(11 * scale, 12 * scale), (15 * scale, 10 * scale)], fill=color, width=stroke)

    return _title_button_vector_icon(_draw)


def _image_icon(color: str, size: int = 18) -> object | None:
    text_icon = _title_button_text_icon(
        TITLE_BUTTON_ICON_GLYPH_IMAGE,
        color,
        size=TITLE_BUTTON_ICON_FONT_SIZE,
        font_paths=(UI_ICON_FONT_PATH, UI_ICON_FALLBACK_FONT_PATH, UI_SYMBOL_FONT_PATH, UI_FONT_PATH),
        y_offset=-1,
    )
    if text_icon is not None:
        return text_icon

    def _draw(draw: object, scale: int) -> None:
        stroke = max(1, int(round(1.5 * scale)))
        _rounded_rectangle(
            draw,
            (5 * scale, 5 * scale, 21 * scale, 17 * scale),
            radius=2 * scale,
            fill=(0, 0, 0, 0),
            outline=color,
            width=stroke,
        )
        draw.ellipse((15 * scale, 7 * scale, 18 * scale, 10 * scale), fill=color)
        draw.line(
            [
                (7 * scale, 14 * scale),
                (10 * scale, 11 * scale),
                (13 * scale, 13 * scale),
                (17 * scale, 9 * scale),
                (20 * scale, 12 * scale),
            ],
            fill=color,
            width=stroke,
            joint="curve",
        )

    return _title_button_vector_icon(_draw)


def _color_icon(color: str, size: int = 18) -> object | None:
    text_icon = _title_button_text_icon(
        TITLE_BUTTON_ICON_GLYPH_COLOR,
        color,
        size=TITLE_BUTTON_ICON_FONT_SIZE,
        font_paths=(UI_ICON_FONT_PATH, UI_ICON_FALLBACK_FONT_PATH, UI_SYMBOL_FONT_PATH, UI_FONT_PATH),
        y_offset=-1,
    )
    if text_icon is not None:
        return text_icon

    def _draw(draw: object, scale: int) -> None:
        stroke = max(1, int(round(1.5 * scale)))
        draw.ellipse((6 * scale, 5 * scale, 19 * scale, 18 * scale), outline=color, width=stroke)
        draw.pieslice(
            (6 * scale, 5 * scale, 19 * scale, 18 * scale),
            start=96,
            end=264,
            fill=color,
            outline=color,
            width=stroke,
        )
        draw.ellipse(
            (12.5 * scale, 8 * scale, 15.5 * scale, 11 * scale),
            fill=(0, 0, 0, 0),
            outline=color,
            width=max(1, scale),
        )

    return _title_button_vector_icon(_draw)


def _layer_icon(direction: str, color: str, size: int = 18) -> object | None:
    text_icon = _title_button_text_icon(
        TITLE_BUTTON_ICON_GLYPH_LAYER_OVER if direction == "up" else TITLE_BUTTON_ICON_GLYPH_LAYER_UNDER,
        color,
        size=TITLE_BUTTON_ICON_FONT_SIZE,
        font_paths=(UI_ICON_FONT_PATH, UI_ICON_FALLBACK_FONT_PATH, UI_SYMBOL_FONT_PATH, UI_FONT_PATH),
        y_offset=0,
    )
    if text_icon is not None:
        return text_icon

    def _draw(draw: object, scale: int) -> None:
        stroke = max(1, int(round(1.6 * scale)))
        center_x = (TITLE_BUTTON_ICON_WIDTH_PX * scale - scale) / 2.0
        draw.line([(7 * scale, 16 * scale), (19 * scale, 16 * scale)], fill=color, width=stroke)
        draw.line([(8 * scale, 12 * scale), (18 * scale, 12 * scale)], fill=color, width=stroke)
        if direction == "up":
            draw.line([(center_x, 4 * scale), (center_x, 10 * scale)], fill=color, width=stroke)
            draw.line([(center_x, 4 * scale), (center_x - 4 * scale, 8 * scale)], fill=color, width=stroke)
            draw.line([(center_x, 4 * scale), (center_x + 4 * scale, 8 * scale)], fill=color, width=stroke)
        else:
            draw.line([(center_x, 6 * scale), (center_x, 13 * scale)], fill=color, width=stroke)
            draw.line([(center_x, 13 * scale), (center_x - 4 * scale, 9 * scale)], fill=color, width=stroke)
            draw.line([(center_x, 13 * scale), (center_x + 4 * scale, 9 * scale)], fill=color, width=stroke)

    return _title_button_vector_icon(_draw)


def _close_icon(color: str, size: int = 18) -> object | None:
    text_icon = _title_button_text_icon(
        TITLE_BUTTON_ICON_GLYPH_CLOSE,
        color,
        size=TITLE_BUTTON_ICON_FONT_SIZE,
        font_paths=(UI_ICON_FONT_PATH, UI_ICON_FALLBACK_FONT_PATH, UI_SYMBOL_FONT_PATH, UI_FONT_PATH),
        y_offset=0,
    )
    if text_icon is not None:
        return text_icon

    def _draw(draw: object, scale: int) -> None:
        stroke = max(1, int(round(1.7 * scale)))
        center_x = TITLE_BUTTON_ICON_WIDTH_PX * scale / 2.0
        center_y = TITLE_BUTTON_ICON_HEIGHT_PX * scale / 2.0
        arm = 5 * scale
        draw.line([(center_x - arm, center_y - arm), (center_x + arm, center_y + arm)], fill=color, width=stroke)
        draw.line([(center_x + arm, center_y - arm), (center_x - arm, center_y + arm)], fill=color, width=stroke)

    return _title_button_vector_icon(_draw)


def create_tray_icon_image(size: int = TRAY_ICON_SIZE) -> object | None:
    """Return a small antialiased sticky-note image for the notification area."""
    if Image is None or ImageDraw is None:
        return None
    target_size = max(16, int(size))
    scale = TRAY_ICON_OVERSAMPLE
    canvas_size = target_size * scale
    image = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    margin = int(round(target_size * 0.09 * scale))
    right = canvas_size - margin
    bottom = canvas_size - margin
    radius = max(scale, int(round(target_size * 0.10 * scale)))
    outline_width = max(scale, int(round(target_size * 0.035 * scale)))
    fold = int(round(target_size * 0.25 * scale))
    line_width = max(scale, int(round(target_size * 0.045 * scale)))

    _rounded_rectangle(
        draw,
        (margin, margin, right, bottom),
        radius=radius,
        fill="#f4cf58",
        outline="#4a3b14",
        width=outline_width,
    )
    fold_left = right - fold
    fold_bottom = margin + fold
    draw.polygon(
        ((fold_left, margin), (right, fold_bottom), (fold_left, fold_bottom)),
        fill="#fff0ad",
    )
    draw.line(
        ((fold_left, margin), (fold_left, fold_bottom), (right, fold_bottom)),
        fill="#4a3b14",
        width=outline_width,
        joint="curve",
    )
    text_left = margin + int(round(target_size * 0.14 * scale))
    text_right = right - int(round(target_size * 0.14 * scale))
    text_top = margin + int(round(target_size * 0.38 * scale))
    text_gap = int(round(target_size * 0.14 * scale))
    for index, shorten in enumerate((0, int(round(target_size * 0.14 * scale)), int(round(target_size * 0.05 * scale)))):
        y = text_top + index * text_gap
        draw.line(
            ((text_left, y), (text_right - shorten, y)),
            fill="#6d581c",
            width=line_width,
        )

    resample = _pil_lanczos_resample()
    if resample is not None:
        return image.resize((target_size, target_size), resample=resample)
    return image.resize((target_size, target_size))


FORMAT_COMBO_TAGS = ("fmt_b", "fmt_i", "fmt_bi")
UNDERLINE_TAG = "fmt_u"
ALL_FORMAT_TAGS = FORMAT_COMBO_TAGS + (UNDERLINE_TAG,)

NOTE_THEMES = [
    {
        "name": "Sun",
        "short": "Y",
        "border": "#b9a867",
        "note_bg": "#fff8b8",
        "header": "#f2dc7d",
        "header_idle": "#e3cf78",
        "text": "#332b17",
        "text_soft": "#5d4e2d",
        "selection_bg": "#d8bb5c",
        "selection_fg": "#2b2211",
        "button_bg": "#e9cf66",
        "button_bg_active": "#d8bd4d",
        "button_fg": "#42361b",
        "button_fg_active": "#241a0d",
        "grip": "#ddc86e",
    },
    {
        "name": "Mint",
        "short": "G",
        "border": "#79a08c",
        "note_bg": "#e8fff1",
        "header": "#b8ebc9",
        "header_idle": "#a6dcb8",
        "text": "#173526",
        "text_soft": "#2d5b44",
        "selection_bg": "#8fd1a8",
        "selection_fg": "#123325",
        "button_bg": "#a9ddb7",
        "button_bg_active": "#90cca0",
        "button_fg": "#1d4a35",
        "button_fg_active": "#102b1f",
        "grip": "#94c9a7",
    },
    {
        "name": "Rose",
        "short": "R",
        "border": "#a16f77",
        "note_bg": "#ffecef",
        "header": "#f4bfc7",
        "header_idle": "#e4aab3",
        "text": "#3f1f24",
        "text_soft": "#6d3a44",
        "selection_bg": "#d8929d",
        "selection_fg": "#37171d",
        "button_bg": "#e7a9b2",
        "button_bg_active": "#d88d99",
        "button_fg": "#562830",
        "button_fg_active": "#34171d",
        "grip": "#d08b96",
    },
    {
        "name": "Ocean",
        "short": "B",
        "border": "#6d8ea9",
        "note_bg": "#ecf6ff",
        "header": "#b8d6f0",
        "header_idle": "#a6c6e0",
        "text": "#162b3f",
        "text_soft": "#2f4f6d",
        "selection_bg": "#8eb8dd",
        "selection_fg": "#14273b",
        "button_bg": "#a9cae6",
        "button_bg_active": "#8eb7d8",
        "button_fg": "#27415b",
        "button_fg_active": "#152a3e",
        "grip": "#8eb1cf",
    },
    {
        "name": "Slate",
        "short": "S",
        "border": "#626873",
        "note_bg": "#e9edf3",
        "header": "#c5ced9",
        "header_idle": "#b3bdc9",
        "text": "#1e2430",
        "text_soft": "#3f4b5f",
        "selection_bg": "#95a6bf",
        "selection_fg": "#152030",
        "button_bg": "#b4bfcc",
        "button_bg_active": "#9dabbc",
        "button_fg": "#2f3d51",
        "button_fg_active": "#1d2735",
        "grip": "#98a4b7",
    },
]

try:
    from pyvda import AppView  # type: ignore
except Exception:
    AppView = None


@dataclass
class ScreenBounds:
    x: int
    y: int
    width: int
    height: int


@dataclass
class MarkdownAnalysis:
    ast: list[dict[str, object]]
    plain_text: str
    uses_markdown: bool


@dataclass
class MarkdownPreviewSegment:
    kind: str
    text: str = ""
    summary_text: str = ""
    body_text: str = ""
    default_open: bool = False


@dataclass
class TextViewState:
    insert_index: str
    anchor_index: str | None = None
    selection_start: str | None = None
    selection_end: str | None = None
    yview_fraction: float | None = None


@dataclass(frozen=True)
class SelectionIntent:
    start_offset: int
    end_offset: int
    insert_offset: int | None = None
    anchor_offset: int | None = None

    def active_edge_offset(self, *, direction: int) -> int:
        if self.insert_offset in {self.start_offset, self.end_offset}:
            return int(self.insert_offset)
        if self.anchor_offset == self.start_offset:
            return self.end_offset
        if self.anchor_offset == self.end_offset:
            return self.start_offset
        return self.start_offset if direction < 0 else self.end_offset


@dataclass(frozen=True)
class MarkdownPreviewBlock:
    text: str
    leading_blank_lines: int = 0
    compact_before_list: bool = True


@dataclass(frozen=True)
class ClosedNoteBinEntry:
    note_id: int
    label: str


@dataclass(frozen=True)
class PersistedNoteState:
    note_id: int | None
    x: int
    y: int
    width: int
    height: int
    body_height: int
    text: str
    theme_id: int
    layer_mode: str
    collapsed: bool
    closed: bool = False

    def as_closed(self) -> "PersistedNoteState":
        return PersistedNoteState(
            note_id=self.note_id,
            x=self.x,
            y=self.y,
            width=self.width,
            height=self.height,
            body_height=self.body_height,
            text=self.text,
            theme_id=self.theme_id,
            layer_mode=self.layer_mode,
            collapsed=self.collapsed,
            closed=True,
        )

    def to_payload_item(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "x": int(self.x),
            "y": int(self.y),
            "width": int(self.width),
            "height": int(self.height),
            "body_height": int(self.body_height),
            "text": str(self.text),
            "theme_id": int(self.theme_id),
            "layer_mode": self.layer_mode,
            "collapsed": bool(self.collapsed),
        }
        if self.note_id is not None:
            payload["id"] = int(self.note_id)
        if self.closed:
            payload["closed"] = True
        return payload

    def to_create_kwargs(
        self,
        *,
        imported_offset: int = 0,
        force_new_id: bool = False,
        from_load: bool = True,
    ) -> dict[str, object]:
        return {
            "note_id": None if force_new_id else self.note_id,
            "x": self.x + imported_offset,
            "y": self.y + imported_offset,
            "width": self.width,
            "body_height": self.body_height,
            "is_collapsed": self.collapsed,
            "text_value": self.text,
            "theme_id": self.theme_id,
            "layer_mode": self.layer_mode,
            "tag_spans": None,
            "from_load": from_load,
        }


@dataclass(frozen=True)
class PersistedNoteCollection:
    next_id: int
    last_active_note_id: int | None
    notes: tuple[PersistedNoteState, ...]

    def to_payload(self) -> dict[str, object]:
        return {
            "next_id": int(self.next_id),
            "last_active_note_id": self.last_active_note_id,
            "notes": [note.to_payload_item() for note in self.notes],
        }


@dataclass(frozen=True)
class PayloadRecoveryScore:
    note_count: int = 0
    non_empty_text_count: int = 0
    meaningful_text_count: int = 0
    total_text_length: int = 0

    def is_recoverable(self) -> bool:
        return self.meaningful_text_count > 0


LOW_CONFIDENCE_NOTE_TEXT_CHARS = frozenset("-+*\u2022[](){}#_~`>:=|.")
LOW_CONFIDENCE_TASK_MARKER_RE = re.compile(
    r"(?im)^\s*(?:>\s*)*(?:(?:[-+*])|\d+[.)])?\s*\[[ xX]\]\s*$"
)


def recovery_meaningful_text_probe(text_value: str) -> str:
    return LOW_CONFIDENCE_TASK_MARKER_RE.sub("", text_value)


def note_text_has_meaningful_content(text_value: str) -> bool:
    for char in recovery_meaningful_text_probe(text_value):
        if char.isspace() or char in LOW_CONFIDENCE_NOTE_TEXT_CHARS:
            continue
        if unicodedata.category(char).startswith(("L", "N", "S")):
            return True
    return False


def note_payload_recovery_score(payload: object) -> PayloadRecoveryScore:
    if not isinstance(payload, dict):
        return PayloadRecoveryScore()
    raw_notes = payload.get("notes")
    if not isinstance(raw_notes, list):
        return PayloadRecoveryScore()

    note_count = 0
    non_empty_text_count = 0
    meaningful_text_count = 0
    total_text_length = 0
    for raw_note in raw_notes:
        if not isinstance(raw_note, dict):
            continue
        note_count += 1
        raw_text = raw_note.get("text", "")
        text_value = raw_text if isinstance(raw_text, str) else str(raw_text)
        text_length = len(text_value.strip())
        if text_length:
            non_empty_text_count += 1
            total_text_length += text_length
        if note_text_has_meaningful_content(text_value):
            meaningful_text_count += 1
    return PayloadRecoveryScore(
        note_count=note_count,
        non_empty_text_count=non_empty_text_count,
        meaningful_text_count=meaningful_text_count,
        total_text_length=total_text_length,
    )


def payload_recovery_rank(payload: object) -> tuple[int, int, int, int, int]:
    score = note_payload_recovery_score(payload)
    return (
        int(score.is_recoverable()),
        score.note_count,
        score.meaningful_text_count,
        score.non_empty_text_count,
        score.total_text_length,
    )


@dataclass(frozen=True)
class NoteCommandSpec:
    action: str
    callback_name: str
    hotkey_label: str | None = None
    bind_sequences: tuple[str, ...] = ()
    button_attr: str | None = None
    button_text: str | None = None
    button_width: int = 3
    button_padx: tuple[int, int] = (0, 0)
    button_hint: str | None = None
    menu_label: str | None = None
    menu_index_key: str | None = None


@dataclass(frozen=True)
class ShortcutActionSpec:
    action: str
    keysyms: tuple[str, ...] = ()
    keycodes: tuple[int, ...] = ()
    shift: bool | None = None


@dataclass(frozen=True)
class MarkdownWrapperSpec:
    name: str
    md_pair: tuple[str, str] | None
    md_alt_pair: tuple[str, str] | None
    html_open_tags: tuple[str, ...]
    html_close_tags: tuple[str, ...]
    ast_node_type: str | None
    toggle_callback_name: str
    shortcut_keysym: str
    shortcut_shift: bool | None = None

    @property
    def markdown_pairs(self) -> tuple[tuple[str, str], ...]:
        pairs: list[tuple[str, str]] = []
        if self.md_pair is not None:
            pairs.append(self.md_pair)
        if self.md_alt_pair is not None:
            pairs.append(self.md_alt_pair)
        return tuple(pairs)

    @property
    def html_pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (f"<{open_tag}>", f"</{close_tag}>")
            for open_tag, close_tag in zip(self.html_open_tags, self.html_close_tags)
        )

    @property
    def wrapper_pairs(self) -> tuple[tuple[str, str], ...]:
        return self.markdown_pairs + self.html_pairs

    @property
    def default_pair(self) -> tuple[str, str]:
        if self.md_pair is not None:
            return self.md_pair
        if self.html_pairs:
            return self.html_pairs[0]
        raise ValueError(f"Markdown wrapper {self.name!r} has no wrapper pair")


@dataclass(frozen=True)
class MenuEntrySpec:
    kind: str
    action: str | None = None


class NoteMode(Enum):
    COLLAPSED = "collapsed"
    EDITOR = "editor"
    NONEDITING_PREVIEW = "nonediting_preview"


@dataclass(frozen=True)
class NoteViewState:
    is_collapsed: bool
    controls_visible: bool
    passive_header_reopen_active: bool
    active_preview_mode_active: bool
    preview_visible: bool = False
    supports_nonediting_preview: bool = False
    has_legacy_text_formatting: bool = False

    def note_mode(self) -> NoteMode:
        if self.is_collapsed:
            return NoteMode.COLLAPSED
        if not self.controls_visible and self.preview_visible:
            return NoteMode.NONEDITING_PREVIEW
        return NoteMode.EDITOR

    def has_nonediting_preview_intent(self) -> bool:
        return self.has_explicit_nonediting_preview_intent() or not self.controls_visible

    def has_explicit_nonediting_preview_intent(self) -> bool:
        return self.passive_header_reopen_active or self.active_preview_mode_active

    def should_show_nonediting_preview(self) -> bool:
        if self.is_collapsed:
            return False
        if self.passive_header_reopen_active:
            return not self.has_legacy_text_formatting
        return self.supports_nonediting_preview and (
            self.active_preview_mode_active
            or not self.controls_visible
        )

    def should_force_nonediting_controls_hidden(self) -> bool:
        return (
            not self.is_collapsed
            and self.controls_visible
            and self.has_explicit_nonediting_preview_intent()
        )

    def needs_editor_reentry(self) -> bool:
        return (
            not self.is_collapsed
            and (
                self.has_explicit_nonediting_preview_intent()
                or not self.controls_visible
                or self.preview_visible
            )
        )


class CommandTarget(Enum):
    NONE = "none"
    APP = "app"
    EDITOR = "editor"
    PREVIEW = "preview"


@dataclass(frozen=True)
class NoteCommandContext:
    mode: NoteMode
    can_edit_text: bool
    read_only: bool = False
    can_undo: bool = False
    can_redo: bool = False
    can_reopen: bool = False
    editor_has_selection: bool = False
    preview_has_selection: bool = False
    clipboard_has_pasteable_content: bool | None = None


@dataclass(frozen=True)
class NoteCommandDecision:
    enabled: bool
    target: CommandTarget = CommandTarget.NONE
    enter_editor: bool = False


MARKDOWN_WRAPPERS: tuple[MarkdownWrapperSpec, ...] = (
    MarkdownWrapperSpec(
        name="bold",
        md_pair=("**", "**"),
        md_alt_pair=None,
        html_open_tags=("strong", "b"),
        html_close_tags=("strong", "b"),
        ast_node_type="strong",
        toggle_callback_name="_toggle_bold",
        shortcut_keysym="b",
    ),
    MarkdownWrapperSpec(
        name="italic",
        md_pair=("*", "*"),
        md_alt_pair=("_", "_"),
        html_open_tags=("em", "i"),
        html_close_tags=("em", "i"),
        ast_node_type="emphasis",
        toggle_callback_name="_toggle_italic",
        shortcut_keysym="i",
        shortcut_shift=False,
    ),
    MarkdownWrapperSpec(
        name="underline",
        md_pair=None,
        md_alt_pair=None,
        html_open_tags=("u", "ins"),
        html_close_tags=("u", "ins"),
        ast_node_type=None,
        toggle_callback_name="_toggle_underline",
        shortcut_keysym="u",
    ),
    MarkdownWrapperSpec(
        name="strikethrough",
        md_pair=("~~", "~~"),
        md_alt_pair=None,
        html_open_tags=("del", "s", "strike"),
        html_close_tags=("del", "s", "strike"),
        ast_node_type="strikethrough",
        toggle_callback_name="_toggle_strikethrough",
        shortcut_keysym="x",
        shortcut_shift=True,
    ),
)
MARKDOWN_WRAPPERS_BY_NAME = {spec.name: spec for spec in MARKDOWN_WRAPPERS}
MARKDOWN_WRAPPER_ACTIONS: tuple[str, ...] = tuple(spec.name for spec in MARKDOWN_WRAPPERS)
MARKDOWN_WRAPPERS_BY_AST_NODE = {
    spec.ast_node_type: spec
    for spec in MARKDOWN_WRAPPERS
    if spec.ast_node_type is not None
}
MARKDOWN_WRAPPERS_BY_HTML_OPEN_TAG = {
    tag: spec
    for spec in MARKDOWN_WRAPPERS
    for tag in spec.html_open_tags
}
MARKDOWN_WRAPPERS_BY_HTML_CLOSE_TAG = {
    tag: spec
    for spec in MARKDOWN_WRAPPERS
    for tag in spec.html_close_tags
}
MARKDOWN_WRAPPER_HTML_TAGS = frozenset(MARKDOWN_WRAPPERS_BY_HTML_OPEN_TAG) | frozenset(MARKDOWN_WRAPPERS_BY_HTML_CLOSE_TAG)


def markdown_wrapper_pairs(name: str) -> tuple[tuple[str, str], ...]:
    return MARKDOWN_WRAPPERS_BY_NAME[name].wrapper_pairs


def markdown_clear_formatting_wrapper_pairs() -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for spec in MARKDOWN_WRAPPERS:
        pairs.extend(spec.html_pairs)
    for spec in MARKDOWN_WRAPPERS:
        pairs.extend(spec.markdown_pairs)
    return tuple(pairs)


def _control_bind_sequences_for_key(shortcut_keysym: str, *, shift: bool | None = None) -> tuple[str, ...]:
    key = str(shortcut_keysym or "").lower()
    if shift:
        return (f"<Control-Shift-{key}>", f"<Control-Shift-{key.upper()}>")
    return (f"<Control-{key}>", f"<Control-{key.upper()}>")


def _control_hotkey_label(shortcut_keysym: str, *, shift: bool | None = None) -> str:
    key = str(shortcut_keysym or "").upper()
    return f"Ctrl+Shift+{key}" if shift else f"Ctrl+{key}"


def _shortcut_keycode(shortcut_keysym: str) -> int:
    key = str(shortcut_keysym or "")
    if len(key) == 1 and key.isalpha():
        return ord(key.upper())
    raise ValueError(f"Unsupported control shortcut keysym: {shortcut_keysym!r}")


def _note_command_spec_for_markdown_wrapper(spec: MarkdownWrapperSpec) -> NoteCommandSpec:
    label = spec.name.replace("_", " ").title()
    hotkey_label = _control_hotkey_label(spec.shortcut_keysym, shift=spec.shortcut_shift)
    return NoteCommandSpec(
        action=spec.name,
        callback_name=spec.toggle_callback_name,
        hotkey_label=hotkey_label,
        bind_sequences=_control_bind_sequences_for_key(spec.shortcut_keysym, shift=spec.shortcut_shift),
        button_attr=f"btn_{spec.name}",
        button_text=label[0],
        button_width=3,
        button_padx=(0, 4) if spec.name == "underline" else (0, 2),
        button_hint=f"{label} ({hotkey_label})",
        menu_label=label,
    )


def _shortcut_action_spec_for_markdown_wrapper(spec: MarkdownWrapperSpec) -> ShortcutActionSpec:
    return ShortcutActionSpec(
        action=spec.name,
        keysyms=(spec.shortcut_keysym.lower(),),
        keycodes=(_shortcut_keycode(spec.shortcut_keysym),),
        shift=spec.shortcut_shift,
    )


MARKDOWN_WRAPPER_COMMAND_SPECS: tuple[NoteCommandSpec, ...] = tuple(
    _note_command_spec_for_markdown_wrapper(spec)
    for spec in MARKDOWN_WRAPPERS
)
MARKDOWN_WRAPPER_SHORTCUT_SPECS: tuple[ShortcutActionSpec, ...] = tuple(
    _shortcut_action_spec_for_markdown_wrapper(spec)
    for spec in MARKDOWN_WRAPPERS
)


class NoteCommandPolicy:
    """Pure command routing rules shared by menus, hotkeys, and handlers."""

    ALWAYS_ENABLED_ACTIONS = {
        "new_note",
        "import_file",
        "toggle_collapsed",
        "toggle_layer",
        "next_color",
        "export_note",
        "export_all_notes",
        "restore_backup_copy",
        "save",
        "close_note",
    }
    EDIT_REENTRY_ACTIONS = {
        *MARKDOWN_WRAPPER_ACTIONS,
        "link",
        "image",
        "clear_formatting",
    }

    @classmethod
    def evaluate(cls, action: str, context: NoteCommandContext) -> NoteCommandDecision:
        if context.read_only and action not in {"copy", "select_all", "close_note"}:
            return NoteCommandDecision(enabled=False)
        if action in cls.ALWAYS_ENABLED_ACTIONS:
            return NoteCommandDecision(enabled=True, target=CommandTarget.APP)
        if action == "reopen_closed":
            return NoteCommandDecision(enabled=context.can_reopen, target=CommandTarget.APP)
        if action == "undo":
            return NoteCommandDecision(
                enabled=context.can_undo and context.can_edit_text,
                target=CommandTarget.EDITOR,
                enter_editor=True,
            )
        if action == "redo":
            return NoteCommandDecision(
                enabled=context.can_redo and context.can_edit_text,
                target=CommandTarget.EDITOR,
                enter_editor=True,
            )
        if action == "cut":
            enabled = (
                context.mode is not NoteMode.NONEDITING_PREVIEW
                and context.can_edit_text
                and context.editor_has_selection
            )
            return NoteCommandDecision(enabled=enabled, target=CommandTarget.EDITOR, enter_editor=enabled)
        if action == "copy":
            if context.mode is NoteMode.NONEDITING_PREVIEW:
                return NoteCommandDecision(enabled=context.preview_has_selection, target=CommandTarget.PREVIEW)
            if context.editor_has_selection and context.can_edit_text:
                return NoteCommandDecision(enabled=True, target=CommandTarget.EDITOR, enter_editor=True)
            return NoteCommandDecision(enabled=context.preview_has_selection, target=CommandTarget.PREVIEW)
        if action == "paste":
            has_clipboard = context.clipboard_has_pasteable_content
            enabled = context.can_edit_text if has_clipboard is None else context.can_edit_text and has_clipboard
            return NoteCommandDecision(enabled=enabled, target=CommandTarget.EDITOR, enter_editor=enabled)
        if action == "select_all":
            if context.mode is NoteMode.NONEDITING_PREVIEW:
                return NoteCommandDecision(enabled=True, target=CommandTarget.PREVIEW)
            return NoteCommandDecision(
                enabled=context.can_edit_text,
                target=CommandTarget.EDITOR,
                enter_editor=context.can_edit_text,
            )
        if action in cls.EDIT_REENTRY_ACTIONS:
            return NoteCommandDecision(
                enabled=context.can_edit_text,
                target=CommandTarget.EDITOR,
                enter_editor=context.can_edit_text,
            )
        return NoteCommandDecision(enabled=False)


class TextWidgetSelectionService:
    """Selection extraction helpers for Tk text widgets."""

    @staticmethod
    def selection_text(widget: tk.Text) -> str | None:
        try:
            start = widget.index("sel.first")
            end = widget.index("sel.last")
            if widget.compare(start, "==", end):
                return None
            selected_text = widget.get(start, end)
        except tk.TclError:
            return None
        return selected_text if selected_text else None

    @staticmethod
    def tag_elide_enabled(widget: tk.Text, tag_name: str) -> bool:
        try:
            value = str(widget.tag_cget(tag_name, "elide")).strip().lower()
        except tk.TclError:
            return False
        return value in {"1", "true", "yes", "on"}

    @staticmethod
    def widget_char_offset(widget: tk.Text, index: str) -> int:
        try:
            counted = widget.count("1.0", index, "chars")
        except tk.TclError:
            counted = None
        if counted:
            return int(counted[0])
        return len(widget.get("1.0", index))

    @classmethod
    def explicit_selection_offsets(cls, widget: tk.Text) -> tuple[int, int] | None:
        try:
            start = widget.index("sel.first")
            end = widget.index("sel.last")
            if widget.compare(start, "==", end):
                return None
        except tk.TclError:
            return None
        start_offset = cls.widget_char_offset(widget, start)
        end_offset = cls.widget_char_offset(widget, end)
        if start_offset >= end_offset:
            return None
        return start_offset, end_offset

    @classmethod
    def active_selection_edge_offset(cls, widget: tk.Text, *, direction: int) -> int | None:
        selected = cls.explicit_selection_offsets(widget)
        if selected is None:
            return None
        start_offset, end_offset = selected
        try:
            insert_offset = cls.widget_char_offset(widget, widget.index(tk.INSERT))
        except tk.TclError:
            insert_offset = None
        try:
            anchor_offset = cls.widget_char_offset(widget, widget.index("anchor"))
        except tk.TclError:
            anchor_offset = None
        return SelectionIntent(
            start_offset=start_offset,
            end_offset=end_offset,
            insert_offset=insert_offset,
            anchor_offset=anchor_offset,
        ).active_edge_offset(direction=direction)

    @classmethod
    def visible_text_range(cls, widget: tk.Text, start: str, end: str) -> str:
        try:
            if widget.compare(start, ">=", end):
                return ""
            selection_start_offset = cls.widget_char_offset(widget, start)
            selection_end_offset = cls.widget_char_offset(widget, end)
            hidden_ranges: list[tuple[int, int]] = []
            for tag_name in widget.tag_names():
                if not cls.tag_elide_enabled(widget, str(tag_name)):
                    continue
                tag_ranges = widget.tag_ranges(tag_name)
                for range_index in range(0, len(tag_ranges), 2):
                    tag_start = str(tag_ranges[range_index])
                    tag_end = str(tag_ranges[range_index + 1])
                    if widget.compare(tag_end, "<=", start) or widget.compare(tag_start, ">=", end):
                        continue
                    hidden_start = max(selection_start_offset, cls.widget_char_offset(widget, tag_start))
                    hidden_end = min(selection_end_offset, cls.widget_char_offset(widget, tag_end))
                    if hidden_start < hidden_end:
                        hidden_ranges.append((hidden_start, hidden_end))
            hidden_ranges.sort()
            merged_hidden_ranges: list[tuple[int, int]] = []
            for hidden_start, hidden_end in hidden_ranges:
                if not merged_hidden_ranges or hidden_start > merged_hidden_ranges[-1][1]:
                    merged_hidden_ranges.append((hidden_start, hidden_end))
                else:
                    previous_start, previous_end = merged_hidden_ranges[-1]
                    merged_hidden_ranges[-1] = (previous_start, max(previous_end, hidden_end))
            visible_chunks: list[str] = []
            cursor_offset = selection_start_offset
            for hidden_start, hidden_end in merged_hidden_ranges:
                if cursor_offset < hidden_start:
                    visible_chunks.append(widget.get(f"1.0+{cursor_offset}c", f"1.0+{hidden_start}c"))
                cursor_offset = max(cursor_offset, hidden_end)
            if cursor_offset < selection_end_offset:
                visible_chunks.append(widget.get(f"1.0+{cursor_offset}c", f"1.0+{selection_end_offset}c"))
        except tk.TclError:
            return ""
        return "".join(visible_chunks)


NOTE_COMMAND_SPECS: tuple[NoteCommandSpec, ...] = (
    NoteCommandSpec(
        action="new_note",
        callback_name="create_neighbor_note",
        hotkey_label="Ctrl+N",
        bind_sequences=("<Control-n>", "<Control-N>"),
        button_attr="btn_new",
        button_text=BUTTON_LABEL_NEW_NOTE,
        button_width=3,
        button_padx=(0, 2),
        button_hint="New note (Ctrl+N)",
        menu_label="New note",
    ),
    NoteCommandSpec(
        action="reopen_closed",
        callback_name="_reopen_last_closed_note",
        hotkey_label="Ctrl+Shift+T",
        bind_sequences=("<Control-Shift-t>", "<Control-Shift-T>"),
        menu_label="Reopen last closed",
        menu_index_key="reopen",
    ),
    NoteCommandSpec(
        action="import_file",
        callback_name="_import_file",
        hotkey_label="Ctrl+O",
        bind_sequences=("<Control-o>", "<Control-O>"),
        menu_label="Import file...",
    ),
    NoteCommandSpec(
        action="undo",
        callback_name="_edit_undo",
        hotkey_label="Ctrl+Z",
        bind_sequences=("<Control-z>", "<Control-Z>"),
        menu_label="Undo",
        menu_index_key="undo",
    ),
    NoteCommandSpec(
        action="redo",
        callback_name="_edit_redo",
        hotkey_label="Ctrl+Y",
        bind_sequences=("<Control-y>", "<Control-Y>", "<Control-Shift-z>", "<Control-Shift-Z>"),
        menu_label="Redo",
        menu_index_key="redo",
    ),
    NoteCommandSpec(
        action="cut",
        callback_name="_edit_cut",
        hotkey_label="Ctrl+X",
        bind_sequences=("<Control-x>", "<Control-X>"),
        menu_label="Cut",
        menu_index_key="cut",
    ),
    NoteCommandSpec(
        action="copy",
        callback_name="_edit_copy",
        hotkey_label="Ctrl+C",
        bind_sequences=("<Control-c>", "<Control-C>"),
        menu_label="Copy",
        menu_index_key="copy",
    ),
    NoteCommandSpec(
        action="paste",
        callback_name="_edit_paste",
        hotkey_label="Ctrl+V",
        bind_sequences=("<Control-v>", "<Control-V>"),
        menu_label="Paste",
        menu_index_key="paste",
    ),
    NoteCommandSpec(
        action="select_all",
        callback_name="_edit_select_all",
        hotkey_label="Ctrl+A",
        bind_sequences=("<Control-a>", "<Control-A>"),
        menu_label="Select all",
        menu_index_key="select_all",
    ),
    NoteCommandSpec(
        action="toggle_collapsed",
        callback_name="toggle_collapsed",
        hotkey_label="Ctrl+M",
        bind_sequences=("<Control-m>", "<Control-M>"),
        menu_label="Toggle collapse",
        menu_index_key="collapse",
    ),
    NoteCommandSpec(
        action="toggle_layer",
        callback_name="toggle_layer",
        hotkey_label="Ctrl+L",
        bind_sequences=("<Control-l>", "<Control-L>"),
        button_attr="btn_layer",
        button_width=3,
        button_padx=(0, 4),
        button_hint="Toggle layer (Ctrl+L)",
        menu_label="Toggle layer",
        menu_index_key="layer",
    ),
    NoteCommandSpec(
        action="next_color",
        callback_name="cycle_theme",
        hotkey_label="Ctrl+Shift+C",
        bind_sequences=("<Control-Shift-c>", "<Control-Shift-C>"),
        button_attr="btn_color",
        button_text=BUTTON_LABEL_COLOR,
        button_width=3,
        button_padx=(0, 4),
        button_hint="Next color (Ctrl+Shift+C)",
        menu_label="Next color",
        menu_index_key="color",
    ),
    *MARKDOWN_WRAPPER_COMMAND_SPECS,
    NoteCommandSpec(
        action="link",
        callback_name="_insert_markdown_link",
        hotkey_label="Ctrl+K",
        bind_sequences=("<Control-k>", "<Control-K>"),
        button_attr="btn_link",
        button_text=BUTTON_LABEL_LINK,
        button_width=3,
        button_padx=(0, 2),
        button_hint="Insert link (Ctrl+K)",
        menu_label="Link",
        menu_index_key="link",
    ),
    NoteCommandSpec(
        action="image",
        callback_name="_insert_markdown_image_markup",
        hotkey_label="Ctrl+Shift+I",
        bind_sequences=("<Control-Shift-i>", "<Control-Shift-I>"),
        button_attr="btn_image",
        button_text=BUTTON_LABEL_IMAGE,
        button_width=3,
        button_padx=(0, 4),
        button_hint="Insert image (Ctrl+Shift+I)",
        menu_label="Image",
        menu_index_key="image",
    ),
    NoteCommandSpec(
        action="clear_formatting",
        callback_name="_clear_formatting",
        hotkey_label="Ctrl+0",
        bind_sequences=("<Control-0>", "<Control-KP_0>"),
        menu_label="Clear formatting",
    ),
    NoteCommandSpec(
        action="export_note",
        callback_name="_export_note",
        menu_label="Export note...",
    ),
    NoteCommandSpec(
        action="export_all_notes",
        callback_name="_export_all_notes",
        menu_label="Export all notes...",
    ),
    NoteCommandSpec(
        action="restore_backup_copy",
        callback_name="_restore_backup_copy",
        menu_label="Restore backup copy...",
    ),
    NoteCommandSpec(
        action="save",
        callback_name="_save_now",
        hotkey_label="Ctrl+S",
        bind_sequences=("<Control-s>", "<Control-S>"),
        menu_label="Save now",
    ),
    NoteCommandSpec(
        action="close_note",
        callback_name="close",
        hotkey_label="Ctrl+W",
        bind_sequences=("<Control-w>", "<Control-W>"),
        button_attr="btn_close",
        button_text=BUTTON_LABEL_CLOSE,
        button_width=3,
        button_padx=(0, 0),
        button_hint="Close note (Ctrl+W)",
        menu_label="Close note",
    ),
)

NOTE_COMMANDS_BY_ACTION = {spec.action: spec for spec in NOTE_COMMAND_SPECS}

NOTE_TITLE_BUTTON_ACTIONS: tuple[str, ...] = (
    *MARKDOWN_WRAPPER_ACTIONS,
    "link",
    "image",
    "next_color",
    "toggle_layer",
    "new_note",
    "close_note",
)

NOTE_CONTEXT_MENU_LAYOUT: tuple[MenuEntrySpec, ...] = (
    MenuEntrySpec("command", "new_note"),
    MenuEntrySpec("command", "reopen_closed"),
    MenuEntrySpec("command", "import_file"),
    MenuEntrySpec("separator"),
    MenuEntrySpec("command", "undo"),
    MenuEntrySpec("command", "redo"),
    MenuEntrySpec("separator"),
    MenuEntrySpec("command", "cut"),
    MenuEntrySpec("command", "copy"),
    MenuEntrySpec("command", "paste"),
    MenuEntrySpec("command", "select_all"),
    MenuEntrySpec("separator"),
    MenuEntrySpec("command", "toggle_collapsed"),
    MenuEntrySpec("command", "toggle_layer"),
    MenuEntrySpec("command", "next_color"),
    MenuEntrySpec("separator"),
    *(MenuEntrySpec("command", action) for action in MARKDOWN_WRAPPER_ACTIONS),
    MenuEntrySpec("command", "link"),
    MenuEntrySpec("command", "image"),
    MenuEntrySpec("command", "clear_formatting"),
    MenuEntrySpec("separator"),
    MenuEntrySpec("command", "export_note"),
    MenuEntrySpec("command", "export_all_notes"),
    MenuEntrySpec("command", "restore_backup_copy"),
    MenuEntrySpec("separator"),
    MenuEntrySpec("command", "save"),
    MenuEntrySpec("command", "close_note"),
)

CONTROL_SHORTCUT_SPECS: tuple[ShortcutActionSpec, ...] = (
    ShortcutActionSpec(action="new_note", keysyms=("n",), keycodes=(78,)),
    ShortcutActionSpec(action="close_note", keysyms=("w",), keycodes=(87,)),
    ShortcutActionSpec(action="redo", keysyms=("z",), keycodes=(90,), shift=True),
    ShortcutActionSpec(action="undo", keysyms=("z",), keycodes=(90,), shift=False),
    ShortcutActionSpec(action="redo", keysyms=("y",), keycodes=(89,)),
    ShortcutActionSpec(action="save", keysyms=("s",), keycodes=(83,)),
    ShortcutActionSpec(action="import_file", keysyms=("o",), keycodes=(79,)),
    ShortcutActionSpec(action="cut", keysyms=("x",), keycodes=(88,), shift=False),
    ShortcutActionSpec(action="copy", keysyms=("c",), keycodes=(67,), shift=False),
    ShortcutActionSpec(action="paste", keysyms=("v",), keycodes=(86,)),
    ShortcutActionSpec(action="select_all", keysyms=("a",), keycodes=(65,)),
    *MARKDOWN_WRAPPER_SHORTCUT_SPECS,
    ShortcutActionSpec(action="image", keysyms=("i",), keycodes=(73,), shift=True),
    ShortcutActionSpec(action="link", keysyms=("k",), keycodes=(75,)),
    ShortcutActionSpec(action="clear_formatting", keysyms=("0", "kp_0"), keycodes=(48, 96)),
    ShortcutActionSpec(action="toggle_collapsed", keysyms=("m",), keycodes=(77,)),
    ShortcutActionSpec(action="toggle_layer", keysyms=("l",), keycodes=(76,)),
    ShortcutActionSpec(action="next_color", keysyms=("c",), keycodes=(67,), shift=True),
    ShortcutActionSpec(action="reopen_closed", keysyms=("t",), keycodes=(84,), shift=True),
)

SHIFT_STATE_MASK = 0x0001
CONTROL_STATE_MASK = 0x0004
ALT_STATE_MASK = 0x0008
MOD5_STATE_MASK = 0x0080
CONTROL_SHORTCUT_SUPPRESSED_MODIFIER_MASK = ALT_STATE_MASK | MOD5_STATE_MASK
TEXT_CONTROL_SHORTCUT_SPECS: tuple[ShortcutActionSpec, ...] = (
    ShortcutActionSpec(action="word_left", keysyms=("left", "kp_left"), keycodes=(37,), shift=False),
    ShortcutActionSpec(action="word_right", keysyms=("right", "kp_right"), keycodes=(39,), shift=False),
    ShortcutActionSpec(action="select_word_left", keysyms=("left", "kp_left"), keycodes=(37,), shift=True),
    ShortcutActionSpec(action="select_word_right", keysyms=("right", "kp_right"), keycodes=(39,), shift=True),
    ShortcutActionSpec(action="document_start", keysyms=("home", "kp_home"), keycodes=(36,), shift=False),
    ShortcutActionSpec(action="document_end", keysyms=("end", "kp_end"), keycodes=(35,), shift=False),
    ShortcutActionSpec(action="select_document_start", keysyms=("home", "kp_home"), keycodes=(36,), shift=True),
    ShortcutActionSpec(action="select_document_end", keysyms=("end", "kp_end"), keycodes=(35,), shift=True),
    ShortcutActionSpec(action="delete_word_forward", keysyms=("delete", "kp_delete"), keycodes=(46, 110), shift=False),
    ShortcutActionSpec(action="delete_word_backward", keysyms=("backspace",), keycodes=(8,), shift=False),
)

GLOBAL_CONTROL_ACTIONS: tuple[str, ...] = (
    "new_note",
    "save",
    "import_file",
    "reopen_closed",
)


user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
try:
    dwmapi = ctypes.windll.dwmapi
except Exception:
    dwmapi = None

if ctypes.sizeof(ctypes.c_void_p) == 8:
    _get_window_long = user32.GetWindowLongPtrW
    _set_window_long = user32.SetWindowLongPtrW
    _LONG_PTR = ctypes.c_longlong
    _WPARAM = ctypes.c_ulonglong
    _LPARAM = ctypes.c_longlong
else:
    _get_window_long = user32.GetWindowLongW
    _set_window_long = user32.SetWindowLongW
    _LONG_PTR = ctypes.c_long
    _WPARAM = ctypes.c_uint
    _LPARAM = ctypes.c_long


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

_get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
_get_window_long.restype = _LONG_PTR
_set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
_set_window_long.restype = _LONG_PTR

user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, _WPARAM, _LPARAM]
user32.CallWindowProcW.restype = _LONG_PTR
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.WindowFromPoint.argtypes = [POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetClassNameW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetAncestor.restype = wintypes.HWND
shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
shell32.DragAcceptFiles.restype = None
shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
shell32.DragQueryFileW.restype = wintypes.UINT
shell32.DragQueryPoint.argtypes = [wintypes.HANDLE, ctypes.POINTER(POINT)]
shell32.DragQueryPoint.restype = wintypes.BOOL
shell32.DragFinish.argtypes = [wintypes.HANDLE]
shell32.DragFinish.restype = None
if dwmapi is not None:
    dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

GWL_STYLE = -16
GWL_EXSTYLE = -20
GWL_WNDPROC = -4
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
HWND_TOP = 0
HWND_BOTTOM = 1

SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SW_SHOWNA = 8
SW_RESTORE = 9

WM_SIZE = 0x0005
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_SYSCOMMAND = 0x0112
WM_DROPFILES = 0x0233
SIZE_MINIMIZED = 1
SC_MINIMIZE = 0xF020

DWMWA_EXCLUDED_FROM_PEEK = 12
DWMWA_CLOAK = 13
DWMWA_CLOAKED = 14
DWM_CLOAKED_APP = 0x0000001
DWM_CLOAKED_SHELL = 0x0000002
DWM_CLOAKED_INHERITED = 0x0000004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
GA_ROOT = 2

DESKTOP_SHELL_CLASSES = {"WorkerW", "Progman", "SHELLDLL_DefView", "SysListView32"}

WNDPROC = ctypes.WINFUNCTYPE(_LONG_PTR, wintypes.HWND, wintypes.UINT, _WPARAM, _LPARAM)
WINDOWS_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
DETAILS_OPEN_RE = re.compile(r"^[ \t]*<details(?P<attrs>[^>]*)>", re.IGNORECASE | re.MULTILINE)
DETAILS_CLOSE_RE = re.compile(r"^[ \t]*</details\s*>[ \t]*(?:\r?\n)?", re.IGNORECASE | re.MULTILINE)
DETAILS_SUMMARY_RE = re.compile(
    r"^\s*<summary(?P<attrs>[^>]*)>(?P<summary>.*?)</summary\s*>[ \t]*(?:\r?\n)?",
    re.IGNORECASE | re.DOTALL,
)
DETAILS_OPEN_ATTR_RE = re.compile(
    r"(?:^|\s)open(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?(?=\s|$)",
    re.IGNORECASE,
)
MARKDOWN_FEATURE_NODE_TYPES = {
    "block_code",
    "block_html",
    "block_quote",
    "codespan",
    "emphasis",
    "heading",
    "image",
    "inline_html",
    "link",
    "list",
    "strikethrough",
    "strong",
    "table",
    "thematic_break",
}

if mistune is not None:
    try:
        MARKDOWN_AST_PARSER = mistune.create_markdown(
            renderer="ast",
            plugins=["table", "strikethrough", "url"],
        )
    except Exception:
        MARKDOWN_AST_PARSER = None
else:
    MARKDOWN_AST_PARSER = None

if Image is not None:
    RESAMPLE_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
else:
    RESAMPLE_LANCZOS = None


def get_virtual_screen_bounds() -> ScreenBounds:
    return ScreenBounds(
        x=user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        y=user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        width=user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        height=user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


def clamp_to_bounds(x: int, y: int, width: int, height: int, bounds: ScreenBounds) -> tuple[int, int]:
    max_x = bounds.x + max(0, bounds.width - width)
    max_y = bounds.y + max(0, bounds.height - height)
    return max(bounds.x, min(x, max_x)), max(bounds.y, min(y, max_y))


class HtmlPlainTextExtractor(HTMLParser):
    BLOCK_TAGS = {
        "article",
        "aside",
        "blockquote",
        "br",
        "details",
        "div",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tr",
        "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def _append_break(self) -> None:
        if not self.parts:
            return
        if self.parts[-1].endswith("\n"):
            return
        self.parts.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        attrs_dict = {key.lower(): value for key, value in attrs}
        if lower_tag in self.BLOCK_TAGS:
            self._append_break()
        if lower_tag == "img":
            alt_text = (attrs_dict.get("alt") or attrs_dict.get("src") or "").strip()
            if alt_text:
                self.parts.append(alt_text)
        elif lower_tag in {"td", "th"} and self.parts and not self.parts[-1].endswith(("\n", "\t")):
            self.parts.append("\t")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self.BLOCK_TAGS:
            self._append_break()

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def _html_fragment_to_text(fragment: str) -> str:
    if not fragment:
        return ""
    parser = HtmlPlainTextExtractor()
    try:
        parser.feed(fragment)
        parser.close()
        return parser.text()
    except Exception:
        return fragment


class HtmlPreviewRenderer(HTMLParser):
    BLOCK_TAGS = HtmlPlainTextExtractor.BLOCK_TAGS - {"br", "td", "th"}

    def __init__(self, note) -> None:
        super().__init__(convert_charrefs=True)
        self.note = note
        self.wrapper_depths = {spec.name: 0 for spec in MARKDOWN_WRAPPERS}
        self.link_stack: list[str | None] = []
        self.current_link_tag: str | None = None
        self.inserted = False
        self.last_inserted_char: str | None = None
        self.pending_block_break = False

    @staticmethod
    def _attrs_dict(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {str(key).lower(): str(value or "") for key, value in attrs}

    def _current_tags(self) -> tuple[str, ...]:
        return self.note._inline_preview_tags(
            bold=self.wrapper_depths.get("bold", 0) > 0,
            italic=self.wrapper_depths.get("italic", 0) > 0,
            underline=self.wrapper_depths.get("underline", 0) > 0,
            strike=self.wrapper_depths.get("strikethrough", 0) > 0,
            link_tag=self.current_link_tag,
        )

    def _insert_text(self, value: str) -> None:
        if not value:
            return
        if self.pending_block_break:
            if not value.strip():
                return
            self._insert_block_break()
        self.note._preview_insert_text(value, self._current_tags())
        self.inserted = True
        self.last_inserted_char = value[-1]

    def _insert_break(self) -> None:
        self.note._preview_insert_text("\n")
        self.inserted = True
        self.last_inserted_char = "\n"
        self.pending_block_break = False

    def _insert_block_break(self) -> None:
        self.pending_block_break = False
        if self.inserted and self.last_inserted_char != "\n":
            self._insert_break()

    def _queue_block_break(self) -> None:
        if self.inserted:
            self.pending_block_break = True

    def _mark_visual_inserted(self) -> None:
        self.inserted = True
        self.last_inserted_char = "\uFFFC"
        self.pending_block_break = False

    def _start_wrapper(self, tag: str) -> bool:
        wrapper_spec = MARKDOWN_WRAPPERS_BY_HTML_OPEN_TAG.get(tag)
        if wrapper_spec is None:
            return False
        self.wrapper_depths[wrapper_spec.name] = self.wrapper_depths.get(wrapper_spec.name, 0) + 1
        return True

    def _end_wrapper(self, tag: str) -> bool:
        wrapper_spec = MARKDOWN_WRAPPERS_BY_HTML_CLOSE_TAG.get(tag)
        if wrapper_spec is None:
            return False
        self.wrapper_depths[wrapper_spec.name] = max(0, self.wrapper_depths.get(wrapper_spec.name, 0) - 1)
        return True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        attrs_dict = self._attrs_dict(attrs)
        if lower_tag in self.BLOCK_TAGS:
            self._insert_block_break()
        if lower_tag == "br":
            self._insert_break()
            return
        if lower_tag == "img":
            source = attrs_dict.get("src", "")
            alt_text = attrs_dict.get("alt", "")
            if source and self.note._insert_markdown_image(source, alt_text):
                self._mark_visual_inserted()
            else:
                self._insert_text(f"[Image: {alt_text or source or 'image'}]")
            return
        if lower_tag in {"td", "th"} and self.inserted and self.last_inserted_char not in {None, "\n", "\t"}:
            self._insert_text("\t")
            return
        if self._start_wrapper(lower_tag):
            return
        if lower_tag == "a":
            self.link_stack.append(self.current_link_tag)
            href = attrs_dict.get("href", "")
            title = attrs_dict.get("title", "")
            self.current_link_tag = self.note._create_preview_link_tag(href, title=title) if href else self.current_link_tag

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag == "br":
            self._insert_break()
            return
        if lower_tag == "img":
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if self._end_wrapper(lower_tag):
            return
        if lower_tag == "a" and self.link_stack:
            self.current_link_tag = self.link_stack.pop()
            return
        if lower_tag in self.BLOCK_TAGS:
            self._queue_block_break()

    def handle_data(self, data: str) -> None:
        self._insert_text(data)


def _markdown_children(node: dict[str, object]) -> list[dict[str, object]]:
    children = node.get("children")
    if isinstance(children, list):
        return [child for child in children if isinstance(child, dict)]
    return []


def _markdown_attrs(node: dict[str, object]) -> dict[str, object]:
    attrs = node.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _markdown_table_rows(node: dict[str, object]) -> tuple[list[list[str]], bool]:
    rows: list[list[str]] = []
    has_header = False
    cell_rows, has_header = _markdown_table_cell_rows(node)
    for row in cell_rows:
        rows.append([_markdown_inline_plain_text(_markdown_children(cell)).strip() for cell in row])
    return rows, has_header


def _markdown_table_cell_rows(node: dict[str, object]) -> tuple[list[list[dict[str, object]]], bool]:
    rows: list[list[dict[str, object]]] = []
    has_header = False
    for section in _markdown_children(node):
        section_type = str(section.get("type", ""))
        if section_type == "table_head":
            has_header = True
            rows.append(_markdown_children(section))
            continue
        for row in _markdown_children(section):
            if str(row.get("type", "")) != "table_row":
                continue
            rows.append(_markdown_children(row))
    return rows, has_header


def _normalize_markdown_table_rows(rows: list[list[str]]) -> tuple[list[list[str]], int]:
    if not rows:
        return [], 0
    column_count = max(len(row) for row in rows)
    normalized_rows = [row + [""] * (column_count - len(row)) for row in rows]
    return normalized_rows, column_count


def _markdown_table_alignments(node: dict[str, object], column_count: int) -> list[str | None]:
    alignments: list[str | None] = [None] * max(0, column_count)
    cell_rows, _has_header = _markdown_table_cell_rows(node)
    for row in cell_rows:
        for index, cell in enumerate(row[:column_count]):
            if alignments[index] is not None:
                continue
            align = _markdown_attrs(cell).get("align")
            if align in {"left", "center", "right"}:
                alignments[index] = str(align)
    return alignments


def _format_markdown_table(node: dict[str, object]) -> str:
    rows, has_header = _markdown_table_rows(node)
    if not rows:
        return ""
    normalized_rows, column_count = _normalize_markdown_table_rows(rows)
    widths = [max(len(row[idx]) for row in normalized_rows) for idx in range(column_count)]
    alignments = _markdown_table_alignments(node, column_count)

    def aligned_cell(value: str, width: int, alignment: str | None) -> str:
        if alignment == "right":
            return value.rjust(width)
        if alignment == "center":
            return value.center(width)
        return value.ljust(width)

    def render_row(row: list[str]) -> str:
        return " | ".join(aligned_cell(value, widths[idx], alignments[idx]) for idx, value in enumerate(row))

    lines: list[str] = []
    if has_header:
        lines.append(render_row(normalized_rows[0]))
        lines.append("-+-".join("-" * width for width in widths))
        body_rows = normalized_rows[1:]
    else:
        body_rows = normalized_rows
    for row in body_rows:
        lines.append(render_row(row))
    return "\n".join(lines)


def _format_markdown_table_compact(node: dict[str, object]) -> str:
    rows, has_header = _markdown_table_rows(node)
    if not rows:
        return ""
    normalized_rows, column_count = _normalize_markdown_table_rows(rows)
    if column_count <= 0:
        return ""
    if has_header:
        headers = [value if value else f"Column {index + 1}" for index, value in enumerate(normalized_rows[0])]
        body_rows = normalized_rows[1:]
        if not body_rows:
            return " | ".join(header for header in headers if header)
        lines: list[str] = []
        multi_row = len(body_rows) > 1
        for row_index, row in enumerate(body_rows, start=1):
            if multi_row:
                lines.append(f"{row_index}.")
            for col_index, value in enumerate(row):
                entry = f"{headers[col_index]}: {value}" if value else f"{headers[col_index]}:"
                lines.append(f"  {entry}" if multi_row else entry)
            if row_index < len(body_rows):
                lines.append("")
        return "\n".join(lines)

    lines: list[str] = []
    for row in normalized_rows:
        values = [value for value in row if value]
        if not values:
            continue
        lines.append(f"• {values[0]}")
        for value in values[1:]:
            lines.append(f"  {value}")
    return "\n".join(lines)


def _markdown_table_has_rich_inline_cells(node: dict[str, object]) -> bool:
    cell_rows, _has_header = _markdown_table_cell_rows(node)
    for row in cell_rows:
        for cell in row:
            for child in _markdown_children(cell):
                if str(child.get("type", "")) != "text":
                    return True
    return False


def _markdown_inline_plain_text(nodes: list[dict[str, object]]) -> str:
    return "".join(_markdown_node_plain_text(node, list_depth=0) for node in nodes)


def _extract_task_marker_from_inline_nodes(nodes: list[dict[str, object]]) -> tuple[str | None, list[dict[str, object]]]:
    leading_text = ""
    for node in nodes:
        if str(node.get("type", "")) != "text":
            break
        leading_text += str(node.get("raw", ""))
        if len(leading_text) >= 8:
            break
    task_match = MARKDOWN_TASK_MARKER_PREFIX_RE.match(leading_text)
    if task_match is None:
        return None, nodes
    symbol, _body = split_markdown_task_marker(leading_text)
    if symbol is None:
        return None, nodes
    remaining_to_strip = task_match.end()
    remaining_nodes: list[dict[str, object]] = []
    for node in nodes:
        if remaining_to_strip > 0 and str(node.get("type", "")) == "text":
            raw_text = str(node.get("raw", ""))
            if remaining_to_strip >= len(raw_text):
                remaining_to_strip -= len(raw_text)
                continue
            updated_node = dict(node)
            updated_node["raw"] = raw_text[remaining_to_strip:]
            remaining_to_strip = 0
            remaining_nodes.append(updated_node)
            continue
        remaining_nodes.append(node)
    return symbol, remaining_nodes


def _markdown_node_plain_text(node: dict[str, object], *, list_depth: int) -> str:
    node_type = str(node.get("type", ""))
    if node_type == "text":
        return html_unescape(str(node.get("raw", "")))
    if node_type == "codespan":
        return str(node.get("raw", ""))
    if node_type in {"blank_line", "linebreak", "softbreak", "thematic_break"}:
        return "\n"
    if node_type in {"emphasis", "link", "paragraph", "block_text", "heading", "strikethrough", "strong", "table_cell"}:
        suffix = "\n" if node_type in {"paragraph", "heading"} else ""
        return _markdown_inline_plain_text(_markdown_children(node)) + suffix
    if node_type == "image":
        alt_text = _markdown_inline_plain_text(_markdown_children(node)).strip()
        if alt_text:
            return alt_text
        source = str(_markdown_attrs(node).get("url", "")).strip()
        return Path(source).name if source else ""
    if node_type == "list":
        ordered = bool(_markdown_attrs(node).get("ordered", False))
        lines: list[str] = []
        for index, item in enumerate(_markdown_children(node), start=1):
            content = _markdown_node_plain_text(item, list_depth=list_depth + 1).strip()
            if content:
                task_symbol, task_body = split_markdown_task_marker(content)
                if ordered:
                    prefix = f"{index}. "
                    if task_symbol is not None:
                        content = f"{task_symbol} {task_body}".rstrip()
                else:
                    prefix = f"{task_symbol} " if task_symbol is not None else "• "
                    content = task_body if task_symbol is not None else content
                lines.append(("  " * list_depth) + prefix + content)
        return ("\n".join(lines) + "\n") if lines else ""
    if node_type == "list_item":
        return "".join(_markdown_node_plain_text(child, list_depth=list_depth) for child in _markdown_children(node))
    if node_type == "block_quote":
        return "".join(_markdown_node_plain_text(child, list_depth=list_depth) for child in _markdown_children(node))
    if node_type == "block_code":
        code_text = str(node.get("raw", "")).rstrip("\n")
        return f"{code_text}\n" if code_text else ""
    if node_type == "table":
        table_text = _format_markdown_table(node)
        return f"{table_text}\n" if table_text else ""
    if node_type in {"block_html", "inline_html"}:
        return _html_fragment_to_text(str(node.get("raw", "")))
    return "".join(_markdown_node_plain_text(child, list_depth=list_depth) for child in _markdown_children(node))


def _markdown_uses_markup(nodes: list[dict[str, object]]) -> bool:
    for node in nodes:
        node_type = str(node.get("type", ""))
        if node_type in MARKDOWN_FEATURE_NODE_TYPES:
            return True
        if _markdown_uses_markup(_markdown_children(node)):
            return True
    return False


def analyze_markdown_text(text_value: str) -> MarkdownAnalysis:
    text_value = str(text_value or "")
    if MARKDOWN_AST_PARSER is None or not text_value:
        return MarkdownAnalysis(ast=[], plain_text=text_value, uses_markdown=False)
    try:
        ast = MARKDOWN_AST_PARSER(text_value)
    except Exception:
        return MarkdownAnalysis(ast=[], plain_text=text_value, uses_markdown=False)
    ast_nodes = ast if isinstance(ast, list) else []
    plain_text = "".join(_markdown_node_plain_text(node, list_depth=0) for node in ast_nodes)
    return MarkdownAnalysis(
        ast=ast_nodes,
        plain_text=plain_text.strip("\n"),
        uses_markdown=_markdown_uses_markup(ast_nodes),
    )


def split_markdown_ordered_block_runs(text_value: str) -> list[str]:
    text_value = str(text_value or "")
    if not text_value:
        return []
    blocks: list[str] = []
    current: list[str] = []
    current_is_list = False

    def flush_current() -> None:
        nonlocal current, current_is_list
        if current:
            blocks.append("".join(current))
        current = []
        current_is_list = False

    for line in text_value.splitlines(keepends=True):
        line_body = line.rstrip("\r\n")
        is_blank = not line_body.strip()
        is_top_level_list_item = TOP_LEVEL_MARKDOWN_LIST_ITEM_RE.match(line_body) is not None
        if not current:
            current.append(line)
            current_is_list = is_top_level_list_item
            if is_blank:
                flush_current()
            continue
        if is_blank:
            current.append(line)
            flush_current()
            continue
        if current_is_list:
            current.append(line)
            continue
        if is_top_level_list_item:
            flush_current()
            current.append(line)
            current_is_list = True
            continue
        current.append(line)
    flush_current()
    return [block for block in blocks if block]


def markdown_source_trailing_blank_line_count(text_value: str) -> int:
    count = 0
    for line in reversed(str(text_value or "").splitlines(keepends=True)):
        if line.rstrip("\r\n").strip():
            break
        count += 1
    return count


def consume_one_leading_markdown_gap(text_value: str) -> str:
    text_value = str(text_value or "")
    first_line_break = re.match(r"^(?:\r\n|\r|\n)", text_value)
    if first_line_break is None:
        return text_value
    cursor = first_line_break.end()
    second_line_break = re.match(r"[ \t]*(?:\r\n|\r|\n)", text_value[cursor:])
    if second_line_break is not None:
        cursor += second_line_break.end()
    return text_value[cursor:]


def markdown_preview_projection_blocks(text_value: str) -> list[MarkdownPreviewBlock]:
    projection_blocks: list[MarkdownPreviewBlock] = []
    pending_blank_lines = 0
    previous_trailing_blank_lines = 0
    for block_text in split_markdown_ordered_block_runs(text_value):
        if not block_text.strip():
            pending_blank_lines += markdown_source_trailing_blank_line_count(block_text)
            continue
        projection_blocks.append(
            MarkdownPreviewBlock(
                text=block_text,
                leading_blank_lines=pending_blank_lines,
                compact_before_list=previous_trailing_blank_lines <= 0,
            )
        )
        pending_blank_lines = 0
        previous_trailing_blank_lines = markdown_source_trailing_blank_line_count(block_text)
    return projection_blocks


def _details_summary_text(summary_source: str) -> str:
    summary_source = str(summary_source or "").strip()
    if not summary_source:
        return "Details"
    plain_text = analyze_markdown_text(summary_source).plain_text.strip()
    if not plain_text:
        plain_text = _html_fragment_to_text(summary_source).strip()
    normalized = re.sub(r"\s+", " ", plain_text).strip()
    return normalized or "Details"


def split_markdown_preview_segments(text_value: str) -> list[MarkdownPreviewSegment]:
    text_value = str(text_value or "")
    if not text_value:
        return []

    segments: list[MarkdownPreviewSegment] = []
    cursor = 0
    found_details = False
    while True:
        open_match = DETAILS_OPEN_RE.search(text_value, cursor)
        if open_match is None:
            break

        scan_cursor = open_match.end()
        depth = 1
        close_match = None
        while depth > 0:
            next_open = DETAILS_OPEN_RE.search(text_value, scan_cursor)
            next_close = DETAILS_CLOSE_RE.search(text_value, scan_cursor)
            if next_close is None:
                close_match = None
                break
            if next_open is not None and next_open.start() < next_close.start():
                depth += 1
                scan_cursor = next_open.end()
                continue
            depth -= 1
            close_match = next_close
            scan_cursor = next_close.end()

        if close_match is None:
            break

        found_details = True
        if open_match.start() > cursor:
            segments.append(MarkdownPreviewSegment(kind="markdown", text=text_value[cursor:open_match.start()]))

        inner_text = text_value[open_match.end():close_match.start()]
        summary_match = DETAILS_SUMMARY_RE.match(inner_text)
        summary_source = summary_match.group("summary") if summary_match is not None else ""
        body_text = inner_text[summary_match.end():] if summary_match is not None else inner_text
        body_text = body_text.lstrip("\r\n")
        segments.append(
            MarkdownPreviewSegment(
                kind="details",
                summary_text=_details_summary_text(summary_source),
                body_text=body_text,
                default_open=bool(DETAILS_OPEN_ATTR_RE.search(open_match.group("attrs") or "")),
            )
        )
        cursor = close_match.end()

    if cursor < len(text_value):
        segments.append(MarkdownPreviewSegment(kind="markdown", text=text_value[cursor:]))

    if not found_details:
        return [MarkdownPreviewSegment(kind="markdown", text=text_value)]
    return [segment for segment in segments if segment.kind != "markdown" or segment.text]


def collect_markdown_details_signatures(
    text_value: str,
    *,
    path_prefix: str = "",
    summary_path: tuple[str, ...] = (),
) -> list[tuple[str, tuple[str, ...]]]:
    descriptors: list[tuple[str, tuple[str, ...]]] = []
    details_index = 0
    for segment in split_markdown_preview_segments(text_value):
        if segment.kind != "details":
            continue
        section_key = f"{path_prefix}{details_index}"
        details_index += 1
        current_summary_path = summary_path + (segment.summary_text,)
        descriptors.append((section_key, current_summary_path))
        descriptors.extend(
            collect_markdown_details_signatures(
                segment.body_text,
                path_prefix=f"{section_key}.",
                summary_path=current_summary_path,
            )
        )
    return descriptors


def transfer_markdown_details_state(
    old_text: str,
    new_text: str,
    expanded_state: dict[str, bool],
) -> dict[str, bool]:
    if not expanded_state:
        return {}
    old_descriptors = collect_markdown_details_signatures(old_text)
    if not old_descriptors:
        return {}
    old_states_by_signature: dict[tuple[tuple[str, ...], int], bool] = {}
    old_occurrences: dict[tuple[str, ...], int] = {}
    for section_key, summary_path in old_descriptors:
        if section_key not in expanded_state:
            continue
        occurrence = old_occurrences.get(summary_path, 0) + 1
        old_occurrences[summary_path] = occurrence
        old_states_by_signature[(summary_path, occurrence)] = bool(expanded_state[section_key])
    if not old_states_by_signature:
        return {}
    transferred_state: dict[str, bool] = {}
    new_occurrences: dict[tuple[str, ...], int] = {}
    for section_key, summary_path in collect_markdown_details_signatures(new_text):
        occurrence = new_occurrences.get(summary_path, 0) + 1
        new_occurrences[summary_path] = occurrence
        signature = (summary_path, occurrence)
        if signature in old_states_by_signature:
            transferred_state[section_key] = old_states_by_signature[signature]
    return transferred_state


def first_non_empty_preview_line(text_value: str) -> str:
    preview_source = analyze_markdown_text(text_value).plain_text or str(text_value or "")
    for raw_line in preview_source.splitlines():
        line = raw_line.replace("\t", " ").strip()
        if line:
            return line
    return ""


def closed_note_state_from_archive_item(archived: object) -> PersistedNoteState | None:
    """Parse an archived note without migrating or otherwise mutating its record."""
    archived_state, _changed = deserialize_note_payload_item(copy.deepcopy(archived))
    return archived_state


def closed_note_archive_match(
    closed_notes: object,
    note_id: int,
) -> tuple[dict[str, object], PersistedNoteState] | None:
    if not isinstance(closed_notes, list):
        return None
    for archived in reversed(closed_notes):
        archived_state = closed_note_state_from_archive_item(archived)
        if archived_state is None or archived_state.note_id != note_id:
            continue
        if isinstance(archived, dict):
            return archived, archived_state
    return None


def closed_note_bin_entries(closed_notes: object) -> tuple[ClosedNoteBinEntry, ...]:
    if not isinstance(closed_notes, list):
        return ()
    entries: list[ClosedNoteBinEntry] = []
    for archived in reversed(closed_notes):
        archived_state = closed_note_state_from_archive_item(archived)
        if archived_state is None or archived_state.note_id is None:
            continue
        label = " ".join(first_non_empty_preview_line(archived_state.text).split())
        if not label:
            label = BIN_EMPTY_NOTE_LABEL
        if len(label) > BIN_NOTE_LABEL_MAX_CHARS:
            label = f"{label[: BIN_NOTE_LABEL_MAX_CHARS - 3].rstrip()}..."
        entries.append(ClosedNoteBinEntry(note_id=archived_state.note_id, label=label))
    return tuple(entries)


def resolve_markdown_asset_source(base_dir: Path, raw_source: str) -> str | Path | None:
    source = str(raw_source or "").strip()
    if not source:
        return None
    if source.startswith("data:"):
        return source
    if WINDOWS_DRIVE_PATH_RE.match(source) or source.startswith("\\\\"):
        return Path(unquote(source))
    parsed = urlparse(source)
    if parsed.scheme in {"http", "https"}:
        return source
    if parsed.scheme in MARKDOWN_LINK_SOURCE_SCHEMES and parsed.scheme != "file":
        return source
    if parsed.scheme == "file":
        network_prefix = f"//{parsed.netloc}" if parsed.netloc else ""
        return Path(url2pathname(f"{network_prefix}{parsed.path}"))
    return (base_dir / Path(unquote(source))).resolve()


def resolve_markdown_link_target(base_dir: Path, raw_target: str) -> str | Path | None:
    target = str(raw_target or "").strip()
    if not target:
        return None
    if WINDOWS_DRIVE_PATH_RE.match(target) or target.startswith("\\\\"):
        return Path(unquote(target))
    parsed = urlparse(target)
    if parsed.scheme == "file":
        network_prefix = f"//{parsed.netloc}" if parsed.netloc else ""
        return Path(url2pathname(f"{network_prefix}{parsed.path}"))
    if parsed.scheme:
        return target
    local_candidate = (base_dir / Path(unquote(target))).resolve()
    try:
        if local_candidate.exists():
            return local_candidate
    except OSError:
        pass
    return target


def is_probable_markdown_link_source(raw_source: str) -> bool:
    source = str(raw_source or "").strip()
    if not source or _text_has_line_breaks(source):
        return False
    if source.lower().startswith("data:"):
        return False
    if WINDOWS_DRIVE_PATH_RE.match(source) or source.startswith("\\\\"):
        return True
    parsed = urlparse(source)
    return parsed.scheme in MARKDOWN_LINK_SOURCE_SCHEMES


def is_probable_markdown_image_source(raw_source: str) -> bool:
    source = str(raw_source or "").strip()
    if not source or _text_has_line_breaks(source):
        return False
    if source.lower().startswith("data:image/"):
        return True
    if WINDOWS_DRIVE_PATH_RE.match(source) or source.startswith("\\\\"):
        candidate_path = source
    else:
        parsed = urlparse(source)
        if parsed.scheme not in MARKDOWN_IMAGE_SOURCE_SCHEMES:
            return False
        candidate_path = unquote(parsed.path or "")
    return Path(candidate_path).suffix.lower() in MARKDOWN_IMAGE_SOURCE_SUFFIXES


def normalize_markdown_clipboard_source(base_dir: Path, raw_source: str) -> str | None:
    resolved_source = resolve_markdown_asset_source(base_dir, raw_source)
    if resolved_source is None:
        return None
    if isinstance(resolved_source, Path):
        if str(resolved_source).startswith("\\\\"):
            try:
                return resolved_source.as_uri()
            except ValueError:
                pass
        return resolved_source.as_posix()
    return str(resolved_source)


MARKDOWN_DESTINATION_ESCAPE_TABLE = str.maketrans({
    "\\": "%5C",
    " ": "%20",
    "(": "%28",
    ")": "%29",
    "<": "%3C",
    ">": "%3E",
})


def escape_markdown_destination(destination: str) -> str:
    return str(destination or "").translate(MARKDOWN_DESTINATION_ESCAPE_TABLE)


def escape_markdown_label(label: str) -> str:
    return str(label or "").replace("\\", "\\\\").replace("]", "\\]")


def unescape_markdown_label(label: str) -> str:
    value = str(label or "")
    result: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            result.append(value[index + 1])
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


HTML_CLIPBOARD_TEXT_ESCAPE_TABLE = str.maketrans({
    "\\": "\\\\",
    "*": "\\*",
    "_": "\\_",
    "`": "\\`",
    "[": "\\[",
    "]": "\\]",
    "#": "\\#",
    "<": "\\<",
    ">": "\\>",
})


def escape_html_clipboard_text(value: str) -> str:
    return str(value or "").translate(HTML_CLIPBOARD_TEXT_ESCAPE_TABLE)


def extract_windows_clipboard_html_fragment(payload: bytes | str | None) -> str | None:
    if payload is None:
        return None
    if isinstance(payload, bytes):
        payload_bytes = payload.rstrip(b"\x00")
    else:
        payload_bytes = str(payload).encode("utf-8", errors="replace").rstrip(b"\x00")
    if not payload_bytes:
        return None

    header_text = payload_bytes[: min(len(payload_bytes), 4096)].decode("ascii", errors="ignore")
    start_match = re.search(r"StartFragment:(\d+)", header_text)
    end_match = re.search(r"EndFragment:(\d+)", header_text)
    if start_match is not None and end_match is not None:
        start = int(start_match.group(1))
        end = int(end_match.group(1))
        if 0 <= start < end <= len(payload_bytes):
            return payload_bytes[start:end].decode("utf-8", errors="replace")

    start_marker = b"<!--StartFragment-->"
    end_marker = b"<!--EndFragment-->"
    start_index = payload_bytes.find(start_marker)
    end_index = payload_bytes.find(end_marker)
    if start_index >= 0 and end_index > start_index:
        start_index += len(start_marker)
        return payload_bytes[start_index:end_index].decode("utf-8", errors="replace")
    try:
        return payload_bytes.decode("utf-8", errors="replace")
    except Exception:
        return None


def windows_clipboard_html_fragment() -> str | None:
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
    except Exception:
        return None

    opened = False
    handle = None
    pointer = None
    try:
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
        kernel32.GlobalSize.restype = ctypes.c_size_t
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        html_format = int(user32.RegisterClipboardFormatW("HTML Format"))
        if not html_format or not user32.IsClipboardFormatAvailable(html_format):
            return None
        if not user32.OpenClipboard(None):
            return None
        opened = True
        handle = user32.GetClipboardData(html_format)
        if not handle:
            return None
        size = int(kernel32.GlobalSize(handle))
        if size <= 0:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        return extract_windows_clipboard_html_fragment(ctypes.string_at(pointer, size))
    except Exception:
        return None
    finally:
        if pointer and handle:
            try:
                kernel32.GlobalUnlock(handle)
            except Exception:
                pass
        if opened:
            try:
                user32.CloseClipboard()
            except Exception:
                pass


class HtmlClipboardMarkdownConverter(HTMLParser):
    BLOCK_TAGS = {
        "article",
        "aside",
        "blockquote",
        "details",
        "div",
        "figcaption",
        "figure",
        "footer",
        "header",
        "p",
        "section",
        "summary",
        "table",
        "tr",
    }
    HEADING_TAGS = {f"h{level}": level for level in range(1, 7)}
    SKIP_TAGS = {"head", "script", "style"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.list_stack: list[dict[str, int | str]] = []
        self.link_stack: list[str | None] = []
        self.skip_depth = 0
        self.pre_depth = 0
        self.inline_code_depth = 0
        self.quote_depth = 0
        self.list_item_prefix_stack: list[tuple[str, int]] = []
        self.pending_container_boundary_blank = False

    def _last_char(self) -> str:
        for part in reversed(self.parts):
            if part:
                return part[-1]
        return ""

    def _quote_prefix(self) -> str:
        return "> " * max(0, self.quote_depth)

    def _line_prefix(self, *, include_list_continuation: bool) -> str:
        if include_list_continuation and self.list_item_prefix_stack:
            item_prefix, item_quote_depth = self.list_item_prefix_stack[-1]
            outer_quote_depth = min(max(0, self.quote_depth), max(0, item_quote_depth))
            inner_quote_depth = max(0, self.quote_depth - outer_quote_depth)
            return (
                "> " * outer_quote_depth
                + item_prefix
                + "> " * inner_quote_depth
            )
        return self._quote_prefix()

    def _consume_pending_container_boundary(self) -> None:
        if not self.pending_container_boundary_blank or self.list_stack:
            return
        self._ensure_blank_break()
        self.pending_container_boundary_blank = False

    def _ensure_block_start(self, *, blank: bool = False) -> None:
        if self.pending_container_boundary_blank and not self.list_stack:
            self._consume_pending_container_boundary()
        elif blank:
            self._ensure_blank_break()
        else:
            self._ensure_line_break()

    def _append_raw(
        self,
        value: str,
        *,
        include_list_continuation: bool = True,
    ) -> None:
        if value:
            if str(value).strip():
                self._consume_pending_container_boundary()
            for segment in value.splitlines(keepends=True):
                if segment and segment != "\n" and self._last_char() in {"", "\n"}:
                    self.parts.append(
                        self._line_prefix(include_list_continuation=include_list_continuation)
                    )
                self.parts.append(segment)

    def _append_text(self, value: str) -> None:
        value = str(value or "").replace("\xa0", " ")
        if not value:
            return
        if value.strip():
            self._consume_pending_container_boundary()
        if self.pre_depth or self.inline_code_depth:
            self._append_raw(value.replace("`", "\\`"))
            return
        value = re.sub(r"\s+", " ", value)
        if not value.strip():
            if self._last_char() not in {"", " ", "\n", "\t"}:
                self._append_raw(" ")
            return
        if self._last_char() in {"", "\n", "\t"}:
            value = value.lstrip(" ")
        elif self._last_char() == " ":
            value = value.lstrip(" ")
        self._append_raw(escape_html_clipboard_text(value))

    def _trim_trailing_spaces(self) -> None:
        while self.parts and self.parts[-1].endswith((" ", "\t")):
            trimmed = self.parts[-1].rstrip(" \t")
            if trimmed:
                self.parts[-1] = trimmed
                return
            self.parts.pop()

    def _ensure_line_break(self) -> None:
        self._trim_trailing_spaces()
        if self.parts and self._last_char() != "\n":
            self.parts.append("\n")

    def _ensure_blank_break(self) -> None:
        self._trim_trailing_spaces()
        if not self.parts:
            return
        text_value = "".join(self.parts)
        if text_value.endswith("\n\n"):
            return
        if text_value.endswith("\n"):
            self.parts.append("\n")
        else:
            self.parts.append("\n\n")

    @staticmethod
    def _attrs_dict(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {str(key).lower(): str(value or "") for key, value in attrs}

    @staticmethod
    def _format_pair(tag: str, *, closing: bool) -> str | None:
        wrapper = (
            MARKDOWN_WRAPPERS_BY_HTML_CLOSE_TAG.get(tag)
            if closing
            else MARKDOWN_WRAPPERS_BY_HTML_OPEN_TAG.get(tag)
        )
        if wrapper is None:
            return None
        prefix, suffix = wrapper.default_pair
        return suffix if closing else prefix

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if self.skip_depth:
            if lower_tag in self.SKIP_TAGS:
                self.skip_depth += 1
            return
        if lower_tag in self.SKIP_TAGS:
            self.skip_depth = 1
            return

        attrs_dict = self._attrs_dict(attrs)
        if lower_tag == "br":
            self._ensure_line_break()
            return
        if lower_tag == "hr":
            self._ensure_block_start(blank=True)
            self._append_raw("---")
            self._ensure_blank_break()
            return
        if lower_tag in {"ul", "ol"}:
            next_value = 1
            if lower_tag == "ol":
                try:
                    next_value = max(1, int(attrs_dict.get("start") or "1"))
                except ValueError:
                    next_value = 1
            self._ensure_block_start(blank=(lower_tag == "ol" and next_value != 1 and bool(self.parts)))
            if lower_tag == "ol":
                self.list_stack.append({"kind": "ol", "next": next_value})
            else:
                self.list_stack.append({"kind": "ul", "next": 1})
            return
        if lower_tag == "li":
            self._ensure_line_break()
            indent = "  " * max(0, len(self.list_stack) - 1)
            marker = "- "
            if self.list_stack and self.list_stack[-1].get("kind") == "ol":
                next_value = int(self.list_stack[-1].get("next") or 1)
                marker = f"{next_value}. "
                self.list_stack[-1]["next"] = next_value + 1
            item_prefix = " " * len(f"{indent}{marker}")
            self._append_raw(f"{indent}{marker}", include_list_continuation=False)
            self.list_item_prefix_stack.append((item_prefix, self.quote_depth))
            return
        if lower_tag in self.HEADING_TAGS:
            self._ensure_block_start(blank=True)
            self._append_raw(f"{'#' * self.HEADING_TAGS[lower_tag]} ")
            return
        if lower_tag == "blockquote":
            self._ensure_block_start()
            self.quote_depth += 1
            return
        if lower_tag == "pre":
            self._ensure_block_start(blank=True)
            self.pre_depth += 1
            self._append_raw("```\n")
            return
        if lower_tag == "code" and not self.pre_depth:
            self.inline_code_depth += 1
            self._append_raw("`")
            return
        if lower_tag in self.BLOCK_TAGS:
            self._ensure_block_start()
            return
        if lower_tag in {"td", "th"}:
            if self._last_char() not in {"", "\n", "\t"}:
                self._append_raw("\t")
            return
        if lower_tag == "a":
            href = attrs_dict.get("href", "").strip()
            self.link_stack.append(href or None)
            if href:
                self._append_raw("[")
            return
        if lower_tag == "img":
            source = attrs_dict.get("src", "").strip()
            if source:
                alt_text = attrs_dict.get("alt", "").strip() or Path(unquote(urlparse(source).path or "")).stem or "image"
                self._append_raw(f"![{escape_markdown_label(alt_text)}]({escape_markdown_destination(source)})")
            return
        marker = self._format_pair(lower_tag, closing=False)
        if marker is not None:
            self._append_raw(marker)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in {"br", "hr", "img"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if self.skip_depth:
            if lower_tag in self.SKIP_TAGS:
                self.skip_depth = max(0, self.skip_depth - 1)
            return
        marker = self._format_pair(lower_tag, closing=True)
        if marker is not None:
            self._append_raw(marker)
            return
        if lower_tag == "a":
            href = self.link_stack.pop() if self.link_stack else None
            if href:
                self._append_raw(f"]({escape_markdown_destination(href)})")
            return
        if lower_tag == "code" and self.inline_code_depth:
            self.inline_code_depth = max(0, self.inline_code_depth - 1)
            self._append_raw("`")
            return
        if lower_tag == "pre" and self.pre_depth:
            self.pre_depth = max(0, self.pre_depth - 1)
            self._ensure_line_break()
            self._append_raw("```")
            self._ensure_blank_break()
            return
        if lower_tag == "li":
            if self.list_item_prefix_stack:
                self.list_item_prefix_stack.pop()
            self._ensure_line_break()
            return
        if lower_tag in {"ul", "ol"}:
            if self.list_stack:
                self.list_stack.pop()
            self._ensure_line_break()
            if not self.list_stack and self.parts:
                self.pending_container_boundary_blank = True
            return
        if lower_tag in self.HEADING_TAGS:
            self._ensure_blank_break()
            return
        if lower_tag == "blockquote":
            self._ensure_line_break()
            self.quote_depth = max(0, self.quote_depth - 1)
            if self.parts:
                self.pending_container_boundary_blank = True
            return
        if lower_tag in self.BLOCK_TAGS:
            self._ensure_line_break()

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        self._append_text(data)

    def markdown(self) -> str:
        text_value = "".join(self.parts)
        text_value = re.sub(r"[ \t]+\n", "\n", text_value)
        text_value = re.sub(r"\n[ \t]+(?=\n)", "\n", text_value)
        text_value = re.sub(r"\n{3,}", "\n\n", text_value)
        return text_value.strip(" \t\r\n")


def html_clipboard_fragment_to_markdown(fragment: str) -> str:
    if not fragment:
        return ""
    parser = HtmlClipboardMarkdownConverter()
    try:
        parser.feed(str(fragment))
        parser.close()
        return parser.markdown()
    except Exception:
        return ""


def suggest_markdown_clipboard_inner(
    base_dir: Path,
    raw_source: str,
    *,
    image: bool,
    default_inner: str,
) -> str:
    source = str(raw_source or "").strip()
    if not source:
        return default_inner
    if source.lower().startswith("data:image/"):
        return default_inner
    resolved_source = resolve_markdown_asset_source(base_dir, source)
    if isinstance(resolved_source, Path):
        candidate = resolved_source.stem if image else resolved_source.name
    else:
        parsed = urlparse(source)
        parsed_path = Path(unquote(parsed.path or ""))
        if parsed_path.name:
            candidate = parsed_path.stem if image else parsed_path.name
        else:
            candidate = parsed.netloc
    candidate = str(candidate or "").strip()
    return candidate or default_inner


INVALID_ATTACHMENT_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_attachment_filename(original_name: str, *, default_name: str) -> str:
    filename = Path(str(original_name or "")).name.strip()
    filename = INVALID_ATTACHMENT_FILENAME_CHARS_RE.sub("_", filename)
    filename = filename.strip(" .")
    return filename or default_name


def unique_attachment_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    suffix = candidate.suffix
    stem = candidate.name[: -len(suffix)] if suffix else candidate.name
    for index in range(1, 1000):
        candidate = directory / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
    digest = hashlib.sha256(f"{filename}:{time.time_ns()}".encode("utf-8")).hexdigest()[:12]
    return directory / f"{stem}-{digest}{suffix}"


def attachment_path_for_content(
    directory: Path,
    *,
    filename: str,
    content_bytes: bytes,
) -> tuple[Path, bool]:
    # Content-aware attachment placement: if a file with the same name already
    # exists in the attachments folder AND its bytes match, reuse it instead of
    # writing a duplicate (`name-1.png`, `name-2.png`, ...). Identical pastes,
    # undo+re-paste cycles, and same-bitmap re-pastes converge on one file.
    # When a same-named file with DIFFERENT bytes is present, fall back to the
    # numbered-suffix unique-path policy so we never overwrite. Returns
    # (path, already_exists) — when already_exists is True the caller must NOT
    # rewrite the file.
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / filename
    if candidate.exists():
        try:
            if candidate.stat().st_size == len(content_bytes) and candidate.read_bytes() == content_bytes:
                return candidate, True
        except OSError:
            pass
        return unique_attachment_path(directory, filename), False
    return candidate, False


def markdown_source_for_local_path(base_dir: Path, path: Path) -> str:
    try:
        relative_path = path.resolve().relative_to(base_dir.resolve())
    except Exception:
        return path.as_posix()
    return relative_path.as_posix()


def resolve_safe_preview_image_path(base_dir: Path, raw_source: str) -> Path | None:
    source = str(raw_source or "").strip()
    if not source or source.startswith("\\\\") or source.lower().startswith("data:"):
        return None
    resolved_source = resolve_markdown_asset_source(base_dir, raw_source)
    if not isinstance(resolved_source, Path):
        return None
    try:
        base_resolved = base_dir.resolve()
        image_path = resolved_source.resolve()
        image_path.relative_to(base_resolved)
    except Exception:
        return None
    return image_path


def load_markdown_image_bytes(base_dir: Path, raw_source: str, cache: dict[str, bytes | None]) -> bytes | None:
    resolved_source = resolve_safe_preview_image_path(base_dir, raw_source)
    if resolved_source is None:
        return None
    cache_key = str(resolved_source)
    if cache_key in cache:
        return cache[cache_key]

    image_bytes: bytes | None = None
    try:
        if resolved_source.stat().st_size <= MAX_MARKDOWN_PREVIEW_IMAGE_BYTES:
            image_bytes = resolved_source.read_bytes()
    except Exception:
        image_bytes = None

    cache[cache_key] = image_bytes
    return image_bytes


FORMAT_HTML_NORMALIZATION_PATTERNS = (
    (
        re.compile(
            r"<(?:strong|b)><(?:em|i)><(?:u|ins)>(?P<inner>.*?)</(?:u|ins)></(?:em|i)></(?:strong|b)>",
            re.IGNORECASE | re.DOTALL,
        ),
        "***<u>",
        "</u>***",
    ),
    (
        re.compile(
            r"<(?:strong|b)><(?:u|ins)>(?P<inner>.*?)</(?:u|ins)></(?:strong|b)>",
            re.IGNORECASE | re.DOTALL,
        ),
        "**<u>",
        "</u>**",
    ),
    (
        re.compile(
            r"<(?:em|i)><(?:u|ins)>(?P<inner>.*?)</(?:u|ins)></(?:em|i)>",
            re.IGNORECASE | re.DOTALL,
        ),
        "*<u>",
        "</u>*",
    ),
    (
        re.compile(
            r"<(?:strong|b)><(?:em|i)>(?P<inner>.*?)</(?:em|i)></(?:strong|b)>",
            re.IGNORECASE | re.DOTALL,
        ),
        "***",
        "***",
    ),
    (
        re.compile(r"<(?:strong|b)>(?P<inner>.*?)</(?:strong|b)>", re.IGNORECASE | re.DOTALL),
        "**",
        "**",
    ),
    (
        re.compile(r"<(?:em|i)>(?P<inner>.*?)</(?:em|i)>", re.IGNORECASE | re.DOTALL),
        "*",
        "*",
    ),
)
FORMAT_MARKDOWN_NORMALIZATION_PATTERNS = (
    (
        re.compile(r"(?<!\*)\*\*\*<u>(?P<inner>.*?\n.*?)</u>(?<!\*)\*\*\*(?!\*)", re.DOTALL),
        "***<u>",
        "</u>***",
    ),
    (
        re.compile(r"(?<!\*)\*\*<u>(?P<inner>.*?\n.*?)</u>(?<!\*)\*\*(?!\*)", re.DOTALL),
        "**<u>",
        "</u>**",
    ),
    (
        re.compile(r"(?<!\*)\*<u>(?P<inner>.*?\n.*?)</u>(?<!\*)\*(?!\*)", re.DOTALL),
        "*<u>",
        "</u>*",
    ),
    (
        re.compile(r"(?<!\*)\*\*\*(?!\*)(?P<inner>.*?\n.*?)(?<!\*)\*\*\*(?!\*)", re.DOTALL),
        "***",
        "***",
    ),
    (
        re.compile(r"(?<!\*)\*\*(?!\*)(?P<inner>.*?\n.*?)(?<!\*)\*\*(?!\*)", re.DOTALL),
        "**",
        "**",
    ),
    (
        re.compile(r"(?<!\*)\*(?!\*)(?P<inner>.*?\n.*?)(?<!\*)\*(?!\*)", re.DOTALL),
        "*",
        "*",
    ),
)
MARKDOWN_INLINE_LABEL_PATTERN = r"(?:\\.|[^\]\\\r\n])*"
MARKDOWN_LINK_RE = re.compile(rf"^\[(?P<label>{MARKDOWN_INLINE_LABEL_PATTERN})\]\((?P<target>.*?)\)$", re.DOTALL)
MARKDOWN_IMAGE_RE = re.compile(rf"^!\[(?P<alt>{MARKDOWN_INLINE_LABEL_PATTERN})\]\((?P<source>.*?)\)$", re.DOTALL)
MARKDOWN_INLINE_DESTINATION_PATTERN = r"(?:[^()\r\n]|\([^()\r\n]*\))*"
MARKDOWN_INLINE_LINK_RE = re.compile(
    rf"(?<!\!)\[(?P<label>{MARKDOWN_INLINE_LABEL_PATTERN})\]\((?P<target>{MARKDOWN_INLINE_DESTINATION_PATTERN})\)"
)
MARKDOWN_INLINE_IMAGE_RE = re.compile(
    rf"!\[(?P<alt>{MARKDOWN_INLINE_LABEL_PATTERN})\]\((?P<source>{MARKDOWN_INLINE_DESTINATION_PATTERN})\)"
)
_BLOCK_RENDERERS = {
    "list": "_render_markdown_block_list",
    "heading": "_render_markdown_block_heading",
    "paragraph": "_render_markdown_block_paragraph",
    "block_text": "_render_markdown_block_paragraph",
    "block_quote": "_render_markdown_block_quote",
    "block_code": "_render_markdown_block_code",
    "table": "_render_markdown_block_table",
    "thematic_break": "_render_markdown_block_thematic_break",
    "block_html": "_render_markdown_block_html",
    "inline_html": "_render_markdown_block_html",
}


def _unescape_markdown_destination_for_path(destination: str) -> str:
    return unquote(
        str(destination or "")
        .replace(r"\)", ")")
        .replace(r"\(", "(")
        .replace(r"\ ", " ")
    )


def markdown_attachment_names_from_text(text_value: str) -> set[str]:
    attachment_names: set[str] = set()
    for pattern, group_name in (
        (MARKDOWN_INLINE_IMAGE_RE, "source"),
        (MARKDOWN_INLINE_LINK_RE, "target"),
    ):
        for match in pattern.finditer(str(text_value or "")):
            target = _unescape_markdown_destination_for_path(str(match.group(group_name) or ""))
            parsed = urlparse(target)
            if parsed.scheme or WINDOWS_DRIVE_PATH_RE.match(target) or target.startswith("\\\\"):
                continue
            path = Path(target)
            parts = path.parts
            if len(parts) >= 2 and parts[0].lower() == ATTACHMENTS_DIR_NAME.lower():
                attachment_names.add(parts[-1])
    return attachment_names


MARKDOWN_IMAGE_SOURCE_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".webp",
    ".svg",
    ".tif",
    ".tiff",
    ".ico",
    ".avif",
}
MARKDOWN_LINK_SOURCE_SCHEMES = {"http", "https", "file", "mailto", "tel", "ftp", "ftps"}
MARKDOWN_IMAGE_SOURCE_SCHEMES = {"http", "https", "file"}
MARKDOWN_TASK_MARKER_PREFIX_RE = re.compile(r"^\[(?: |x|X)\]\s*")
MARKDOWN_TASK_MARKER_RE = re.compile(r"^\[(?P<checked>[ xX])\]\s*(?P<body>.*)$", re.DOTALL)
MARKDOWN_TASK_LIST_CHECKBOX_RE = re.compile(
    r"(?m)^(?P<prefix>\s*(?:>\s*)*(?:[-*+]|\d+[.)])\s)\[(?P<checked>[ xX])\](?=\s)"
)
TOP_LEVEL_MARKDOWN_LIST_ITEM_RE = re.compile(r"^(?: {0,3})(?:[-*+]|\d+[.)])\s+")
MARKDOWN_UNORDERED_LIST_LINE_RE = re.compile(
    r"^(?P<prefix>\s*(?:>\s*)*)(?P<marker>[-*+])\s(?:(?P<task>\[(?: |x|X)\])\s)?(?P<body>.*)$"
)
MARKDOWN_ORDERED_LIST_LINE_RE = re.compile(
    r"^(?P<prefix>\s*(?:>\s*)*)(?P<number>\d+)(?P<delimiter>[.)])\s(?:(?P<task>\[(?: |x|X)\])\s)?(?P<body>.*)$"
)
MARKDOWN_FENCE_LINE_RE = re.compile(r"^(?: {0,3})(?P<fence>`{3,}|~{3,})")


def _markdown_wrapper_with_preserved_edge_whitespace(
    inner_text: str,
    prefix: str,
    suffix: str,
    *,
    content_transform=None,
) -> str:
    inner_text = str(inner_text or "")
    if not inner_text:
        return inner_text
    leading_len = len(inner_text) - len(inner_text.lstrip())
    trailing_len = len(inner_text) - len(inner_text.rstrip())
    core_end = len(inner_text) - trailing_len if trailing_len else len(inner_text)
    leading = inner_text[:leading_len]
    trailing = inner_text[core_end:]
    core = inner_text[leading_len:core_end]
    if not core:
        return inner_text
    if content_transform is not None:
        core = content_transform(core)
    return f"{leading}{prefix}{core}{suffix}{trailing}"


def _markdown_wrapper_inner_with_preserved_edge_whitespace(text_value: str, prefix: str, suffix: str) -> str | None:
    text_value = str(text_value or "")
    if not text_value:
        return None
    leading_len = len(text_value) - len(text_value.lstrip())
    trailing_len = len(text_value) - len(text_value.rstrip())
    core_end = len(text_value) - trailing_len if trailing_len else len(text_value)
    leading = text_value[:leading_len]
    trailing = text_value[core_end:]
    core = text_value[leading_len:core_end]
    if len(core) < len(prefix) + len(suffix):
        return None
    if not core.startswith(prefix) or not core.endswith(suffix):
        return None
    return f"{leading}{core[len(prefix):len(core) - len(suffix)]}{trailing}"


def _unwrap_markdown_link_or_image_inline(text_value: str) -> str | None:
    text_value = str(text_value or "")
    if not text_value:
        return None
    leading_len = len(text_value) - len(text_value.lstrip())
    trailing_len = len(text_value) - len(text_value.rstrip())
    core_end = len(text_value) - trailing_len if trailing_len else len(text_value)
    leading = text_value[:leading_len]
    trailing = text_value[core_end:]
    core = text_value[leading_len:core_end]
    image_match = MARKDOWN_IMAGE_RE.fullmatch(core)
    if image_match is not None:
        alt_text = unescape_markdown_label(str(image_match.group("alt") or ""))
        source = str(image_match.group("source") or "")
        replacement = alt_text if alt_text else source
        return f"{leading}{replacement}{trailing}"
    link_match = MARKDOWN_LINK_RE.fullmatch(core)
    if link_match is not None:
        return f"{leading}{unescape_markdown_label(str(link_match.group('label') or ''))}{trailing}"
    return None


def find_surrounding_markdown_link_or_image_range(
    text_value: str,
    start_offset: int,
    end_offset: int,
) -> tuple[int, int, str] | None:
    text_value = str(text_value or "")
    if start_offset < 0 or end_offset < start_offset or end_offset > len(text_value):
        return None
    for pattern, replacement_group, fallback_group in (
        (MARKDOWN_INLINE_IMAGE_RE, "alt", "source"),
        (MARKDOWN_INLINE_LINK_RE, "label", None),
    ):
        for match in pattern.finditer(text_value):
            match_start, match_end = match.span()
            if start_offset < match_start or end_offset > match_end:
                continue
            replacement = unescape_markdown_label(str(match.group(replacement_group) or ""))
            if not replacement and fallback_group is not None:
                replacement = str(match.group(fallback_group) or "")
            return match_start, match_end, replacement
    return None


def _selection_needs_linewise_markup(text_value: str) -> bool:
    text_value = str(text_value or "")
    if "\n" not in text_value and "\r" not in text_value:
        return False
    for line in text_value.splitlines():
        marker, _content = split_markdown_block_prefix(line.rstrip("\r\n"))
        if marker is not None:
            return True
    return False


def _text_has_line_breaks(text_value: str) -> bool:
    text_value = str(text_value or "")
    return "\n" in text_value or "\r" in text_value


def _normalize_html_inner_to_markdown(
    inner_text: str,
    prefix: str,
    suffix: str,
    *,
    content_transform=None,
) -> str:
    inner_text = str(inner_text or "")
    if "\n" not in inner_text and "\r" not in inner_text:
        return _markdown_wrapper_with_preserved_edge_whitespace(
            inner_text,
            prefix,
            suffix,
            content_transform=content_transform,
        )

    lines: list[str] = []
    for fragment in inner_text.splitlines(keepends=True):
        line_body = fragment.rstrip("\r\n")
        line_ending = fragment[len(line_body):]
        if not line_body.strip():
            lines.append(fragment)
            continue
        marker, content = split_markdown_block_prefix(line_body)
        if marker is not None and content.strip():
            wrapped_content = _markdown_wrapper_with_preserved_edge_whitespace(
                content,
                prefix,
                suffix,
                content_transform=content_transform,
            )
            lines.append(f"{marker}{wrapped_content}{line_ending}")
            continue
        lines.append(
            f"{_markdown_wrapper_with_preserved_edge_whitespace(line_body, prefix, suffix, content_transform=content_transform)}{line_ending}"
        )
    return "".join(lines)


def _unwrap_multiline_markup_text(text_value: str, prefix: str, suffix: str) -> str | None:
    text_value = str(text_value or "")
    if "\n" not in text_value and "\r" not in text_value:
        return _markdown_wrapper_inner_with_preserved_edge_whitespace(text_value, prefix, suffix)

    lines: list[str] = []
    unwrapped_any = False
    for fragment in text_value.splitlines(keepends=True):
        line_body = fragment.rstrip("\r\n")
        line_ending = fragment[len(line_body):]
        if not line_body.strip():
            lines.append(fragment)
            continue
        marker, content = split_markdown_block_prefix(line_body)
        if marker is not None and content.strip():
            unwrapped_content = _markdown_wrapper_inner_with_preserved_edge_whitespace(content, prefix, suffix)
            if unwrapped_content is None:
                return None
            lines.append(f"{marker}{unwrapped_content}{line_ending}")
            unwrapped_any = True
            continue
        unwrapped_line = _markdown_wrapper_inner_with_preserved_edge_whitespace(line_body, prefix, suffix)
        if unwrapped_line is None:
            return None
        lines.append(f"{unwrapped_line}{line_ending}")
        unwrapped_any = True
    return "".join(lines) if unwrapped_any else None


def _unwrap_multiline_link_or_image_text(text_value: str) -> str | None:
    text_value = str(text_value or "")
    if not _text_has_line_breaks(text_value):
        return _unwrap_markdown_link_or_image_inline(text_value)

    lines: list[str] = []
    unwrapped_any = False
    for fragment in text_value.splitlines(keepends=True):
        line_body = fragment.rstrip("\r\n")
        line_ending = fragment[len(line_body):]
        if not line_body.strip():
            lines.append(fragment)
            continue
        marker, content = split_markdown_block_prefix(line_body)
        if marker is not None and content.strip():
            unwrapped_content = _unwrap_markdown_link_or_image_inline(content)
            if unwrapped_content is None:
                return None
            lines.append(f"{marker}{unwrapped_content}{line_ending}")
            unwrapped_any = True
            continue
        unwrapped_line = _unwrap_markdown_link_or_image_inline(line_body)
        if unwrapped_line is None:
            return None
        lines.append(f"{unwrapped_line}{line_ending}")
        unwrapped_any = True
    return "".join(lines) if unwrapped_any else None


def _can_safely_normalize_html_markup_boundary(text_value: str, start: int, end: int) -> bool:
    before = text_value[start - 1] if start > 0 else ""
    after = text_value[end] if end < len(text_value) else ""
    unsafe_neighbors = "<>*_"
    if before and (before.isalnum() or before in unsafe_neighbors):
        return False
    if after and (after.isalnum() or after in unsafe_neighbors):
        return False
    return True


def markdown_list_continuation_for_line(line_text: str) -> tuple[str | None, str | None]:
    line_text = str(line_text or "")
    unordered_match = MARKDOWN_UNORDERED_LIST_LINE_RE.fullmatch(line_text)
    if unordered_match is not None:
        prefix = str(unordered_match.group("prefix") or "")
        marker = str(unordered_match.group("marker") or "-")
        task_marker = str(unordered_match.group("task") or "")
        body = str(unordered_match.group("body") or "")
        if not body.strip():
            return None, prefix if ">" in prefix else ""
        task_suffix = " [ ]" if task_marker else ""
        return f"\n{prefix}{marker}{task_suffix} ", None

    ordered_match = MARKDOWN_ORDERED_LIST_LINE_RE.fullmatch(line_text)
    if ordered_match is not None:
        prefix = str(ordered_match.group("prefix") or "")
        number = int(ordered_match.group("number") or "1")
        delimiter = str(ordered_match.group("delimiter") or ".")
        task_marker = str(ordered_match.group("task") or "")
        body = str(ordered_match.group("body") or "")
        if not body.strip():
            return None, prefix if ">" in prefix else ""
        task_suffix = " [ ]" if task_marker else ""
        return f"\n{prefix}{number + 1}{delimiter}{task_suffix} ", None

    return None, None


def match_markdown_list_line(line_text: str) -> re.Match[str] | None:
    line_text = str(line_text or "")
    unordered_match = MARKDOWN_UNORDERED_LIST_LINE_RE.fullmatch(line_text)
    if unordered_match is not None:
        return unordered_match
    return MARKDOWN_ORDERED_LIST_LINE_RE.fullmatch(line_text)


def split_markdown_task_marker(text_value: str) -> tuple[str | None, str]:
    text_value = str(text_value or "")
    match = MARKDOWN_TASK_MARKER_RE.match(text_value)
    if match is None:
        return None, text_value
    checked = str(match.group("checked") or " ").lower()
    symbol = TASK_CHECKED_SYMBOL if checked == "x" else TASK_UNCHECKED_SYMBOL
    body = str(match.group("body") or "")
    return symbol, body


def nth_markdown_task_marker_span(text_value: str, ordinal: int) -> tuple[int, int, bool] | None:
    text_value = str(text_value or "")
    target = max(0, int(ordinal))
    for index, match in enumerate(MARKDOWN_TASK_LIST_CHECKBOX_RE.finditer(text_value)):
        if index != target:
            continue
        checked_value = str(match.group("checked") or " ").lower()
        return match.start("checked"), match.end("checked"), checked_value == "x"
    return None


def toggle_nth_markdown_task_marker(text_value: str, ordinal: int) -> tuple[str, bool]:
    text_value = str(text_value or "")
    span = nth_markdown_task_marker_span(text_value, ordinal)
    if span is None:
        return text_value, False
    start_offset, end_offset, is_checked = span
    replacement = " " if is_checked else "x"
    return f"{text_value[:start_offset]}{replacement}{text_value[end_offset:]}", True


def split_markdown_block_prefix(line_text: str) -> tuple[str | None, str]:
    line_text = str(line_text or "")
    limit = len(line_text)
    cursor = 0
    while cursor < limit and line_text[cursor] in {" ", "\t"}:
        cursor += 1
    indent_end = cursor

    while cursor < limit and line_text[cursor] == ">":
        cursor += 1
        while cursor < limit and line_text[cursor] == " ":
            cursor += 1
    quote_end = cursor

    heading_match = re.match(r"#{1,6}\s+", line_text[cursor:])
    if heading_match is not None:
        cursor += heading_match.end()
        return line_text[:cursor], line_text[cursor:]

    list_match = re.match(r"(?:[-*+]|\d+[.)])\s+", line_text[cursor:])
    if list_match is not None:
        cursor += list_match.end()
        task_match = MARKDOWN_TASK_MARKER_PREFIX_RE.match(line_text[cursor:])
        if task_match is not None:
            cursor += task_match.end()
        return line_text[:cursor], line_text[cursor:]

    if quote_end > indent_end:
        return line_text[:quote_end], line_text[quote_end:]
    return None, line_text


def markdown_line_content_column(line_text: str) -> int:
    line_text = str(line_text or "")
    prefix, _content = split_markdown_block_prefix(line_text)
    if prefix is None:
        cursor = 0
        while cursor < len(line_text) and line_text[cursor] in {" ", "\t"}:
            cursor += 1
        return cursor
    return len(prefix)


def normalize_legacy_format_html_text(text_value: str) -> str:
    normalized = str(text_value or "")
    lowered = normalized.lower()
    if (
        not any(token in lowered for token in ("<strong", "<b>", "<em", "<i>", "<u>", "<ins>"))
        and "*" not in normalized
    ):
        return normalized

    changed = True
    while changed:
        changed = False
        for pattern, prefix, suffix in FORMAT_HTML_NORMALIZATION_PATTERNS + FORMAT_MARKDOWN_NORMALIZATION_PATTERNS:
            parts: list[str] = []
            cursor = 0
            local_change = False
            while True:
                match = pattern.search(normalized, cursor)
                if match is None:
                    break
                parts.append(normalized[cursor:match.start()])
                replacement = match.group(0)
                if _can_safely_normalize_html_markup_boundary(normalized, match.start(), match.end()):
                    candidate = _normalize_html_inner_to_markdown(match.group("inner"), prefix, suffix)
                    if candidate != replacement:
                        replacement = candidate
                        local_change = True
                parts.append(replacement)
                cursor = match.end()
            if local_change:
                parts.append(normalized[cursor:])
                normalized = "".join(parts)
                changed = True
                break
    return normalized


def legacy_tag_spans_to_markdown_text(text_value: str, tag_spans: dict[str, list[dict[str, int]]] | None) -> str:
    text_value = str(text_value or "")
    if not text_value or not isinstance(tag_spans, dict):
        return text_value

    states = [{"bold": False, "italic": False, "underline": False} for _ in text_value]
    tag_to_props = {
        "fmt_b": ("bold",),
        "fmt_i": ("italic",),
        "fmt_bi": ("bold", "italic"),
        "fmt_u": ("underline",),
    }

    for tag_name, spans in tag_spans.items():
        props = tag_to_props.get(str(tag_name))
        if props is None or not isinstance(spans, list):
            continue
        for span in spans:
            if not isinstance(span, dict):
                continue
            start = span.get("start")
            end = span.get("end")
            if not isinstance(start, int) or not isinstance(end, int):
                continue
            clamped_start = max(0, min(start, len(text_value)))
            clamped_end = max(0, min(end, len(text_value)))
            for idx in range(clamped_start, clamped_end):
                for prop_name in props:
                    states[idx][prop_name] = True

    open_tags = {
        "bold": "<strong>",
        "italic": "<em>",
        "underline": "<u>",
    }
    close_tags = {
        "bold": "</strong>",
        "italic": "</em>",
        "underline": "</u>",
    }
    open_order = ("bold", "italic", "underline")
    close_order = tuple(reversed(open_order))

    result: list[str] = []
    previous_state = {"bold": False, "italic": False, "underline": False}
    for idx, char in enumerate(text_value):
        current_state = states[idx]
        for prop_name in close_order:
            if previous_state[prop_name] and not current_state[prop_name]:
                result.append(close_tags[prop_name])
        for prop_name in open_order:
            if current_state[prop_name] and not previous_state[prop_name]:
                result.append(open_tags[prop_name])
        result.append(char)
        previous_state = current_state.copy()

    for prop_name in close_order:
        if previous_state[prop_name]:
            result.append(close_tags[prop_name])
    return normalize_legacy_format_html_text("".join(result))


def migrate_note_payload_to_markdown(note_payload: dict[str, object]) -> bool:
    if not isinstance(note_payload, dict) or "tag_spans" not in note_payload:
        return False
    tag_spans = note_payload.get("tag_spans")
    migrated_text = legacy_tag_spans_to_markdown_text(str(note_payload.get("text", "")), tag_spans if isinstance(tag_spans, dict) else None)
    note_payload["text"] = migrated_text
    note_payload.pop("tag_spans", None)
    return True


def normalize_note_payload_format_html(note_payload: dict[str, object]) -> bool:
    if not isinstance(note_payload, dict):
        return False
    text_value = str(note_payload.get("text", ""))
    normalized_text = normalize_legacy_format_html_text(text_value)
    if normalized_text == text_value:
        return False
    note_payload["text"] = normalized_text
    return True


def _payload_to_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except Exception:
        return default


def deserialize_note_payload_item(note_payload: object) -> tuple[PersistedNoteState | None, bool]:
    if not isinstance(note_payload, dict):
        return None, False

    changed = migrate_note_payload_to_markdown(note_payload)
    if normalize_note_payload_format_html(note_payload):
        changed = True

    width = max(MIN_WIDTH, _payload_to_int(note_payload.get("width"), DEFAULT_WIDTH))
    raw_body = note_payload.get("body_height")
    if isinstance(raw_body, int):
        body_height = max(MIN_BODY_HEIGHT, raw_body)
    else:
        raw_height = _payload_to_int(note_payload.get("height"), DEFAULT_HEIGHT)
        body_height = max(MIN_BODY_HEIGHT, raw_height - HEADER_COLLAPSED_HEIGHT - WINDOW_FRAME_PADDING)

    collapsed = bool(note_payload.get("collapsed", False))
    min_height = (
        COLLAPSED_NOTE_HEADER_HEIGHT + WINDOW_FRAME_PADDING
        if collapsed
        else body_height + HEADER_COLLAPSED_HEIGHT + WINDOW_FRAME_PADDING
    )
    height = max(min_height, _payload_to_int(note_payload.get("height"), min_height))

    note_id_value = note_payload.get("id")
    note_id = note_id_value if isinstance(note_id_value, int) else None
    layer_mode = str(note_payload.get("layer_mode", "over"))
    if layer_mode not in {"over", "under"}:
        layer_mode = "over"

    return (
        PersistedNoteState(
            note_id=note_id,
            x=_payload_to_int(note_payload.get("x"), 80),
            y=_payload_to_int(note_payload.get("y"), 80),
            width=width,
            height=height,
            body_height=body_height,
            text=str(note_payload.get("text", "")),
            theme_id=_payload_to_int(note_payload.get("theme_id"), 0),
            layer_mode=layer_mode,
            collapsed=collapsed,
            closed=bool(note_payload.get("closed", False)),
        ),
        changed,
    )


def deserialize_note_collection_payload(
    payload: dict[str, object],
    *,
    allow_single_note: bool = False,
) -> tuple[PersistedNoteCollection, bool]:
    raw_notes = payload.get("notes")
    if isinstance(raw_notes, list):
        note_items = raw_notes
    elif allow_single_note and any(key in payload for key in ("text", "id", "width", "height", "body_height")):
        note_items = [payload]
    else:
        raise ValueError("JSON note data must contain a note object or a notes list.")

    changed = False
    note_states: list[PersistedNoteState] = []
    for raw_item in note_items:
        note_state, item_changed = deserialize_note_payload_item(raw_item)
        if item_changed:
            changed = True
        if note_state is not None:
            note_states.append(note_state)

    next_id = payload.get("next_id")
    last_active_note_id = payload.get("last_active_note_id")
    return (
        PersistedNoteCollection(
            next_id=next_id if isinstance(next_id, int) and next_id > 0 else 1,
            last_active_note_id=last_active_note_id if isinstance(last_active_note_id, int) else None,
            notes=tuple(note_states),
        ),
        changed,
    )


def apply_window_traits_base(hwnd: int) -> None:
    style = int(_get_window_long(hwnd, GWL_STYLE))
    style &= ~WS_MINIMIZEBOX
    style &= ~WS_MAXIMIZEBOX
    _set_window_long(hwnd, GWL_STYLE, _LONG_PTR(style))

    ex_style = int(_get_window_long(hwnd, GWL_EXSTYLE))
    ex_style = (ex_style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
    _set_window_long(hwnd, GWL_EXSTYLE, _LONG_PTR(ex_style))


def apply_window_layer(hwnd: int, layer_mode: str) -> None:
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED
    if layer_mode == "under":
        # The steady-state UND path should stay out of the normal app stack.
        user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, flags)
    else:
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)


def set_dwm_bool_attribute(hwnd: int, attribute: int, value: bool) -> bool:
    if dwmapi is None:
        return False
    attr_value = wintypes.BOOL(1 if value else 0)
    return dwmapi.DwmSetWindowAttribute(
        hwnd,
        attribute,
        ctypes.byref(attr_value),
        ctypes.sizeof(attr_value),
    ) == 0


def get_dwm_cloak_state(hwnd: int) -> int:
    if dwmapi is None:
        return 0
    cloak_state = wintypes.DWORD(0)
    result = dwmapi.DwmGetWindowAttribute(
        hwnd,
        DWMWA_CLOAKED,
        ctypes.byref(cloak_state),
        ctypes.sizeof(cloak_state),
    )
    return int(cloak_state.value) if result == 0 else 0


def is_shell_managed_cloak(cloak_state: int) -> bool:
    return bool(int(cloak_state) & (DWM_CLOAKED_SHELL | DWM_CLOAKED_INHERITED))


def window_is_visible_shell_managed_cloak(hwnd: int) -> bool:
    return (
        not bool(user32.IsIconic(hwnd))
        and bool(user32.IsWindowVisible(hwnd))
        and is_shell_managed_cloak(get_dwm_cloak_state(hwnd))
    )


def get_window_class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    if user32.GetClassNameW(hwnd, buffer, 255) <= 0:
        return ""
    return str(buffer.value)


def get_root_window(hwnd: int) -> int:
    if hwnd <= 0:
        return 0
    return int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)


def get_tk_root_window(widget: tk.Misc) -> int:
    return get_root_window(int(widget.winfo_id()))


def is_desktop_shell_window(hwnd: int) -> bool:
    if hwnd <= 0:
        return False
    root_hwnd = get_root_window(hwnd)
    return (
        get_window_class_name(hwnd) in DESKTOP_SHELL_CLASSES
        or get_window_class_name(root_hwnd) in DESKTOP_SHELL_CLASSES
    )


def desktop_shell_is_foreground() -> bool:
    return is_desktop_shell_window(int(user32.GetForegroundWindow() or 0))


def desktop_shell_covers_window(hwnd: int) -> bool:
    rect = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    center = POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    hit_hwnd = int(user32.WindowFromPoint(center) or 0)
    if hit_hwnd <= 0:
        return False
    if get_root_window(hit_hwnd) == get_root_window(hwnd):
        return False
    return is_desktop_shell_window(hit_hwnd)


def try_pin_window_to_all_desktops(hwnd: int) -> bool:
    if AppView is None:
        return False
    try:
        view = AppView(hwnd=get_root_window(hwnd))
        view.pin()
        return bool(view.is_pinned())
    except Exception:
        return False


class SystemTrayController:
    """Own the Windows notification icon without allowing tray threads into Tk."""

    def __init__(
        self,
        command_sink,
        *,
        icon_factory=None,
        ready_timeout_seconds: float = TRAY_START_TIMEOUT_SECONDS,
    ) -> None:
        self._command_sink = command_sink
        self._icon_factory = icon_factory
        self._ready_timeout_seconds = max(0.1, float(ready_timeout_seconds))
        self._state_lock = threading.RLock()
        self._icon: object | None = None
        self._thread: threading.Thread | None = None
        self._ready_event: threading.Event | None = None
        self._stop_requested: threading.Event | None = None
        self._thread_error: BaseException | None = None

    def _on_exit_menu(self, _icon: object = None, _item: object = None) -> None:
        self._command_sink(RUNTIME_COMMAND_EXIT)

    def _on_new_note_menu(self, _icon: object = None, _item: object = None) -> None:
        self._command_sink(RUNTIME_COMMAND_NEW_NOTE)

    def _on_show_notes_menu(self, _icon: object = None, _item: object = None) -> None:
        self._command_sink(RUNTIME_COMMAND_SHOW_NOTES)

    def _on_show_bin_menu(self, _icon: object = None, _item: object = None) -> None:
        self._command_sink(RUNTIME_COMMAND_SHOW_BIN)

    def _create_icon(self) -> object:
        if self._icon_factory is not None:
            return self._icon_factory(self._on_exit_menu)
        if pystray is None:
            raise RuntimeError("The pystray runtime dependency is unavailable")
        if not bool(getattr(pystray.Icon, "HAS_MENU", False)):
            raise RuntimeError("The active tray backend does not support menus")
        icon_image = create_tray_icon_image()
        if icon_image is None:
            raise RuntimeError("Pillow could not create the notification icon")
        return pystray.Icon(
            APP_NAME,
            icon=icon_image,
            title=APP_NAME,
            menu=pystray.Menu(
                pystray.MenuItem("Show notes", self._on_show_notes_menu, default=True),
                pystray.MenuItem("New note", self._on_new_note_menu),
                pystray.MenuItem("Bin...", self._on_show_bin_menu),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit", self._on_exit_menu),
            ),
        )

    def _run_icon(
        self,
        icon: object,
        ready_event: threading.Event,
        stop_requested: threading.Event,
    ) -> None:
        def setup(running_icon: object) -> None:
            try:
                if stop_requested.is_set():
                    running_icon.stop()
                else:
                    running_icon.visible = True
            finally:
                ready_event.set()

        try:
            icon.run(setup=setup)
        except BaseException as exc:
            with self._state_lock:
                if self._icon is icon:
                    self._thread_error = exc
            ready_event.set()
        finally:
            ready_event.set()

    def start(self) -> bool:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            icon = self._create_icon()
            ready_event = threading.Event()
            stop_requested = threading.Event()
            thread = threading.Thread(
                target=self._run_icon,
                args=(icon, ready_event, stop_requested),
                name="GhostStickyTray",
                daemon=True,
            )
            self._icon = icon
            self._thread = thread
            self._ready_event = ready_event
            self._stop_requested = stop_requested
            self._thread_error = None
            thread.start()

        if not ready_event.wait(self._ready_timeout_seconds):
            stop_requested.set()
            self.stop()
            raise RuntimeError("The notification icon did not become ready")

        with self._state_lock:
            thread_error = self._thread_error
            thread_alive = thread.is_alive()
        if thread_error is not None or not thread_alive:
            self.stop()
            raise RuntimeError("The notification icon backend stopped during startup") from thread_error
        return True

    def notify(self, message: str, title: str = APP_NAME) -> bool:
        """Show one balloon in the notification area and return whether it went out.

        The balloon is the preferred error surface because it is native, needs no
        acknowledgement and cannot hold the process. A False return means the tray
        is unavailable, which is the caller's cue to fall back to another
        non-blocking surface rather than to a dialog.
        """
        with self._state_lock:
            icon = self._icon
            thread = self._thread
        if icon is None or thread is None or not thread.is_alive():
            return False
        notify_callable = getattr(icon, "notify", None)
        if not callable(notify_callable):
            return False
        try:
            notify_callable(str(message), title)
        except Exception:
            return False
        return True

    def stop(self) -> bool:
        with self._state_lock:
            icon = self._icon
            thread = self._thread
            stop_requested = self._stop_requested
            if icon is None and thread is None:
                return True
            if stop_requested is not None:
                stop_requested.set()

        stop_error: Exception | None = None
        if icon is not None:
            try:
                icon.stop()
            except Exception as exc:
                stop_error = exc
        if thread is not None and thread.ident != threading.current_thread().ident:
            thread.join(timeout=TRAY_STOP_TIMEOUT_SECONDS)
        thread_alive = bool(thread is not None and thread.is_alive())

        if not thread_alive:
            with self._state_lock:
                if self._thread is thread:
                    self._icon = None
                    self._thread = None
                    self._ready_event = None
                    self._stop_requested = None
        return stop_error is None and not thread_alive


class SingleInstanceCoordinator:
    def __init__(self, app_dir: Path) -> None:
        self.app_dir = Path(app_dir)
        self.lock_path = self.app_dir / ".ghoststicky.instance.lock"
        self.state_path = self.app_dir / ".ghoststicky.instance.json"
        self.lock_file: io.BufferedRandom | None = None
        self.listener_socket: socket.socket | None = None
        self.listener_thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.command_queue: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.token: str | None = None
        self.port: int | None = None

    def try_acquire_primary(self) -> bool:
        if msvcrt is None:
            return True
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = self.lock_path.open("a+b")
        try:
            if self.lock_path.stat().st_size == 0:
                lock_file.write(b"0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            lock_file.close()
            return False

        listener_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener_socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener_socket.bind((INSTANCE_SIGNAL_HOST, 0))
            listener_socket.listen(5)
            listener_socket.settimeout(0.25)
        except Exception:
            try:
                listener_socket.close()
            finally:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                lock_file.close()
            raise

        self.lock_file = lock_file
        self.listener_socket = listener_socket
        self.port = int(listener_socket.getsockname()[1])
        self.token = hashlib.sha256(f"{self.app_dir.resolve()}::{os.getpid()}::{time.time_ns()}".encode("utf-8")).hexdigest()
        try:
            self._write_state_file()
            self.listener_thread = threading.Thread(
                target=self._listener_loop,
                name="GhostStickyInstanceListener",
                daemon=True,
            )
            self.listener_thread.start()
        except Exception:
            self.close()
            raise
        return True

    def _write_state_file(self) -> None:
        payload = {
            "pid": os.getpid(),
            "port": self.port,
            "token": self.token,
        }
        temp_path = self.state_path.with_suffix(f"{self.state_path.suffix}.tmp")
        temp_path.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temp_path, self.state_path)

    def _listener_loop(self) -> None:
        listener_socket = self.listener_socket
        if listener_socket is None:
            return
        while not self.stop_event.is_set():
            try:
                conn, _address = listener_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    conn.settimeout(0.5)
                    data = conn.recv(4096)
                    if not data:
                        continue
                    message = json.loads(data.decode("utf-8"))
                except Exception:
                    continue
                if (
                    not isinstance(message, dict)
                    or message.get("token") != self.token
                    or message.get("command") != "activate"
                ):
                    continue
                self.command_queue.put("activate")
                try:
                    conn.sendall(b'{"ok":true}')
                except Exception:
                    pass

    def signal_existing_instance(self) -> bool:
        for _attempt in range(INSTANCE_SIGNAL_RETRY_COUNT):
            try:
                state_payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                time.sleep(INSTANCE_SIGNAL_POLL_MS / 1000.0)
                continue
            if not isinstance(state_payload, dict):
                time.sleep(INSTANCE_SIGNAL_POLL_MS / 1000.0)
                continue
            port = state_payload.get("port")
            token = state_payload.get("token")
            if not isinstance(port, int) or not isinstance(token, str) or not token:
                time.sleep(INSTANCE_SIGNAL_POLL_MS / 1000.0)
                continue
            try:
                with socket.create_connection((INSTANCE_SIGNAL_HOST, port), timeout=0.5) as conn:
                    conn.sendall(json.dumps({"command": "activate", "token": token}).encode("utf-8"))
                    response = conn.recv(4096)
            except Exception:
                time.sleep(INSTANCE_SIGNAL_POLL_MS / 1000.0)
                continue
            try:
                payload = json.loads(response.decode("utf-8"))
            except Exception:
                payload = None
            if isinstance(payload, dict) and bool(payload.get("ok")):
                return True
            time.sleep(INSTANCE_SIGNAL_POLL_MS / 1000.0)
        return False

    def next_command(self) -> str | None:
        try:
            return self.command_queue.get_nowait()
        except queue.Empty:
            return None

    def close(self) -> None:
        self.stop_event.set()
        if self.listener_socket is not None:
            try:
                self.listener_socket.close()
            except Exception:
                pass
            self.listener_socket = None
        if self.listener_thread is not None:
            self.listener_thread.join(timeout=0.5)
            self.listener_thread = None
        if self.token and self.state_path.exists():
            try:
                state_payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                state_payload = None
            if isinstance(state_payload, dict) and state_payload.get("token") == self.token:
                try:
                    self.state_path.unlink()
                except Exception:
                    pass
        if self.lock_file is not None and msvcrt is not None:
            try:
                self.lock_file.seek(0)
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                pass
            try:
                self.lock_file.close()
            except Exception:
                pass
            self.lock_file = None
        self.port = None
        self.token = None


class StickyNoteWindow:
    _MODE_FLAG_MUTATORS = {
        "__init__",
        "_clear_nonediting_preview_intent",
        "_enter_editor_intent",
        "_enter_nonediting_preview_intent",
        "_enter_collapsed_intent",
        "_enter_expanded_intent",
    }

    def __init__(
        self,
        app: "StickyApp",
        note_id: int,
        x: int,
        y: int,
        width: int,
        body_height: int,
        is_collapsed: bool = False,
        text_value: str = "",
        theme_id: int = 0,
        layer_mode: str = "over",
        tag_spans: dict[str, list[dict[str, int]]] | None = None,
        read_only: bool = False,
        resident_hidden: bool = False,
    ) -> None:
        self.app = app
        self.note_id = note_id
        self.read_only = bool(read_only)
        self._preview_dismiss_armed = False
        self._controls_visible = False
        self.drag_origin: tuple[int, int, int, int] | None = None
        self.drag_moved = False
        self.pending_header_click_activation = False
        self._passive_header_reopen_active = False
        self._active_preview_mode_active = False
        self._focus_sync_after_id: str | None = None
        self._text_focus_after_id: str | None = None
        self._text_focus_after_mode: str | None = None
        self.last_focus_transition_at = 0.0
        self.shell_cover_streak = 0
        self.desktop_override_streak = 0
        self.desktop_override_active = False
        self.last_desktop_override_apply_at = 0.0
        self.resize_origin: tuple[int, int, int, int, int, int, str] | None = None
        self._resize_cursor_defaults: dict[tk.Widget, str] = {}
        self.pinned_desktops = False
        self.theme_id = 0
        self.layer_mode = layer_mode if layer_mode in {"over", "under"} else "over"
        self.is_collapsed = bool(is_collapsed)
        self.body_height = max(MIN_BODY_HEIGHT, int(body_height))
        self._trait_after_ids: list[str] = []
        self._trait_after_ids_by_key: dict[str, str] = {}
        self._native_wndproc: WNDPROC | None = None
        self._native_prev_wndproc: int | None = None
        self._suppress_modified_processing = False
        self._atomic_text_edit_depth = 0

        initial_header_height = COLLAPSED_NOTE_HEADER_HEIGHT if self.is_collapsed else HEADER_COLLAPSED_HEIGHT
        initial_body_height = 0 if self.is_collapsed else self.body_height
        initial_height = initial_body_height + initial_header_height + WINDOW_FRAME_PADDING

        self.window = tk.Toplevel(self.app.root)
        self.resident_hidden = bool(resident_hidden)
        self._resident_hidden_geometry = (
            int(x),
            int(y),
            int(width),
            int(body_height),
            bool(is_collapsed),
        )
        if self.resident_hidden:
            self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.geometry(f"{int(width)}x{int(initial_height)}+{int(x)}+{int(y)}")

        self.frame = tk.Frame(self.window, bd=0, highlightthickness=0)
        self.frame.pack(fill="both", expand=True, padx=1, pady=1)

        self.header = tk.Frame(self.frame, height=initial_header_height, cursor="fleur")
        self.header.pack(fill="x", side="top")
        self.header.pack_propagate(False)

        self.title_font = tkfont.Font(family="Segoe UI Semibold", size=9)
        self.title = tk.Label(self.header, text="", anchor="w", font=self.title_font, cursor="fleur")

        self.button_bar = tk.Frame(self.header)

        btn_common = {
            "bd": 0,
            "relief": "flat",
            "highlightthickness": 0,
            "font": ("Segoe UI Semibold", 8),
            "width": 3,
            "cursor": "hand2",
            "takefocus": 0,
        }
        self.title_buttons: list[tk.Button] = []
        self._title_button_hints: dict[tk.Widget, str] = {}
        self._title_button_images = self._create_title_button_images()
        for action in NOTE_TITLE_BUTTON_ACTIONS:
            command_spec = NOTE_COMMANDS_BY_ACTION[action]
            button_text = command_spec.button_text
            if button_text is None and action == "toggle_layer":
                button_text = self._layer_button_label()
            button_options = {**btn_common, "width": command_spec.button_width}
            button_icon = self._button_icon_for_action(action)
            if button_icon is not None:
                button_options.update(
                    {
                        "image": button_icon,
                        "compound": "center",
                        "width": TITLE_BUTTON_ICON_WIDTH_PX,
                        "height": TITLE_BUTTON_ICON_HEIGHT_PX,
                        "padx": 0,
                        "pady": 0,
                    }
                )
                button_text = ""
            button = tk.Button(
                self.button_bar,
                text=button_text or "",
                command=self._note_command_callback(action),
                **button_options,
            )
            button.pack(side="left", padx=command_spec.button_padx)
            if command_spec.button_attr is not None:
                setattr(self, command_spec.button_attr, button)
            self.title_buttons.append(button)
            if command_spec.button_hint is not None:
                self._title_button_hints[button] = command_spec.button_hint

        self.base_font = tkfont.Font(family="Segoe UI", size=11)
        self.emoji_font = tkfont.Font(family="Segoe UI Emoji", size=11)
        self.bold_font = self.base_font.copy()
        self.bold_font.configure(weight="bold")
        self.italic_font = self.base_font.copy()
        self.italic_font.configure(slant="italic")
        self.bold_italic_font = self.base_font.copy()
        self.bold_italic_font.configure(weight="bold", slant="italic")
        self.code_font = tkfont.Font(family="Consolas", size=10)
        self.heading_fonts: dict[int, tkfont.Font] = {}
        for level, size in ((1, 18), (2, 16), (3, 14), (4, 13), (5, 12), (6, 11)):
            heading_font = self.base_font.copy()
            heading_font.configure(size=size, weight="bold")
            self.heading_fonts[level] = heading_font
        self._rich_emoji_images: dict[tuple[str, int], object] = {}
        self._task_status_images = self._create_task_status_images()

        self.text = tk.Text(self.frame, wrap="word", bd=0, undo=True, padx=10, pady=9, font=self.base_font)
        self.text.pack(fill="both", expand=True)
        self.preview = tk.Text(
            self.frame,
            wrap="word",
            bd=0,
            padx=10,
            pady=9,
            font=self.base_font,
            state="disabled",
            takefocus=0,
            cursor="arrow",
            exportselection=False,
        )
        self._markdown_analysis_text: str | None = None
        self._markdown_analysis: MarkdownAnalysis | None = None
        self._last_reconciled_text_value = ""
        self._preview_dynamic_tags: list[str] = []
        self._preview_details_sections: dict[str, dict[str, str | bool]] = {}
        self._preview_task_targets: dict[str, int] = {}
        self._preview_link_targets: dict[str, str] = {}
        self._preview_link_titles: dict[str, str] = {}
        self._markdown_details_expanded: dict[str, bool] = {}
        self._markdown_photo_refs: list[object] = []
        self._pending_preview_view_state: tuple[str | None, float | None] | None = None
        self._button_hint_window: tk.Toplevel | None = None
        self._button_hint_label: tk.Label | None = None
        self._configure_format_tags()
        self._configure_preview_tags()
        self.text.insert("1.0", text_value)
        if tag_spans:
            self._apply_tag_spans(tag_spans)
            self._migrate_loaded_legacy_formatting_to_markdown()
        # Do not treat startup content restoration as an undoable user edit.
        self.text.edit_reset()
        self.text.edit_modified(False)
        self._last_reconciled_text_value = self.text.get("1.0", "end-1c")
        self._refresh_editor_emoji_tags()
        if getattr(self, "read_only", False):
            self.text.configure(state="disabled", takefocus=0)

        self.resize_grips: dict[str, tk.Frame] = {}

        self._menu = tk.Menu(self.window, tearoff=False)
        self._menu_indices: dict[str, int] = {}
        for menu_entry in NOTE_CONTEXT_MENU_LAYOUT:
            if menu_entry.kind == "separator":
                self._menu.add_separator()
                continue
            if menu_entry.action is None:
                continue
            command_spec = NOTE_COMMANDS_BY_ACTION[menu_entry.action]
            self._menu.add_command(
                label=self._menu_label_for_action(menu_entry.action),
                command=self._note_command_callback(menu_entry.action),
            )
            if command_spec.menu_index_key is not None:
                self._menu_indices[command_spec.menu_index_key] = int(self._menu.index("end"))

        self.apply_theme(theme_id, save=False)
        self._bind_events()
        self._apply_visual_state(resize_window=False)
        self._schedule_window_callback(40, self._apply_os_window_traits)
        self._schedule_window_callback(800, self._apply_os_window_traits)

    @classmethod
    def _mode_flag_write_allowed(cls) -> bool:
        frame = inspect.currentframe()
        if frame is None:
            return True
        frame = frame.f_back
        module_path = Path(__file__).resolve()
        internal_helpers = {
            "_mode_flag_write_allowed",
            "_set_mode_flag",
            "controls_visible",
            "passive_header_reopen_active",
            "active_preview_mode_active",
        }
        while frame is not None:
            function_name = frame.f_code.co_name
            if function_name in internal_helpers:
                frame = frame.f_back
                continue
            try:
                same_module = Path(frame.f_code.co_filename).resolve() == module_path
            except Exception:
                same_module = False
            return (not same_module) or function_name in cls._MODE_FLAG_MUTATORS
        return True

    def _set_mode_flag(self, storage_attr: str, public_attr: str, value: bool) -> None:
        if not self._mode_flag_write_allowed():
            raise AssertionError(f"{public_attr} must change through a note view-state transition helper")
        setattr(self, storage_attr, bool(value))

    @property
    def controls_visible(self) -> bool:
        return self._controls_visible

    @controls_visible.setter
    def controls_visible(self, value: bool) -> None:
        self._set_mode_flag("_controls_visible", "controls_visible", value)

    @property
    def passive_header_reopen_active(self) -> bool:
        return self._passive_header_reopen_active

    @passive_header_reopen_active.setter
    def passive_header_reopen_active(self, value: bool) -> None:
        self._set_mode_flag("_passive_header_reopen_active", "passive_header_reopen_active", value)

    @property
    def active_preview_mode_active(self) -> bool:
        return self._active_preview_mode_active

    @active_preview_mode_active.setter
    def active_preview_mode_active(self, value: bool) -> None:
        self._set_mode_flag("_active_preview_mode_active", "active_preview_mode_active", value)

    def _configure_format_tags(self) -> None:
        self.text.tag_configure("fmt_b", font=self.bold_font)
        self.text.tag_configure("fmt_i", font=self.italic_font)
        self.text.tag_configure("fmt_bi", font=self.bold_italic_font)
        self.text.tag_configure("fmt_u", underline=1)
        self.text.tag_configure(EDITOR_EMOJI_TAG, font=self.emoji_font)

    def _refresh_editor_emoji_tags(self) -> None:
        try:
            was_modified = bool(self.text.edit_modified())
        except tk.TclError:
            was_modified = False
        try:
            insert_index = self.text.index(tk.INSERT)
            anchor_index = self.text.index("anchor")
        except tk.TclError:
            insert_index = anchor_index = None
        try:
            selection_range = (self.text.index("sel.first"), self.text.index("sel.last"))
        except tk.TclError:
            selection_range = None

        self.text.tag_remove(EDITOR_EMOJI_TAG, "1.0", "end")
        offset = 0
        for is_emoji, segment in split_rich_emoji_runs(self._raw_text()):
            next_offset = offset + len(segment)
            if is_emoji:
                self.text.tag_add(
                    EDITOR_EMOJI_TAG,
                    self._offset_to_index(offset),
                    self._offset_to_index(next_offset),
                )
            offset = next_offset

        if insert_index is not None:
            self.text.mark_set(tk.INSERT, insert_index)
        if anchor_index is not None:
            self.text.mark_set("anchor", anchor_index)
        if selection_range is not None:
            self.text.tag_add(tk.SEL, selection_range[0], selection_range[1])
        try:
            self.text.edit_modified(was_modified)
        except tk.TclError:
            pass

    def _configure_preview_tags(self) -> None:
        self.preview.tag_configure("md_b", font=self.bold_font)
        self.preview.tag_configure("md_i", font=self.italic_font)
        self.preview.tag_configure("md_bi", font=self.bold_italic_font)
        self.preview.tag_configure("md_u", underline=1)
        self.preview.tag_configure("md_code_inline", font=self.code_font)
        self.preview.tag_configure("md_code_block", font=self.code_font, spacing1=4, spacing3=4)
        self.preview.tag_configure("md_strike", overstrike=1)
        self.preview.tag_configure("md_link", underline=1)
        self.preview.tag_configure("md_quote", spacing1=2, spacing3=2)
        self.preview.tag_configure("md_hr")
        self.preview.tag_configure("md_task_emoji", font=self.emoji_font)
        self.preview.tag_configure("md_table", font=self.code_font, spacing1=4, spacing3=4)
        self.preview.tag_configure("md_table_compact", spacing1=4, spacing3=4)
        self.preview.tag_configure("md_missing_image", font=self.italic_font)
        self.preview.tag_configure("md_details_summary", font=self.bold_font, spacing1=3, spacing3=2)
        self.preview.tag_configure("md_details_body", lmargin1=18, lmargin2=18, spacing3=4)
        for level, font_obj in self.heading_fonts.items():
            self.preview.tag_configure(f"md_h{level}", font=font_obj, spacing1=6, spacing3=3)

    def _note_command_callback(self, action: str):
        command_spec = NOTE_COMMANDS_BY_ACTION[action]
        return getattr(self, command_spec.callback_name)

    def _menu_label_for_action(self, action: str, *, base_label: str | None = None) -> str:
        command_spec = NOTE_COMMANDS_BY_ACTION[action]
        label = base_label if base_label is not None else (command_spec.menu_label or action.replace("_", " ").title())
        if command_spec.hotkey_label:
            return f"{label}    {command_spec.hotkey_label}"
        return label

    def _invoke_note_command(self, action: str) -> None:
        self._note_command_callback(action)()

    def _handle_note_command_event(self, action: str) -> str:
        self._invoke_note_command(action)
        return "break"

    def _apply_text_change_side_effects(
        self,
        *,
        preview_view_state: tuple[str | None, float | None] | None = None,
        previous_text_value: str | None = None,
        previous_details_state: dict[str, bool] | None = None,
        focus_text: bool = False,
    ) -> None:
        current_text_value = self.text.get("1.0", "end-1c")
        if previous_text_value is None:
            previous_text_value = self._last_reconciled_text_value
        if previous_details_state is None:
            previous_details_state = dict(self._markdown_details_expanded)
        self._invalidate_markdown_analysis()
        self._refresh_editor_emoji_tags()
        self._reconcile_markdown_details_state(previous_text_value, previous_details_state)
        self._last_reconciled_text_value = current_text_value
        if self.is_collapsed:
            self._refresh_header_text()
        elif self.preview.winfo_manager():
            self._render_preview_surface(preview_view_state=preview_view_state)
            self._refresh_live_markdown_editor_overlay()
        self.app.schedule_save()
        if focus_text:
            try:
                self.text.focus_set()
            except tk.TclError:
                pass

    def _run_text_edit_command(self, edit_command) -> None:
        previous_text_value = self._last_reconciled_text_value
        previous_details_state = dict(self._markdown_details_expanded)
        self._suppress_modified_processing = True
        try:
            edit_command()
        except tk.TclError:
            return
        finally:
            self._suppress_modified_processing = False
        self.text.edit_modified(False)
        self._apply_text_change_side_effects(
            previous_text_value=previous_text_value,
            previous_details_state=previous_details_state,
            focus_text=True,
        )

    def _bind_events(self) -> None:
        context_widgets = [
            self.window,
            self.frame,
            self.header,
            self.title,
            self.button_bar,
            self.text,
            self.preview,
            *self.resize_grips.values(),
            *self.title_buttons,
        ]
        activation_widgets = [
            self.window,
            self.frame,
            self.button_bar,
            self.text,
            self.preview,
            *self.resize_grips.values(),
            *self.title_buttons,
        ]
        for widget in context_widgets:
            widget.bind("<Button-3>", self._open_menu, add="+")
        for widget in activation_widgets:
            widget.bind("<ButtonPress-1>", self._activate_note, add="+")
        self._bind_resize_edge_events((
            self.window,
            self.frame,
            self.header,
            self.title,
            self.text,
            self.preview,
        ))

        self.window.bind("<FocusIn>", self._on_focus_in, add="+")
        self.window.bind("<FocusOut>", self._on_focus_out, add="+")
        self.window.bind("<Unmap>", self._on_window_unmap, add="+")
        self.preview.bind("<Configure>", self._on_preview_configure, add="+")
        self.text.bind("<FocusIn>", self._on_text_focus_in, add="+")
        self.text.bind("<Double-Button-1>", self._on_text_double_click, add="+")
        self.text.bind("<Escape>", self._hotkey_hide_controls, add="+")
        self.text.bind("<Return>", self._hotkey_return, add="+")
        self.text.bind("<KP_Enter>", self._hotkey_return, add="+")
        self.text.bind("<BackSpace>", self._hotkey_backspace, add="+")
        self.text.bind("<Tab>", self._hotkey_tab, add="+")
        self.text.bind("<Shift-Tab>", self._hotkey_shift_tab, add="+")
        try:
            self.text.bind("<ISO_Left_Tab>", self._hotkey_shift_tab, add="+")
        except tk.TclError:
            pass
        self.text.bind("<Home>", self._hotkey_home, add="+")
        self.text.bind("<Shift-Home>", self._hotkey_select_home, add="+")
        self.window.bind("<Escape>", self._hotkey_hide_controls, add="+")

        self.text.bind("<<Modified>>", self._on_text_modified, add="+")
        for sequence in ("<KeyRelease>", "<ButtonRelease-1>", "<MouseWheel>"):
            self.text.bind(sequence, self._on_text_cursor_activity, add="+")
        for command_spec in NOTE_COMMAND_SPECS:
            for sequence in command_spec.bind_sequences:
                self.text.bind(sequence, lambda _event, action=command_spec.action: self._handle_note_command_event(action), add="+")
                self.window.bind(sequence, lambda _event, action=command_spec.action: self._handle_note_command_event(action), add="+")
        word_navigation_hotkeys = [
            ("<Control-Left>", self._hotkey_word_left),
            ("<Control-Right>", self._hotkey_word_right),
            ("<Control-Shift-Left>", self._hotkey_select_word_left),
            ("<Control-Shift-Right>", self._hotkey_select_word_right),
        ]
        for sequence, handler in word_navigation_hotkeys:
            self.text.bind(sequence, handler, add="+")
        document_navigation_hotkeys = [
            ("<Control-Home>", self._hotkey_document_start),
            ("<Control-End>", self._hotkey_document_end),
            ("<Control-Shift-Home>", self._hotkey_select_document_start),
            ("<Control-Shift-End>", self._hotkey_select_document_end),
        ]
        for sequence, handler in document_navigation_hotkeys:
            self.text.bind(sequence, handler, add="+")
        word_delete_hotkeys = [
            ("<Control-Delete>", self._hotkey_delete_word_forward),
            ("<Control-BackSpace>", self._hotkey_delete_word_backward),
        ]
        for sequence, handler in word_delete_hotkeys:
            self.text.bind(sequence, handler, add="+")
        # Fallback for non-Latin keyboard layouts/input methods.
        self.text.bind("<Control-KeyPress>", self._hotkey_control_keypress, add="+")
        self.window.bind("<Control-KeyPress>", self._hotkey_control_keypress, add="+")

        for drag_widget in (self.header, self.title):
            drag_widget.bind("<ButtonPress-1>", self._header_press, add="+")
            drag_widget.bind("<B1-Motion>", self._drag_motion, add="+")
            drag_widget.bind("<ButtonRelease-1>", self._drag_stop, add="+")

        for corner, grip in self.resize_grips.items():
            grip.bind("<ButtonPress-1>", lambda event, c=corner: self._resize_start(event, c), add="+")
            grip.bind("<B1-Motion>", self._resize_motion, add="+")
            grip.bind("<ButtonRelease-1>", self._resize_stop, add="+")
        for button, hint_text in self._title_button_hints.items():
            button.bind("<Enter>", lambda _event, widget=button, hint=hint_text: self._show_button_hint(widget, hint), add="+")
            button.bind("<Leave>", self._hide_button_hint, add="+")
            button.bind("<ButtonPress-1>", self._hide_button_hint, add="+")

    def _create_title_button_images(self) -> dict[str, object]:
        # Toolbar symbols stay intentionally monochrome/minimal; rich emoji rendering is reserved
        # for note-body preview surfaces where Tk would otherwise show silhouette glyphs.
        theme = self.app.note_themes[self.theme_id]
        icon_color = str(theme["button_fg"])
        icon_sources = {
            "bold": _title_button_text_icon("B", icon_color, font_paths=(UI_SEMIBOLD_FONT_PATH, UI_FONT_PATH)),
            "italic": _title_button_text_icon("I", icon_color, font_paths=(UI_ITALIC_FONT_PATH, UI_FONT_PATH)),
            "underline": _title_button_text_icon("U", icon_color, underline=True, font_paths=(UI_SEMIBOLD_FONT_PATH, UI_FONT_PATH)),
            "strikethrough": _title_button_text_icon(
                "S",
                icon_color,
                strikethrough=True,
                font_paths=(UI_SEMIBOLD_FONT_PATH, UI_FONT_PATH),
            ),
            "link": _link_icon(icon_color),
            "image": _image_icon(icon_color),
            "next_color": _color_icon(icon_color),
            "toggle_layer_over": _layer_icon("up", icon_color),
            "toggle_layer_under": _layer_icon("down", icon_color),
            "new_note": _new_note_icon(icon_color),
            "close_note": _close_icon(icon_color),
        }
        return {
            key: photo
            for key, source in icon_sources.items()
            if (photo := _photo_image_from_pil(source)) is not None
        }

    def _refresh_title_button_images(self) -> None:
        self._title_button_images = self._create_title_button_images()
        for action in NOTE_TITLE_BUTTON_ACTIONS:
            command_spec = NOTE_COMMANDS_BY_ACTION[action]
            if command_spec.button_attr is None:
                continue
            button = getattr(self, command_spec.button_attr, None)
            if button is None:
                continue
            fallback_text = command_spec.button_text or ""
            if action == "toggle_layer":
                fallback_text = self._layer_button_label()
            self._configure_title_button_visual(button, action, fallback_text)

    def _create_task_status_images(self) -> dict[str, object]:
        icon_sources = {
            "unchecked": _browser_emoji_image(TASK_UNCHECKED_SYMBOL) or _task_status_icon(False),
            "checked": _browser_emoji_image(TASK_CHECKED_SYMBOL) or _task_status_icon(True),
        }
        return {
            key: photo
            for key, source in icon_sources.items()
            if (photo := _photo_image_from_pil(source)) is not None
        }

    def _button_icon_key_for_action(self, action: str) -> str:
        if action == "toggle_layer":
            return "toggle_layer_over" if self.layer_mode == "over" else "toggle_layer_under"
        return action

    def _button_icon_for_action(self, action: str) -> object | None:
        return self._title_button_images.get(self._button_icon_key_for_action(action))

    def _configure_title_button_visual(self, button: tk.Button, action: str, fallback_text: str) -> None:
        icon = self._button_icon_for_action(action)
        if icon is None:
            button.configure(image="", text=fallback_text)
            return
        button.configure(image=icon, text="", compound="center")

    def _layer_button_label(self) -> str:
        return BUTTON_LABEL_LAYER_OVER if self.layer_mode == "over" else BUTTON_LABEL_LAYER_UNDER

    def _current_header_height(self) -> int:
        if self.is_collapsed:
            return COLLAPSED_NOTE_HEADER_HEIGHT
        return HEADER_EXPANDED_HEIGHT if self.controls_visible else HEADER_COLLAPSED_HEIGHT

    def _ellipsize_text(self, value: str, max_px: int) -> str:
        value = value.strip()
        if not value or max_px <= 0:
            return ""
        font_obj = self.title_font
        if font_obj.measure(value) <= max_px:
            return value
        ellipsis = "..."
        if font_obj.measure(ellipsis) > max_px:
            return ""
        lo = 0
        hi = len(value)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            candidate = f"{value[:mid]}{ellipsis}"
            if font_obj.measure(candidate) <= max_px:
                lo = mid
            else:
                hi = mid - 1
        return f"{value[:lo]}{ellipsis}"

    def _preview_first_line(self) -> str:
        first_line = first_non_empty_preview_line(self.text.get("1.0", "end-1c"))
        self.window.update_idletasks()
        available_width = max(20, int(self.window.winfo_width()) - 16)
        return self._ellipsize_text(first_line, available_width)

    def _task_icon_for_symbol(self, symbol: str) -> object | None:
        if symbol == TASK_CHECKED_SYMBOL:
            return self._task_status_images.get("checked")
        if symbol == TASK_UNCHECKED_SYMBOL:
            return self._task_status_images.get("unchecked")
        return None

    def _split_task_symbol_from_title(self, title_text: str) -> tuple[object | None, str]:
        for symbol in (TASK_UNCHECKED_SYMBOL, TASK_CHECKED_SYMBOL):
            if title_text == symbol:
                return self._task_icon_for_symbol(symbol), ""
            prefix = f"{symbol} "
            if title_text.startswith(prefix):
                return self._task_icon_for_symbol(symbol), title_text[len(prefix) :]
        return None, title_text

    def _refresh_header_text(self) -> None:
        if self.is_collapsed:
            icon, title_text = self._split_task_symbol_from_title(self._preview_first_line())
            if icon is not None:
                self.title.configure(image=icon, compound="left", text=title_text)
            else:
                self.title.configure(image="", compound="none", text=title_text)
            return
        self.title.configure(image="", compound="none", text="")

    def _invalidate_markdown_analysis(self) -> None:
        self._markdown_analysis_text = None
        self._markdown_analysis = None

    def _clear_markdown_details_state(self) -> None:
        self._markdown_details_expanded.clear()

    def _reconcile_markdown_details_state(
        self,
        previous_text_value: str | None,
        previous_details_state: dict[str, bool],
    ) -> None:
        transferred_state: dict[str, bool] = {}
        if previous_text_value is not None and previous_details_state:
            transferred_state = transfer_markdown_details_state(
                previous_text_value,
                self.text.get("1.0", "end-1c"),
                previous_details_state,
            )
        self._clear_markdown_details_state()
        self._markdown_details_expanded.update(transferred_state)

    def _markdown_analysis_for_current_text(self) -> MarkdownAnalysis:
        text_value = self.text.get("1.0", "end-1c")
        if text_value == self._markdown_analysis_text and self._markdown_analysis is not None:
            return self._markdown_analysis
        analysis = analyze_markdown_text(text_value)
        self._markdown_analysis_text = text_value
        self._markdown_analysis = analysis
        return analysis

    def _note_uses_markdown(self) -> bool:
        return self._markdown_analysis_for_current_text().uses_markdown

    def _has_legacy_text_formatting(self) -> bool:
        return any(bool(self.text.tag_ranges(tag)) for tag in ALL_FORMAT_TAGS)

    def _text_uses_rich_emoji_preview(self) -> bool:
        text_value = self.text.get("1.0", "end-1c")
        return any(is_emoji for is_emoji, _segment in split_rich_emoji_runs(text_value))

    def _supports_nonediting_preview_surface(self, *, has_legacy_text_formatting: bool | None = None) -> bool:
        if self.is_collapsed:
            return False
        if getattr(self, "read_only", False):
            return True
        if has_legacy_text_formatting is None:
            has_legacy_text_formatting = self._has_legacy_text_formatting()
        if has_legacy_text_formatting:
            return False
        return self._note_uses_markdown() or self._text_uses_rich_emoji_preview()

    def _preview_is_mapped(self) -> bool:
        try:
            return bool(self.preview.winfo_manager())
        except tk.TclError:
            return False

    def _note_view_state(
        self,
        *,
        preview_visible: bool | None = None,
        include_preview_eligibility: bool = True,
    ) -> NoteViewState:
        if preview_visible is None:
            preview_visible = self._preview_is_mapped()
        has_legacy_text_formatting = False
        supports_nonediting_preview = False
        if include_preview_eligibility:
            has_legacy_text_formatting = self._has_legacy_text_formatting()
            supports_nonediting_preview = self._supports_nonediting_preview_surface(
                has_legacy_text_formatting=has_legacy_text_formatting,
            )
        return NoteViewState(
            is_collapsed=self.is_collapsed,
            controls_visible=self.controls_visible,
            passive_header_reopen_active=self.passive_header_reopen_active,
            active_preview_mode_active=self.active_preview_mode_active,
            preview_visible=preview_visible,
            supports_nonediting_preview=supports_nonediting_preview,
            has_legacy_text_formatting=has_legacy_text_formatting,
        )

    def _should_show_nonediting_preview(self) -> bool:
        return self._note_view_state().should_show_nonediting_preview()

    def _should_show_live_markdown_preview(self) -> bool:
        # Full raw editing is currently more predictable than a partial rendered/editor hybrid.
        return False

    def _in_nonediting_preview_mode(self) -> bool:
        return self._note_view_state(include_preview_eligibility=False).note_mode() is NoteMode.NONEDITING_PREVIEW

    def _note_mode(self) -> NoteMode:
        return self._note_view_state(include_preview_eligibility=False).note_mode()

    def _clear_nonediting_preview_intent(self) -> None:
        self.passive_header_reopen_active = False
        self.active_preview_mode_active = False

    def _enter_editor_intent(self, *, controls_visible: bool = True) -> None:
        self._clear_nonediting_preview_intent()
        self.controls_visible = bool(controls_visible)

    def _enter_nonediting_preview_intent(
        self,
        *,
        active_preview: bool = False,
        passive_reopen: bool = False,
        clear_hidden_selection: bool = True,
        cancel_text_focus: bool = True,
    ) -> None:
        if cancel_text_focus:
            self._cancel_pending_text_focus()
        if clear_hidden_selection:
            self._clear_hidden_text_selection()
        self.passive_header_reopen_active = bool(passive_reopen)
        self.active_preview_mode_active = bool(active_preview)
        self.controls_visible = False

    def _focus_window_if_text_owns_focus(self) -> None:
        if _safe_tk(self.window.focus_get) is self.text:
            _safe_tk(self.window.focus_force)

    def _enter_collapsed_intent(self) -> None:
        self._cancel_pending_text_focus()
        self._focus_window_if_text_owns_focus()
        self.is_collapsed = True
        self._clear_nonediting_preview_intent()
        self.controls_visible = False

    def _enter_expanded_intent(
        self,
        *,
        focus_editor_on_expand: bool,
        show_controls_on_expand: bool | None,
    ) -> None:
        self.is_collapsed = False
        if focus_editor_on_expand or show_controls_on_expand is not False:
            self._clear_nonediting_preview_intent()
        if show_controls_on_expand is None:
            self.controls_visible = self._focus_inside_note()
        else:
            self.controls_visible = bool(show_controls_on_expand)

    def _clear_preview_dynamic_state(self) -> None:
        for tag_name in self._preview_dynamic_tags:
            _safe_tk(self.preview.tag_delete, tag_name)
        self._preview_dynamic_tags.clear()
        self._preview_details_sections.clear()
        self._preview_task_targets.clear()
        self._preview_link_targets.clear()
        self._preview_link_titles.clear()
        self._markdown_photo_refs.clear()

    def _clear_hidden_text_selection(self) -> None:
        try:
            self.text.tag_remove(tk.SEL, "1.0", "end")
        except tk.TclError:
            return

    def _apply_button_hint_theme(self) -> None:
        if self._button_hint_label is None:
            return
        theme = self.app.note_themes[self.theme_id]
        self._button_hint_label.configure(
            bg=theme["header"],
            fg=theme["text"],
            highlightbackground=theme["border"],
            highlightcolor=theme["border"],
        )

    def _show_button_hint(
        self,
        widget: tk.Widget,
        hint_text: str,
        *,
        require_controls_visible: bool = True,
    ) -> None:
        if not hint_text:
            return
        if require_controls_visible and not self.controls_visible:
            return
        try:
            if not widget.winfo_ismapped():
                return
        except tk.TclError:
            return
        self._hide_button_hint()
        hint_window = tk.Toplevel(self.window)
        hint_window.overrideredirect(True)
        try:
            hint_window.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        hint_label = tk.Label(
            hint_window,
            text=hint_text,
            bd=1,
            relief="solid",
            highlightthickness=1,
            padx=6,
            pady=3,
            font=("Segoe UI", 8),
        )
        hint_label.pack()
        self._button_hint_window = hint_window
        self._button_hint_label = hint_label
        self._apply_button_hint_theme()
        hint_window.update_idletasks()
        x = int(widget.winfo_rootx() + max(0, (widget.winfo_width() - hint_window.winfo_width()) / 2))
        y = int(widget.winfo_rooty() + widget.winfo_height() + 4)
        hint_window.geometry(f"+{x}+{y}")

    def _hide_button_hint(self, _event: tk.Event | None = None) -> None:
        if self._button_hint_window is not None:
            try:
                self._button_hint_window.destroy()
            except tk.TclError:
                pass
        self._button_hint_window = None
        self._button_hint_label = None

    def _open_markdown_link(self, url: str) -> str:
        resolved_target = resolve_markdown_link_target(self.app.app_dir, url)
        try:
            if isinstance(resolved_target, Path):
                startfile = getattr(os, "startfile", None)
                if callable(startfile):
                    startfile(str(resolved_target))
                else:
                    webbrowser.open_new_tab(resolved_target.as_uri())
            else:
                webbrowser.open_new_tab(str(resolved_target or url))
        except Exception:
            return "break"
        return "break"

    def _set_preview_cursor(self, cursor: str) -> str:
        if self._should_show_live_markdown_preview():
            cursor = "arrow"
        try:
            self.preview.configure(cursor=cursor)
        except tk.TclError:
            pass
        return "break"

    def _handle_preview_link_click(self, event: tk.Event, url: str) -> str:
        if self._should_show_live_markdown_preview():
            self._move_editor_to_preview_position(getattr(event, "x", 0), getattr(event, "y", 0))
            return "break"
        return self._open_markdown_link(url)

    def _show_preview_link_title(self, _event: tk.Event, tag_name: str) -> str:
        self._set_preview_cursor("hand2")
        title = self._preview_link_titles.get(tag_name, "")
        if title:
            self._show_button_hint(self.preview, title, require_controls_visible=False)
        return "break"

    def _hide_preview_link_title(self, _event: tk.Event | None = None) -> str:
        self._set_preview_cursor("arrow")
        self._hide_button_hint()
        return "break"

    def _create_preview_link_tag(self, url: str, title: str = "") -> str:
        tag_name = f"md_link_target_{len(self._preview_dynamic_tags)}"
        self._preview_dynamic_tags.append(tag_name)
        self._preview_link_targets[tag_name] = url
        if title:
            self._preview_link_titles[tag_name] = title
        self.preview.tag_bind(tag_name, "<Enter>", lambda event, tag=tag_name: self._show_preview_link_title(event, tag))
        self.preview.tag_bind(tag_name, "<Leave>", self._hide_preview_link_title)
        return tag_name

    def _preview_link_target_at(self, x: int, y: int) -> str | None:
        try:
            tag_names = set(self.preview.tag_names(f"@{int(x)},{int(y)}"))
        except tk.TclError:
            return None
        for tag_name, url in self._preview_link_targets.items():
            if tag_name in tag_names:
                return url
        return None

    def _create_preview_task_tag(self, task_ordinal: int) -> str:
        tag_name = f"md_task_target_{len(self._preview_dynamic_tags)}"
        self._preview_dynamic_tags.append(tag_name)
        self._preview_task_targets[tag_name] = int(task_ordinal)
        self.preview.tag_bind(tag_name, "<Enter>", lambda _event: self._set_preview_cursor("hand2"))
        self.preview.tag_bind(tag_name, "<Leave>", lambda _event: self._set_preview_cursor("arrow"))
        return tag_name

    def _create_preview_details_tag(self, section_key: str) -> str:
        tag_name = f"md_details_target_{len(self._preview_dynamic_tags)}"
        self._preview_dynamic_tags.append(tag_name)
        self.preview.tag_bind(tag_name, "<Enter>", lambda _event: self._set_preview_cursor("hand2"))
        self.preview.tag_bind(tag_name, "<Leave>", lambda _event: self._set_preview_cursor("arrow"))
        return tag_name

    def _preview_task_ordinal_at(self, x: int, y: int) -> int | None:
        try:
            tag_names = set(self.preview.tag_names(f"@{int(x)},{int(y)}"))
        except tk.TclError:
            return None
        for tag_name, task_ordinal in self._preview_task_targets.items():
            if tag_name in tag_names:
                return task_ordinal
        return None

    def _preview_view_state(self) -> tuple[str | None, float | None] | None:
        top_index = None
        try:
            if not self.preview.winfo_manager():
                return None
            top_index = str(self.preview.index("@0,0"))
            yview_state = self.preview.yview()
        except tk.TclError:
            return None
        yview_fraction = None
        if yview_state:
            try:
                yview_fraction = float(yview_state[0])
            except (TypeError, ValueError):
                yview_fraction = None
        if top_index is None and yview_fraction is None:
            return None
        try:
            return (top_index, yview_fraction)
        except (TypeError, ValueError):
            return None

    def _consume_pending_preview_view_state(self) -> tuple[str | None, float | None] | None:
        preview_view_state = self._pending_preview_view_state
        self._pending_preview_view_state = None
        return preview_view_state

    def _capture_text_view_state(self) -> TextViewState:
        insert_index = self.text.index(tk.INSERT)
        try:
            anchor_index = self.text.index("anchor")
        except tk.TclError:
            anchor_index = None
        try:
            selection_start = self.text.index("sel.first")
            selection_end = self.text.index("sel.last")
        except tk.TclError:
            selection_start = None
            selection_end = None
        try:
            yview_state = self.text.yview()
        except tk.TclError:
            yview_state = ()
        yview_fraction = None
        if yview_state:
            try:
                yview_fraction = float(yview_state[0])
            except (TypeError, ValueError):
                yview_fraction = None
        return TextViewState(
            insert_index=insert_index,
            anchor_index=anchor_index,
            selection_start=selection_start,
            selection_end=selection_end,
            yview_fraction=yview_fraction,
        )

    def _restore_text_view_state(self, text_view_state: TextViewState) -> None:
        self.text.mark_set(tk.INSERT, text_view_state.insert_index)
        if text_view_state.anchor_index is not None:
            self.text.mark_set("anchor", text_view_state.anchor_index)
        self.text.tag_remove(tk.SEL, "1.0", "end")
        if text_view_state.selection_start is not None and text_view_state.selection_end is not None:
            self.text.tag_add(tk.SEL, text_view_state.selection_start, text_view_state.selection_end)
        if text_view_state.yview_fraction is not None:
            try:
                self.text.yview_moveto(text_view_state.yview_fraction)
            except (tk.TclError, TypeError, ValueError):
                pass

    def _restore_preview_view(self, preview_view_state: tuple[str | None, float | None] | None) -> None:
        if preview_view_state is None:
            return
        top_index, yview_fraction = preview_view_state
        try:
            if top_index:
                self.preview.yview(str(top_index))
                return
        except tk.TclError:
            pass
        if yview_fraction is None:
            return
        try:
            self.preview.yview_moveto(max(0.0, min(1.0, float(yview_fraction))))
        except (tk.TclError, TypeError, ValueError):
            pass

    def _toggle_preview_task(self, task_ordinal: int) -> str:
        span = nth_markdown_task_marker_span(self._raw_text(), task_ordinal)
        if span is None:
            return "break"
        preview_view_state = self._preview_view_state()
        self._pending_preview_view_state = preview_view_state
        text_view_state = self._capture_text_view_state()
        start_offset, end_offset, is_checked = span
        replacement = " " if is_checked else "x"
        try:
            self._replace_offsets(start_offset, end_offset, replacement, cursor_inner_offset=0)
        finally:
            self._restore_text_view_state(text_view_state)
        return "break"

    def _toggle_preview_details(self, section_key: str) -> str:
        # Anchor the viewport to the toggled summary so expanding/collapsing a
        # section does not shift content far above or below into view. Falling
        # back to the absolute-line top index would land on different content
        # because expanding inserts many lines.
        anchor_offset_lines = self._preview_summary_offset_from_viewport_top(section_key)
        preview_view_state = None if anchor_offset_lines is not None else self._preview_view_state()
        current_state = bool(self._markdown_details_expanded.get(section_key, False))
        self._markdown_details_expanded[section_key] = not current_state
        if self.preview.winfo_manager():
            self._render_preview_surface(preview_view_state=preview_view_state)
            if anchor_offset_lines is not None:
                self._scroll_preview_to_summary_anchor(section_key, anchor_offset_lines)
        return "break"

    def _preview_summary_offset_from_viewport_top(self, section_key: str) -> int | None:
        section_info = self._preview_details_sections.get(section_key)
        if not isinstance(section_info, dict):
            return None
        summary_tag = section_info.get("summary_tag")
        if not isinstance(summary_tag, str) or not summary_tag:
            return None
        try:
            top_line = int(str(self.preview.index("@0,0")).split(".")[0])
            summary_ranges = self.preview.tag_ranges(summary_tag)
        except (tk.TclError, ValueError):
            return None
        if not summary_ranges:
            return None
        try:
            summary_line = int(str(summary_ranges[0]).split(".")[0])
        except (TypeError, ValueError):
            return None
        return summary_line - top_line

    def _scroll_preview_to_summary_anchor(self, section_key: str, anchor_offset_lines: int) -> None:
        section_info = self._preview_details_sections.get(section_key)
        if not isinstance(section_info, dict):
            return
        summary_tag = section_info.get("summary_tag")
        if not isinstance(summary_tag, str) or not summary_tag:
            return
        try:
            summary_ranges = self.preview.tag_ranges(summary_tag)
        except tk.TclError:
            return
        if not summary_ranges:
            return
        try:
            new_summary_line = int(str(summary_ranges[0]).split(".")[0])
        except (TypeError, ValueError):
            return
        target_top_line = max(1, new_summary_line - int(anchor_offset_lines))
        try:
            self.preview.yview(f"{target_top_line}.0")
        except tk.TclError:
            pass

    def _preview_details_section_at(self, x: int, y: int) -> str | None:
        try:
            tag_names = set(self.preview.tag_names(f"@{int(x)},{int(y)}"))
        except tk.TclError:
            return None
        for section_key, section_info in self._preview_details_sections.items():
            summary_tag = section_info.get("summary_tag")
            if isinstance(summary_tag, str) and summary_tag in tag_names:
                return section_key
        return None

    def _load_markdown_photo(self, source: str, max_width: int) -> object | None:
        image_bytes = load_markdown_image_bytes(self.app.app_dir, source, self.app.markdown_image_cache)
        if not image_bytes:
            return None
        if Image is not None and ImageTk is not None:
            try:
                with Image.open(io.BytesIO(image_bytes)) as image_obj:
                    image = image_obj.copy()
                width, height = image.size
                if width <= 0 or height <= 0:
                    return None
                if max_width > 0 and width > max_width and RESAMPLE_LANCZOS is not None:
                    ratio = max_width / width
                    image = image.resize(
                        (max(1, int(width * ratio)), max(1, int(height * ratio))),
                        RESAMPLE_LANCZOS,
                    )
                return ImageTk.PhotoImage(image)
            except Exception:
                return None
        try:
            encoded = base64.b64encode(image_bytes).decode("ascii")
            return tk.PhotoImage(data=encoded)
        except Exception:
            return None

    def _insert_markdown_image(self, source: str, alt_text: str) -> bool:
        self.window.update_idletasks()
        max_width = max(40, int(self.window.winfo_width()) - 30)
        photo = self._load_markdown_photo(source, max_width=max_width)
        if photo is None:
            return False
        self.preview.image_create("end", image=photo)
        self._markdown_photo_refs.append(photo)
        return True

    def _inline_preview_tags(
        self,
        *,
        bold: bool = False,
        italic: bool = False,
        underline: bool = False,
        strike: bool = False,
        code: bool = False,
        link_tag: str | None = None,
    ) -> tuple[str, ...]:
        tags: list[str] = []
        if code:
            tags.append("md_code_inline")
        elif bold and italic:
            tags.append("md_bi")
        elif bold:
            tags.append("md_b")
        elif italic:
            tags.append("md_i")
        if underline:
            tags.append("md_u")
        if strike:
            tags.append("md_strike")
        if link_tag is not None:
            tags.extend(("md_link", link_tag))
        return tuple(tags)

    def _preview_insert_text(self, value: str, tags: tuple[str, ...] = ()) -> None:
        if not value:
            return
        if not any(is_emoji for is_emoji, _segment in split_rich_emoji_runs(value)):
            self.preview.insert("end", value, tags)
            return
        for is_emoji, segment in split_rich_emoji_runs(value):
            if is_emoji and self._preview_insert_rich_emoji(segment, tags):
                continue
            self.preview.insert("end", segment, tags)

    def _preview_insert_block_break_if_needed(self, softbreak_prefix: str = "") -> None:
        try:
            if self.preview.compare("end-1c", "<=", "1.0"):
                return
            while (
                self.preview.compare("end-1c", ">", "1.0")
                and self.preview.get("end-2c", "end-1c") in {" ", "\t"}
            ):
                self.preview.delete("end-2c", "end-1c")
            if self.preview.compare("end-1c", "<=", "1.0"):
                return
            if self.preview.get("end-2c", "end-1c") == "\n":
                return
        except tk.TclError:
            return
        self._preview_insert_text(f"\n{softbreak_prefix}")

    def _preview_insert_paragraph_break(self) -> None:
        try:
            if self.preview.compare("end-1c", ">", "1.0") and self.preview.get("end-2c", "end-1c") == "\n":
                self._preview_insert_text("\n")
                return
        except tk.TclError:
            self._preview_insert_text("\n\n")
            return
        self._preview_insert_text("\n\n")

    def _rich_emoji_photo(self, value: str, size: int = EMOJI_IMAGE_FONT_SIZE) -> object | None:
        key = (value, int(size))
        cached = self._rich_emoji_images.get(key)
        if cached is not None:
            return cached
        photo = _photo_image_from_pil(_browser_emoji_image(value, size))
        if photo is None:
            return None
        self._rich_emoji_images[key] = photo
        return photo

    def _preview_insert_rich_emoji(self, value: str, tags: tuple[str, ...] = ()) -> bool:
        photo = self._rich_emoji_photo(value)
        if photo is None:
            return False
        index = self.preview.index("end-1c")
        self.preview.image_create("end", image=photo, align="center", padx=1)
        for tag in tags:
            self.preview.tag_add(tag, index, f"{index}+1c")
        return True

    def _preview_insert_task_status(self, task_symbol: str, task_tag: str) -> None:
        icon = self._task_icon_for_symbol(task_symbol)
        if icon is None:
            self._preview_insert_text(task_symbol, (task_tag, "md_task_emoji"))
            return
        index = self.preview.index("end-1c")
        self.preview.image_create("end", image=icon, align="center", padx=1)
        self.preview.tag_add(task_tag, index, f"{index}+1c")

    def _task_list_continuation_for_rendered_prefix(self, prefix_before_symbol: str, task_symbol: str) -> str:
        space_width = max(1, int(self.base_font.measure(" ")))
        prefix_width = int(self.base_font.measure(prefix_before_symbol))
        symbol_width = int(self.base_font.measure(task_symbol))
        icon = self._task_icon_for_symbol(task_symbol)
        if icon is not None:
            try:
                symbol_width = int(icon.width()) + 2
            except Exception:
                pass
        continuation_width = prefix_width + symbol_width + space_width
        space_count = max(len(prefix_before_symbol), int(round(continuation_width / space_width)))
        return " " * space_count

    def _handle_inline_html_state(
        self,
        raw_html: str,
        *,
        bold: bool,
        italic: bool,
        underline: bool,
        strike: bool,
        link_tag: str | None,
        softbreak_prefix: str = "",
    ) -> tuple[bool, bool, bool, bool, str | None]:
        stripped = raw_html.strip()
        lowered = stripped.lower()
        if lowered in {"<br>", "<br/>", "<br />"}:
            self._preview_insert_text(f"\n{softbreak_prefix}")
            return bold, italic, underline, strike, link_tag

        tag_match = re.fullmatch(r"<\s*(/)?\s*([a-zA-Z0-9:_-]+)([^>]*)>", stripped)
        if tag_match is None:
            text_value = _html_fragment_to_text(raw_html)
            if text_value:
                self._preview_insert_text(text_value)
            return bold, italic, underline, strike, link_tag

        is_closing = bool(tag_match.group(1))
        tag_name = tag_match.group(2).lower()
        attrs_fragment = tag_match.group(3) or ""
        is_self_closing = attrs_fragment.rstrip().endswith("/")

        if tag_name in HtmlPreviewRenderer.BLOCK_TAGS:
            self._preview_insert_block_break_if_needed(softbreak_prefix)
            return bold, italic, underline, strike, link_tag

        if tag_name == "img" and not is_closing:
            src_match = re.search(r"""src\s*=\s*(['"])(.*?)\1|src\s*=\s*([^\s>]+)""", attrs_fragment, re.IGNORECASE)
            alt_match = re.search(r"""alt\s*=\s*(['"])(.*?)\1|alt\s*=\s*([^\s>]+)""", attrs_fragment, re.IGNORECASE)
            source = src_match.group(2) if src_match and src_match.group(2) is not None else (src_match.group(3) if src_match else "")
            alt_text = alt_match.group(2) if alt_match and alt_match.group(2) is not None else (alt_match.group(3) if alt_match else "")
            if not source or not self._insert_markdown_image(source, alt_text):
                fallback = alt_text or source or "image"
                self._preview_insert_text(f"[Image: {fallback}]", ("md_missing_image",))
            return bold, italic, underline, strike, link_tag

        if is_self_closing and tag_name in (MARKDOWN_WRAPPER_HTML_TAGS | {"a"}):
            return bold, italic, underline, strike, link_tag

        wrapper_spec = (
            MARKDOWN_WRAPPERS_BY_HTML_CLOSE_TAG.get(tag_name)
            if is_closing
            else MARKDOWN_WRAPPERS_BY_HTML_OPEN_TAG.get(tag_name)
        )
        if wrapper_spec is not None:
            style_value = False if is_closing else True
            if wrapper_spec.name == "bold":
                bold = style_value
            elif wrapper_spec.name == "italic":
                italic = style_value
            elif wrapper_spec.name == "underline":
                underline = style_value
            elif wrapper_spec.name == "strikethrough":
                strike = style_value
        elif tag_name == "a":
            if is_closing:
                link_tag = None
            else:
                href_match = re.search(r"""href\s*=\s*(['"])(.*?)\1|href\s*=\s*([^\s>]+)""", attrs_fragment, re.IGNORECASE)
                href = href_match.group(2) if href_match and href_match.group(2) is not None else (href_match.group(3) if href_match else "")
                link_tag = self._create_preview_link_tag(href) if href else link_tag
        elif tag_name not in {"span", "p"}:
            text_value = _html_fragment_to_text(raw_html)
            if text_value:
                self._preview_insert_text(text_value)

        return bold, italic, underline, strike, link_tag

    def _render_markdown_inline(
        self,
        nodes: list[dict[str, object]],
        *,
        bold: bool = False,
        italic: bool = False,
        underline: bool = False,
        strike: bool = False,
        link_tag: str | None = None,
        softbreak_prefix: str = "",
    ) -> None:
        current_bold = bold
        current_italic = italic
        current_underline = underline
        current_strike = strike
        current_link_tag = link_tag
        for node in nodes:
            node_type = str(node.get("type", ""))
            if node_type == "text":
                self._preview_insert_text(
                    html_unescape(str(node.get("raw", ""))),
                    self._inline_preview_tags(
                        bold=current_bold,
                        italic=current_italic,
                        underline=current_underline,
                        strike=current_strike,
                        link_tag=current_link_tag,
                    ),
                )
                continue
            if node_type in {"softbreak", "linebreak"}:
                self._preview_insert_text(f"\n{softbreak_prefix}")
                continue
            if node_type == "codespan":
                self._preview_insert_text(
                    str(node.get("raw", "")),
                    self._inline_preview_tags(
                        underline=current_underline,
                        strike=current_strike,
                        code=True,
                        link_tag=current_link_tag,
                    ),
                )
                continue
            wrapper_spec = MARKDOWN_WRAPPERS_BY_AST_NODE.get(node_type)
            if wrapper_spec is not None:
                self._render_markdown_inline(
                    _markdown_children(node),
                    bold=True if wrapper_spec.name == "bold" else current_bold,
                    italic=True if wrapper_spec.name == "italic" else current_italic,
                    underline=True if wrapper_spec.name == "underline" else current_underline,
                    strike=True if wrapper_spec.name == "strikethrough" else current_strike,
                    link_tag=current_link_tag,
                    softbreak_prefix=softbreak_prefix,
                )
                continue
            if node_type == "link":
                attrs = _markdown_attrs(node)
                url = str(attrs.get("url", "")).strip()
                title = str(attrs.get("title", "") or "").strip()
                child_link_tag = self._create_preview_link_tag(url, title=title) if url else current_link_tag
                self._render_markdown_inline(
                    _markdown_children(node),
                    bold=current_bold,
                    italic=current_italic,
                    underline=current_underline,
                    strike=current_strike,
                    link_tag=child_link_tag,
                    softbreak_prefix=softbreak_prefix,
                )
                continue
            if node_type == "image":
                alt_text = _markdown_inline_plain_text(_markdown_children(node)).strip()
                source = str(_markdown_attrs(node).get("url", "")).strip()
                if not source or not self._insert_markdown_image(source, alt_text):
                    fallback = alt_text or source or "image"
                    self._preview_insert_text(f"[Image: {fallback}]", ("md_missing_image",))
                continue
            if node_type == "inline_html":
                (
                    current_bold,
                    current_italic,
                    current_underline,
                    current_strike,
                    current_link_tag,
                ) = self._handle_inline_html_state(
                    str(node.get("raw", "")),
                    bold=current_bold,
                    italic=current_italic,
                    underline=current_underline,
                    strike=current_strike,
                    link_tag=current_link_tag,
                    softbreak_prefix=softbreak_prefix,
                )
                continue
            self._render_markdown_inline(
                _markdown_children(node),
                bold=current_bold,
                italic=current_italic,
                underline=current_underline,
                strike=current_strike,
                link_tag=current_link_tag,
                softbreak_prefix=softbreak_prefix,
            )

    def _preview_available_text_width(self) -> int:
        _safe_tk(self.window.update_idletasks)
        preview_width = int(_safe_tk(self.preview.winfo_width, default=0) or 0)
        if preview_width <= 1:
            window_width = _safe_tk(self.window.winfo_width)
            if window_width is None:
                preview_width = DEFAULT_WIDTH - 20
            else:
                preview_width = max(0, int(window_width) - 20)
        return max(120, preview_width - 20)

    def _render_rich_markdown_table_preview(self, node: dict[str, object]) -> bool:
        cell_rows, has_header = _markdown_table_cell_rows(node)
        if not cell_rows:
            return False
        plain_rows = [
            [_markdown_inline_plain_text(_markdown_children(cell)).strip() for cell in row]
            for row in cell_rows
        ]
        normalized_plain_rows, column_count = _normalize_markdown_table_rows(plain_rows)
        if column_count <= 0:
            return False

        def render_cell_row(row_index: int) -> None:
            cell_row = cell_rows[row_index]
            plain_row = normalized_plain_rows[row_index]
            widths = [max(len(row[column]) for row in normalized_plain_rows) for column in range(column_count)]
            for column_index in range(column_count):
                if column_index:
                    self._preview_insert_text(" | ", ("md_table",))
                cell = cell_row[column_index] if column_index < len(cell_row) else {}
                children = _markdown_children(cell)
                plain_text = plain_row[column_index]
                if children:
                    self._render_markdown_inline(children)
                elif plain_text:
                    self._preview_insert_text(plain_text)
                padding = max(0, widths[column_index] - len(plain_text))
                if padding:
                    self._preview_insert_text(" " * padding, ("md_table",))

        row_count = len(cell_rows)
        for row_index in range(row_count):
            if row_index:
                self._preview_insert_text("\n", ("md_table",))
            render_cell_row(row_index)
            if has_header and row_index == 0:
                separator = "-+-".join(
                    "-" * max(1, max(len(row[column]) for row in normalized_plain_rows))
                    for column in range(column_count)
                )
                self._preview_insert_text(f"\n{separator}", ("md_table",))
        return True

    def _render_markdown_table_preview(self, node: dict[str, object]) -> None:
        if _markdown_table_has_rich_inline_cells(node) and self._render_rich_markdown_table_preview(node):
            return
        table_text = _format_markdown_table(node)
        if not table_text:
            return
        available_width = self._preview_available_text_width()
        if any(self.code_font.measure(line) > available_width for line in table_text.splitlines() if line):
            compact_text = _format_markdown_table_compact(node)
            if compact_text:
                self._preview_insert_text(compact_text, ("md_table_compact",))
                return
        self._preview_insert_text(table_text, ("md_table",))

    def _render_markdown_list_item(self, item: dict[str, object], *, depth: int, prefix: str, ordered: bool) -> None:
        indent = "  " * depth
        base_prefix = f"{indent}{prefix}"
        continuation = " " * len(base_prefix)
        blocks = _markdown_children(item)
        if not blocks:
            self._preview_insert_text(f"{base_prefix}\n")
            return
        rendered_prefix = False
        for child in blocks:
            child_type = str(child.get("type", ""))
            if child_type == "blank_line":
                continue
            inline_nodes = _markdown_children(child)
            if child_type == "list":
                if not rendered_prefix:
                    self._preview_insert_text(f"{base_prefix}\n")
                    rendered_prefix = True
                else:
                    self._preview_insert_text("\n")
                self._render_markdown_list(child, depth=depth + 1)
                continue
            if rendered_prefix:
                self._preview_insert_text(f"\n{continuation}")
            else:
                task_symbol, inline_nodes = _extract_task_marker_from_inline_nodes(inline_nodes)
                if task_symbol is not None:
                    prefix_before_symbol = base_prefix if ordered else indent
                    task_tag = self._create_preview_task_tag(len(self._preview_task_targets))
                    self._preview_insert_text(prefix_before_symbol)
                    self._preview_insert_task_status(task_symbol, task_tag)
                    self._preview_insert_text(" ")
                    display_prefix = f"{prefix_before_symbol}{task_symbol} "
                    continuation = self._task_list_continuation_for_rendered_prefix(
                        prefix_before_symbol,
                        task_symbol,
                    )
                else:
                    display_prefix = base_prefix
                    self._preview_insert_text(display_prefix)
                rendered_prefix = True
            if child_type in {"paragraph", "block_text"}:
                self._render_markdown_inline(inline_nodes, softbreak_prefix=continuation)
            elif child_type == "heading":
                start_index = str(self.preview.index("end-1c"))
                self._render_markdown_inline(inline_nodes, softbreak_prefix=continuation)
                end_index = str(self.preview.index("end-1c"))
                if self.preview.compare(end_index, ">", start_index):
                    level = max(1, min(6, int(_markdown_attrs(child).get("level", 1))))
                    self.preview.tag_add(f"md_h{level}", start_index, end_index)
            elif child_type == "table":
                self._render_markdown_table_preview(child)
            elif child_type == "block_code":
                self._preview_insert_text(str(child.get("raw", "")).rstrip("\n"), ("md_code_block",))
            else:
                fallback = _markdown_node_plain_text(child, list_depth=depth + 1).strip("\n")
                if fallback:
                    self._preview_insert_text(fallback)
        self._preview_insert_text("\n")

    def _render_markdown_list(self, node: dict[str, object], *, depth: int = 0) -> None:
        attrs = _markdown_attrs(node)
        ordered = bool(attrs.get("ordered", False))
        start = 1
        if ordered:
            try:
                start = int(attrs.get("start", 1))
            except (TypeError, ValueError):
                start = 1
            if start < 1:
                start = 1
        for index, item in enumerate(_markdown_children(node), start=start):
            prefix = f"{index}. " if ordered else "• "
            self._render_markdown_list_item(item, depth=depth, prefix=prefix, ordered=ordered)
        if depth == 0:
            self._preview_insert_text("\n")

    def _compact_preview_gap_before_list(self) -> None:
        end_index = str(self.preview.index("end-1c"))
        try:
            if self.preview.compare(end_index, "<", "2.0"):
                return
        except tk.TclError:
            return
        if self.preview.get("end-3c", "end-1c") == "\n\n":
            self.preview.delete("end-2c", "end-1c")

    def _render_markdown_block_quote(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        # Render quoted children through the normal block stream, then prefix
        # every line within the rendered range with "| " and apply md_quote.
        # This preserves inline formatting, links, headings, lists, and (most
        # importantly) interactive task-list checkboxes inside blockquotes.
        children = _markdown_children(node)
        if not children:
            return
        quote_start = str(self.preview.index("end-1c"))
        for child in children:
            self._render_markdown_block(child, compact_before_list=False)
        quote_end = str(self.preview.index("end-1c"))
        while self.preview.compare(quote_end, ">", quote_start) and self.preview.get(
            f"{quote_end}-1c", quote_end
        ) == "\n":
            self.preview.delete(f"{quote_end}-1c", quote_end)
            quote_end = str(self.preview.index("end-1c"))
        if self.preview.compare(quote_end, "<=", quote_start):
            return
        first_line = int(quote_start.split(".")[0])
        last_line = int(quote_end.split(".")[0])
        first_col = int(quote_start.split(".")[1])
        for line_num in range(first_line, last_line + 1):
            line_start_index = (
                f"{first_line}.{first_col}" if line_num == first_line else f"{line_num}.0"
            )
            self.preview.insert(line_start_index, "| ", ("md_quote",))
        self.preview.tag_add("md_quote", quote_start, str(self.preview.index("end-1c")))
        self._preview_insert_text("\n\n")

    def _render_markdown_block_list(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        if compact_before_list:
            self._compact_preview_gap_before_list()
        self._render_markdown_list(node, depth=0)

    def _render_markdown_block_heading(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        start_index = str(self.preview.index("end-1c"))
        self._render_markdown_inline(_markdown_children(node))
        end_index = str(self.preview.index("end-1c"))
        if self.preview.compare(end_index, ">", start_index):
            level = max(1, min(6, int(_markdown_attrs(node).get("level", 1))))
            self.preview.tag_add(f"md_h{level}", start_index, end_index)
            self._preview_insert_text("\n\n")

    def _render_markdown_block_paragraph(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        self._render_markdown_inline(_markdown_children(node))
        self._preview_insert_paragraph_break()

    def _render_markdown_block_code(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        code_text = str(node.get("raw", "")).rstrip("\n")
        if code_text:
            self._preview_insert_text(code_text, ("md_code_block",))
            self._preview_insert_text("\n\n")

    def _render_markdown_block_table(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        table_text = _format_markdown_table(node)
        if table_text:
            self._render_markdown_table_preview(node)
            self._preview_insert_text("\n\n")

    def _render_markdown_block_thematic_break(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        self._preview_insert_text("─" * 28, ("md_hr",))
        self._preview_insert_text("\n\n")

    def _render_html_fragment_preview(self, fragment: str) -> bool:
        renderer = HtmlPreviewRenderer(self)
        try:
            renderer.feed(fragment)
            renderer.close()
        except Exception:
            return False
        return bool(renderer.inserted)

    def _render_markdown_block_html(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        raw_html = str(node.get("raw", ""))
        if self._render_html_fragment_preview(raw_html):
            self._preview_insert_text("\n\n")
            return
        html_text = _html_fragment_to_text(raw_html).strip("\n")
        if html_text:
            self._preview_insert_text(html_text)
            self._preview_insert_text("\n\n")

    def _render_markdown_block_fallback(
        self,
        node: dict[str, object],
        *,
        compact_before_list: bool = True,
    ) -> None:
        children = _markdown_children(node)
        if children:
            self._render_markdown_inline(children)
            self._preview_insert_text("\n\n")

    def _render_markdown_block(self, node: dict[str, object], *, compact_before_list: bool = True) -> None:
        node_type = str(node.get("type", ""))
        if node_type == "blank_line":
            return
        renderer_name = _BLOCK_RENDERERS.get(node_type)
        if renderer_name is None:
            self._render_markdown_block_fallback(node, compact_before_list=compact_before_list)
            return
        renderer = getattr(self, renderer_name)
        renderer(node, compact_before_list=compact_before_list)

    def _render_markdown_chunk(self, text_value: str) -> None:
        projection_blocks = markdown_preview_projection_blocks(text_value)
        for projection_block in projection_blocks:
            if projection_block.leading_blank_lines:
                self._preview_insert_text("\n" * projection_block.leading_blank_lines)
            analysis = analyze_markdown_text(projection_block.text)
            if not analysis.ast:
                self._preview_insert_text(projection_block.text)
                continue
            for node in analysis.ast:
                self._render_markdown_block(node, compact_before_list=projection_block.compact_before_list)
        if not projection_blocks:
            self._preview_insert_text(text_value)

    def _render_markdown_details_section(
        self,
        segment: MarkdownPreviewSegment,
        *,
        section_key: str,
    ) -> None:
        expanded = bool(self._markdown_details_expanded.get(section_key, segment.default_open))
        self._markdown_details_expanded[section_key] = expanded

        summary_tag = self._create_preview_details_tag(section_key)
        summary_start = str(self.preview.index("end-1c"))
        marker = "▾" if expanded else "▸"
        self._preview_insert_text(f"{marker} {segment.summary_text}", ("md_details_summary", summary_tag))
        summary_end = str(self.preview.index("end-1c"))
        self.preview.tag_add("md_details_summary", summary_start, summary_end)
        self._preview_insert_text("\n")

        body_tag = f"md_details_body_{len(self._preview_dynamic_tags)}"
        self._preview_dynamic_tags.append(body_tag)
        body_start = str(self.preview.index("end-1c"))
        if segment.body_text.strip():
            self._render_markdown_source(segment.body_text, path_prefix=f"{section_key}.")
        body_end = str(self.preview.index("end-1c"))
        if self.preview.compare(body_end, ">", body_start):
            self.preview.tag_add("md_details_body", body_start, body_end)
            self.preview.tag_add(body_tag, body_start, body_end)
            self.preview.tag_configure(body_tag, elide=0 if expanded else 1)
        self._preview_details_sections[section_key] = {
            "summary_tag": summary_tag,
            "body_tag": body_tag,
            "expanded": expanded,
        }
        self._preview_insert_text("\n\n")

    def _render_markdown_source(self, text_value: str, *, path_prefix: str = "") -> None:
        details_index = 0
        previous_segment_was_details = False
        for segment in split_markdown_preview_segments(text_value):
            if segment.kind == "markdown":
                segment_text = (
                    consume_one_leading_markdown_gap(segment.text)
                    if previous_segment_was_details
                    else segment.text
                )
                self._render_markdown_chunk(segment_text)
                previous_segment_was_details = False
                continue
            section_key = f"{path_prefix}{details_index}"
            details_index += 1
            self._render_markdown_details_section(segment, section_key=section_key)
            previous_segment_was_details = True

    def _trim_preview_trailing_newlines(self) -> None:
        while True:
            try:
                if self.preview.get("end-2c", "end-1c") != "\n":
                    break
                self.preview.delete("end-2c", "end-1c")
            except tk.TclError:
                break

    def _render_preview_surface(self, *, preview_view_state: tuple[str | None, float | None] | None = None) -> None:
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self._clear_preview_dynamic_state()
        self._render_markdown_source(self.text.get("1.0", "end-1c"))
        self._trim_preview_trailing_newlines()
        self.preview.configure(state="disabled")
        self._restore_preview_view(preview_view_state)

    @staticmethod
    def _line_number_from_index(index: str) -> int:
        try:
            return max(1, int(str(index).split(".", 1)[0]))
        except Exception:
            return 1

    def _source_line_count(self) -> int:
        return self._line_number_from_index(self.text.index("end-1c"))

    def _preview_line_count(self) -> int:
        return self._line_number_from_index(self.preview.index("end-1c"))

    def _source_line_text(self, line_number: int) -> str:
        line_number = max(1, min(int(line_number), self._source_line_count()))
        return self.text.get(f"{line_number}.0", f"{line_number}.end")

    def _live_markdown_overlay_line_range(self, current_line: int) -> tuple[int, int]:
        source_total_lines = max(1, self._source_line_count())
        current_line = max(1, min(int(current_line), source_total_lines))
        min_lines = min(source_total_lines, LIVE_MARKDOWN_EDITOR_MIN_OVERLAY_LINES)
        max_lines = min(source_total_lines, LIVE_MARKDOWN_EDITOR_MAX_OVERLAY_LINES)
        top_source_line = current_line
        bottom_source_line = current_line

        def is_blank_source_line(line_number: int) -> bool:
            return not self._source_line_text(line_number).strip()

        while (bottom_source_line - top_source_line + 1) < max_lines:
            expanded = False
            previous_line = top_source_line - 1
            if previous_line >= 1 and not is_blank_source_line(previous_line):
                top_source_line = previous_line
                expanded = True
            if (bottom_source_line - top_source_line + 1) >= max_lines:
                break
            next_line = bottom_source_line + 1
            if next_line <= source_total_lines and not is_blank_source_line(next_line):
                bottom_source_line = next_line
                expanded = True
            if not expanded:
                break

        while (bottom_source_line - top_source_line + 1) < min_lines and (
            top_source_line > 1 or bottom_source_line < source_total_lines
        ):
            if top_source_line > 1:
                top_source_line -= 1
            if (bottom_source_line - top_source_line + 1) >= min_lines:
                break
            if bottom_source_line < source_total_lines:
                bottom_source_line += 1

        return top_source_line, bottom_source_line

    def _approx_preview_line_for_source_line(self, source_line: int) -> int:
        source_total_lines = max(1, self._source_line_count())
        preview_total_lines = max(1, self._preview_line_count())
        if source_total_lines <= 1 or preview_total_lines <= 1:
            return 1
        clamped_source_line = max(1, min(int(source_line), source_total_lines))
        ratio = (clamped_source_line - 1) / max(1, source_total_lines - 1)
        return 1 + int(round(ratio * max(0, preview_total_lines - 1)))

    def _source_index_for_preview_position(self, x: int, y: int) -> str | None:
        try:
            preview_index = str(self.preview.index(f"@{int(x)},{int(y)}"))
        except tk.TclError:
            return None
        try:
            preview_line_str, preview_col_str = preview_index.split(".", 1)
            preview_line = max(1, int(preview_line_str))
            preview_col = max(0, int(preview_col_str))
        except Exception:
            return None
        source_total_lines = max(1, self._source_line_count())
        preview_total_lines = max(1, self._preview_line_count())
        if preview_total_lines <= 1:
            source_line = 1
        else:
            ratio = (preview_line - 1) / max(1, preview_total_lines - 1)
            source_line = 1 + int(round(ratio * max(0, source_total_lines - 1)))
        source_line = max(1, min(source_line, source_total_lines))
        source_line_text = self.text.get(f"{source_line}.0", f"{source_line}.end")
        source_col = max(0, min(preview_col, len(source_line_text)))
        return f"{source_line}.{source_col}"

    def _move_editor_to_preview_position(self, x: int, y: int) -> None:
        target_index = self._source_index_for_preview_position(x, y)
        if target_index is None:
            return
        self.text.tag_remove(tk.SEL, "1.0", "end")
        self.text.mark_set("anchor", target_index)
        self.text.mark_set(tk.INSERT, target_index)
        self._refresh_live_markdown_editor_overlay()

    def _hide_live_markdown_editor_overlay(self) -> None:
        if self.text.winfo_manager() == "place":
            self.text.place_forget()

    def _refresh_live_markdown_editor_overlay(self) -> None:
        if not self._should_show_live_markdown_preview():
            self._hide_live_markdown_editor_overlay()
            return
        if not self.preview.winfo_manager():
            return
        self.window.update_idletasks()
        current_index = self.text.index(tk.INSERT)
        current_line = self._line_number_from_index(current_index)
        source_total_lines = max(1, self._source_line_count())
        top_source_line, bottom_source_line = self._live_markdown_overlay_line_range(current_line)
        overlay_line_count = max(1, bottom_source_line - top_source_line + 1)
        self.text.configure(height=max(1, overlay_line_count))
        self.text.yview(f"{top_source_line}.0")
        approx_preview_line = self._approx_preview_line_for_source_line(current_line)
        bbox = self.preview.dlineinfo(f"{approx_preview_line}.0")
        preview_height = max(1, int(self.preview.winfo_height()))
        preview_width = max(1, int(self.preview.winfo_width()))
        fallback_line_height = max(1, int(self.base_font.metrics("linespace")))
        line_height = fallback_line_height
        if bbox is None:
            ratio = 0.0 if source_total_lines <= 1 else (current_line - 1) / max(1, source_total_lines - 1)
            anchor_y = int(round(ratio * max(0, preview_height - fallback_line_height)))
        else:
            anchor_y = int(bbox[1])
            line_height = max(1, int(bbox[3]))
        overlay_height = max(int(self.text.winfo_reqheight()), (overlay_line_count * line_height) + 18)
        current_line_offset = max(0, current_line - top_source_line)
        overlay_y = anchor_y - (current_line_offset * line_height) - LIVE_MARKDOWN_EDITOR_EDGE_PAD_PX
        overlay_y = max(0, min(int(overlay_y), max(0, preview_height - overlay_height)))
        self.text.place(x=0, y=overlay_y, width=preview_width, height=min(preview_height, overlay_height))
        self.text.lift()

    def _on_text_cursor_activity(self, _event: tk.Event) -> None:
        self._refresh_live_markdown_editor_overlay()

    def _bind_resize_edge_events(self, widgets: tuple[tk.Widget, ...]) -> None:
        for widget in widgets:
            try:
                self._resize_cursor_defaults[widget] = str(widget.cget("cursor"))
            except tk.TclError:
                self._resize_cursor_defaults[widget] = ""
            widget.bind("<Motion>", self._on_resize_edge_motion, add="+")
            widget.bind("<Leave>", self._on_resize_edge_leave, add="+")
            widget.bind("<ButtonPress-1>", self._on_resize_edge_press, add="+")
            widget.bind("<B1-Motion>", self._resize_motion, add="+")
            widget.bind("<ButtonRelease-1>", self._resize_stop, add="+")

    def _resize_edge_for_root_position(self, x_root: int, y_root: int) -> str | None:
        if not self.is_collapsed and not self.controls_visible:
            return None
        try:
            width = int(self.window.winfo_width())
            height = int(self.window.winfo_height())
            local_x = int(x_root) - int(self.window.winfo_rootx())
            local_y = int(y_root) - int(self.window.winfo_rooty())
        except (tk.TclError, ValueError, TypeError):
            return None
        if width <= 0 or height <= 0:
            return None
        hit = int(RESIZE_EDGE_HIT_PX)
        horizontal_candidates: list[tuple[int, str]] = []
        vertical_candidates: list[tuple[int, str]] = []
        if local_x <= hit:
            horizontal_candidates.append((max(0, local_x), "w"))
        if width - local_x <= hit:
            horizontal_candidates.append((max(0, width - local_x), "e"))
        if not self.is_collapsed:
            if local_y <= hit:
                vertical_candidates.append((max(0, local_y), "n"))
            if height - local_y <= hit:
                vertical_candidates.append((max(0, height - local_y), "s"))
        if horizontal_candidates and vertical_candidates:
            vertical_edge = min(vertical_candidates, key=lambda item: item[0])[1]
            horizontal_edge = min(horizontal_candidates, key=lambda item: item[0])[1]
            return f"{vertical_edge}{horizontal_edge}"
        candidates = horizontal_candidates + vertical_candidates
        if not candidates:
            return None
        return min(candidates, key=lambda item: item[0])[1]

    def _resize_edge_for_event(self, event: tk.Event) -> str | None:
        try:
            widget = event.widget
            x_root = int(widget.winfo_rootx()) + int(event.x)
            y_root = int(widget.winfo_rooty()) + int(event.y)
        except (AttributeError, tk.TclError, ValueError, TypeError):
            x_root = getattr(event, "x_root", None)
            y_root = getattr(event, "y_root", None)
        return self._resize_edge_for_root_position(x_root, y_root)

    @staticmethod
    def _resize_cursor_for_edge(edge: str | None) -> str:
        if edge in {"nw", "se"}:
            return "size_nw_se"
        if edge in {"ne", "sw"}:
            return "size_ne_sw"
        if edge in {"w", "e"}:
            return "size_we"
        if edge in {"n", "s"}:
            return "size_ns"
        return ""

    def _restore_resize_cursor(self, widget: tk.Widget) -> None:
        try:
            widget.configure(cursor=self._resize_cursor_defaults.get(widget, ""))
        except tk.TclError:
            pass

    def _on_resize_edge_motion(self, event: tk.Event) -> None:
        if self.resize_origin:
            return
        edge = self._resize_edge_for_event(event)
        cursor = self._resize_cursor_for_edge(edge)
        try:
            event.widget.configure(cursor=cursor or self._resize_cursor_defaults.get(event.widget, ""))
        except tk.TclError:
            pass

    def _on_resize_edge_leave(self, event: tk.Event) -> None:
        if not self.resize_origin:
            self._restore_resize_cursor(event.widget)

    def _on_resize_edge_press(self, event: tk.Event) -> str | None:
        edge = self._resize_edge_for_event(event)
        if edge is None:
            return None
        self._resize_start(event, edge)
        return "break"

    def _place_resize_grips(self, corners: tuple[str, ...]) -> None:
        for corner, grip in self.resize_grips.items():
            if grip.winfo_manager():
                grip.place_forget()
            if corner not in corners:
                continue
            if corner == "nw":
                grip.place(relx=0.0, rely=0.0, x=2, y=2, anchor="nw")
            elif corner == "ne":
                grip.place(relx=1.0, rely=0.0, x=-2, y=2, anchor="ne")
            elif corner == "sw":
                grip.place(relx=0.0, rely=1.0, x=2, y=-2, anchor="sw")
            elif corner == "se":
                grip.place(relx=1.0, rely=1.0, x=-2, y=-2, anchor="se")

    def _apply_widget_visibility(self) -> None:
        if self.is_collapsed:
            self._hide_button_hint()
            if self.text.winfo_manager():
                if self.text.winfo_manager() == "pack":
                    self.text.pack_forget()
                else:
                    self.text.place_forget()
            if self.preview.winfo_manager():
                self.preview.pack_forget()
            if self.button_bar.winfo_manager():
                self.button_bar.pack_forget()
            if not self.title.winfo_manager():
                self.title.pack(side="left", fill="x", expand=True, padx=(8, 8))
            self._place_resize_grips(())
            return

        view_state = self._note_view_state()
        show_nonediting_preview = view_state.should_show_nonediting_preview()
        show_live_markdown_preview = self._should_show_live_markdown_preview()
        if show_nonediting_preview or show_live_markdown_preview:
            if self.text.winfo_manager() == "pack":
                self.text.pack_forget()
            if not self.preview.winfo_manager():
                self.preview.pack(fill="both", expand=True)
            self._render_preview_surface()
            if show_live_markdown_preview:
                self._refresh_live_markdown_editor_overlay()
            else:
                self._hide_live_markdown_editor_overlay()
        else:
            if self.preview.winfo_manager():
                self.preview.pack_forget()
            self._hide_live_markdown_editor_overlay()
            if not self.text.winfo_manager():
                self.text.pack(fill="both", expand=True)

        if self.title.winfo_manager():
            self.title.pack_forget()

        if self.controls_visible:
            if not self.button_bar.winfo_manager():
                self.button_bar.pack(side="right", padx=4, pady=3)
            self._place_resize_grips(())
        else:
            self._hide_button_hint()
            if self.button_bar.winfo_manager():
                self.button_bar.pack_forget()
            self._place_resize_grips(())

    def _enforce_nonediting_preview_visual_state(self) -> None:
        view_state = self._note_view_state()
        if not view_state.should_show_nonediting_preview():
            return
        if view_state.should_force_nonediting_controls_hidden():
            self._enter_nonediting_preview_intent(
                active_preview=view_state.active_preview_mode_active,
                passive_reopen=view_state.passive_header_reopen_active,
                clear_hidden_selection=False,
                cancel_text_focus=False,
            )
        if self.app.last_active_note_id != self.note_id:
            return
        try:
            if self.window.focus_get() is self.text:
                self.window.focus_force()
        except tk.TclError:
            return

    def _apply_visual_state(self, *, resize_window: bool = True) -> None:
        self._enforce_nonediting_preview_visual_state()
        self.header.configure(height=self._current_header_height())
        self._apply_widget_visibility()
        self._refresh_header_text()
        if resize_window:
            self.window.update_idletasks()
            width = int(max(MIN_WIDTH, self.window.winfo_width()))
            x = int(self.window.winfo_x())
            y = int(self.window.winfo_y())
            body_height = 0 if self.is_collapsed else max(MIN_BODY_HEIGHT, int(self.body_height))
            target_height = body_height + self._current_header_height() + WINDOW_FRAME_PADDING
            self._set_window_geometry(width, target_height, x, y)
        self._apply_theme_colors()
        self._refresh_live_markdown_editor_overlay()

    def _apply_os_window_traits(self) -> None:
        if getattr(self, "resident_hidden", False):
            return
        try:
            hwnd = get_tk_root_window(self.window)
            if window_is_visible_shell_managed_cloak(hwnd):
                self.shell_cover_streak = 0
                self.desktop_override_streak = 0
                self.desktop_override_active = False
                self._refresh_header_text()
                return
            apply_window_traits_base(hwnd)
            if not getattr(self, "read_only", False):
                shell32.DragAcceptFiles(wintypes.HWND(hwnd), True)
            self._ensure_native_minimize_block(hwnd)
            set_dwm_bool_attribute(hwnd, DWMWA_EXCLUDED_FROM_PEEK, True)
            set_dwm_bool_attribute(hwnd, DWMWA_CLOAK, False)
            self.pinned_desktops = try_pin_window_to_all_desktops(hwnd)
            self.desktop_override_streak = 0
            self.desktop_override_active = False
            self._apply_window_layer(save=False, hwnd=hwnd)
        except Exception:
            self.pinned_desktops = False
        self._refresh_header_text()

    def _ensure_native_minimize_block(self, hwnd: int | None = None) -> None:
        if self._native_wndproc is not None:
            return
        if hwnd is None:
            hwnd = get_tk_root_window(self.window)
        self._native_prev_wndproc = int(_get_window_long(hwnd, GWL_WNDPROC))
        prev_proc = self._native_prev_wndproc

        def _local_wndproc(h_wnd: int, message: int, w_param: int, l_param: int) -> int:
            try:
                if message == WM_QUERYENDSESSION:
                    flush = getattr(self.app, "flush_pending_save", None)
                    if callable(flush):
                        flush(reason="WM_QUERYENDSESSION")
                    return 1
                if message == WM_ENDSESSION:
                    if int(w_param):
                        flush = getattr(self.app, "flush_pending_save", None)
                        if callable(flush):
                            flush(reason="WM_ENDSESSION")
                    return 0
                if message == WM_DROPFILES:
                    self._handle_native_file_drop(int(w_param))
                    return 0
                if message == WM_SYSCOMMAND and (int(w_param) & 0xFFF0) == SC_MINIMIZE:
                    self._schedule_window_callback(0, self.ensure_visible, key="ensure_visible")
                    return 0
                if message == WM_SIZE and int(w_param) == SIZE_MINIMIZED:
                    self._schedule_window_callback(0, self.ensure_visible, key="ensure_visible")
                    return 0
            except Exception:
                pass
            return int(
                user32.CallWindowProcW(
                    ctypes.c_void_p(prev_proc),
                    h_wnd,
                    message,
                    w_param,
                    l_param,
                )
            )

        self._native_wndproc = WNDPROC(_local_wndproc)
        new_proc = ctypes.cast(self._native_wndproc, ctypes.c_void_p).value
        if new_proc is None:
            self._native_wndproc = None
            self._native_prev_wndproc = None
            return
        _set_window_long(hwnd, GWL_WNDPROC, _LONG_PTR(int(new_proc)))

    def _apply_window_layer(self, *, save: bool = True, hwnd: int | None = None) -> None:
        if hwnd is None:
            hwnd = get_tk_root_window(self.window)
        if self.layer_mode == "over":
            self.desktop_override_active = False
            self.window.attributes("-topmost", True)
            apply_window_layer(hwnd, self.layer_mode)
        elif self.desktop_override_active:
            self._apply_under_desktop_override(hwnd)
        else:
            self.window.attributes("-topmost", False)
            apply_window_layer(hwnd, self.layer_mode)
        self._configure_title_button_visual(self.btn_layer, "toggle_layer", self._layer_button_label())
        self._refresh_header_text()
        if save:
            self.app.schedule_save()

    def _apply_under_desktop_override(self, hwnd: int) -> None:
        # Keep UND notes visible on the desktop without leaving them permanently topmost.
        self.last_desktop_override_apply_at = time.monotonic()
        self.window.attributes("-topmost", True)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        self.window.attributes("-topmost", False)
        user32.SetWindowPos(hwnd, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        self._schedule_idle_window_callback(
            self._lift_for_desktop_override_if_still_needed,
            key="desktop_override_lift",
        )

    def _promote_for_activation(self) -> None:
        try:
            hwnd = get_tk_root_window(self.window)
        except tk.TclError:
            return
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED
        try:
            if self.layer_mode == "over":
                self.desktop_override_active = False
                self.window.attributes("-topmost", True)
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
            elif self.desktop_override_active:
                self._apply_under_desktop_override(hwnd)
            else:
                self.window.attributes("-topmost", False)
                user32.SetWindowPos(hwnd, HWND_TOP, 0, 0, 0, 0, flags)
        except Exception:
            return

    def _desktop_override_reapply_due(self) -> bool:
        elapsed_ms = (time.monotonic() - self.last_desktop_override_apply_at) * 1000.0
        return elapsed_ms >= DESKTOP_OVERRIDE_REAPPLY_MIN_INTERVAL_MS

    def _lift_for_desktop_override_if_still_needed(self) -> None:
        if self.layer_mode != "under" or not self.desktop_override_active:
            return
        try:
            self.window.lift()
        except tk.TclError:
            return

    def _sync_desktop_override(
        self,
        desktop_shell_active: bool,
        *,
        shell_covered: bool = False,
        hwnd: int | None = None,
    ) -> bool:
        if self.layer_mode != "under":
            self.desktop_override_streak = 0
            target = False
        elif self.pinned_desktops:
            self.desktop_override_streak = 0
            if not self.desktop_override_active:
                return False
            self.desktop_override_active = False
            self._apply_window_layer(save=False, hwnd=hwnd)
            return True
        elif self._should_preserve_desktop_override_for_app_focus(desktop_shell_active):
            self.desktop_override_streak = DESKTOP_OVERRIDE_STREAK_REQUIRED
            return False
        else:
            if desktop_shell_active:
                self.desktop_override_streak = min(
                    DESKTOP_OVERRIDE_STREAK_REQUIRED,
                    self.desktop_override_streak + 1,
                )
            else:
                self.desktop_override_streak = 0
            target = bool(desktop_shell_active) and (
                self.desktop_override_active
                or (
                    bool(shell_covered)
                    and self.desktop_override_streak >= DESKTOP_OVERRIDE_STREAK_REQUIRED
                )
            )
        if self.desktop_override_active == target:
            return False
        self.desktop_override_active = target
        self._apply_window_layer(save=False, hwnd=hwnd)
        return True

    def _should_preserve_desktop_override_for_app_focus(self, desktop_shell_active: bool) -> bool:
        return (
            not desktop_shell_active
            and self.desktop_override_active
            and self.app.focus_inside_any_note()
        )

    def _reapply_under_layer_after_focus_change(self) -> None:
        if self.layer_mode != "under":
            return
        try:
            hwnd = get_tk_root_window(self.window)
        except tk.TclError:
            return
        desktop_active = desktop_shell_is_foreground()
        shell_covered = desktop_shell_covers_window(hwnd)
        if desktop_active:
            if shell_covered:
                self.desktop_override_streak = min(
                    DESKTOP_OVERRIDE_STREAK_REQUIRED,
                    self.desktop_override_streak + 1,
                )
            elif not self.desktop_override_active:
                self.desktop_override_streak = 0
            return
        if self._should_preserve_desktop_override_for_app_focus(desktop_active):
            return
        if self._sync_desktop_override(
            desktop_active,
            shell_covered=shell_covered,
            hwnd=hwnd,
        ):
            return
        self._apply_window_layer(save=False, hwnd=hwnd)

    def _belongs_to_note(self, widget: tk.Misc | None) -> bool:
        while widget is not None:
            if widget == self.window:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _focus_inside_note(self) -> bool:
        try:
            return self._belongs_to_note(self.window.focus_get())
        except tk.TclError:
            return False

    def _focus_text_if_needed(self) -> None:
        if self.is_collapsed:
            return
        if self.app.last_active_note_id != self.note_id:
            return
        if not self._focus_inside_note():
            return
        if self.window.focus_get() is self.text:
            return
        self._clear_nonediting_preview_intent()
        try:
            self.text.focus_set()
        except tk.TclError:
            return

    def _is_interactively_active(self) -> bool:
        return self.app.last_active_note_id == self.note_id and self._focus_inside_note()

    def _sync_focus_state(self) -> None:
        self.last_focus_transition_at = time.monotonic()
        self.shell_cover_streak = 0
        focus_inside = self._focus_inside_note()
        if getattr(self, "read_only", False):
            if focus_inside:
                self._preview_dismiss_armed = True
            elif self._preview_dismiss_armed:
                self.app.dismiss_archived_note_preview(self)
            return
        if self.pending_header_click_activation and self.drag_origin is not None:
            if not focus_inside and not self.is_collapsed:
                self.hide_controls()
            return
        if focus_inside:
            self.app.clear_note_reactivation()
            self.app.mark_note_active(self.note_id)
            view_state = self._note_view_state(include_preview_eligibility=False)
            if view_state.has_explicit_nonediting_preview_intent() and not view_state.is_collapsed:
                if self.controls_visible:
                    self.hide_controls()
                try:
                    if self.window.focus_get() is self.text:
                        self.window.focus_force()
                except tk.TclError:
                    pass
                return
            if not self.is_collapsed:
                self.show_controls()
            return
        if not self.is_collapsed:
            self.hide_controls()
        if self.layer_mode == "under":
            self._schedule_window_callback(
                0,
                self._reapply_under_layer_after_focus_change,
                key="reapply_under_layer_after_focus_change",
            )

    def _run_scheduled_focus_sync(self) -> None:
        self._focus_sync_after_id = None
        self._sync_focus_state()

    def _schedule_focus_sync(self) -> None:
        if self._focus_sync_after_id is not None:
            _safe_tk(self.window.after_cancel, self._focus_sync_after_id)
        self._focus_sync_after_id = _safe_tk(self.window.after_idle, self._run_scheduled_focus_sync)

    def _run_scheduled_window_callback(self, callback, after_id: str | None, *, key: str | None = None) -> None:
        if key is not None and self._trait_after_ids_by_key.get(key) == after_id:
            self._trait_after_ids_by_key.pop(key, None)
        if after_id in self._trait_after_ids:
            self._trait_after_ids.remove(after_id)
        callback()

    def _cancel_tracked_window_callback(self, key: str) -> None:
        after_id = self._trait_after_ids_by_key.pop(key, None)
        if after_id is None:
            return
        _safe_tk(self.window.after_cancel, after_id)
        if after_id in self._trait_after_ids:
            self._trait_after_ids.remove(after_id)

    def _schedule_window_callback(self, delay_ms: int, callback, *, key: str | None = None) -> str | None:
        if key is not None:
            self._cancel_tracked_window_callback(key)
        holder: dict[str, str | None] = {"id": None}

        def _wrapped() -> None:
            self._run_scheduled_window_callback(callback, holder["id"], key=key)

        after_id = _safe_tk(self.window.after, delay_ms, _wrapped)
        if after_id is None:
            return None
        holder["id"] = after_id
        self._trait_after_ids.append(after_id)
        if key is not None:
            self._trait_after_ids_by_key[key] = after_id
        return after_id

    def _schedule_idle_window_callback(self, callback, *, key: str | None = None) -> str | None:
        if key is not None:
            self._cancel_tracked_window_callback(key)
        holder: dict[str, str | None] = {"id": None}

        def _wrapped() -> None:
            self._run_scheduled_window_callback(callback, holder["id"], key=key)

        after_id = _safe_tk(self.window.after_idle, _wrapped)
        if after_id is None:
            return None
        holder["id"] = after_id
        self._trait_after_ids.append(after_id)
        if key is not None:
            self._trait_after_ids_by_key[key] = after_id
        return after_id

    def _cancel_pending_focus_work(self) -> None:
        if self._focus_sync_after_id is not None:
            _safe_tk(self.window.after_cancel, self._focus_sync_after_id)
            self._focus_sync_after_id = None
        self._cancel_pending_text_focus()

    def _cancel_pending_text_focus(self) -> None:
        if self._text_focus_after_id is not None:
            _safe_tk(self.window.after_cancel, self._text_focus_after_id)
            self._text_focus_after_id = None
            self._text_focus_after_mode = None

    def _activate_note(self, event: tk.Event) -> str | None:
        if event.widget is self.preview and not self._should_show_live_markdown_preview():
            link_target = self._preview_link_target_at(getattr(event, "x", 0), getattr(event, "y", 0))
            if link_target is not None:
                return self._handle_preview_link_click(event, link_target)
            if not getattr(self, "read_only", False):
                task_ordinal = self._preview_task_ordinal_at(getattr(event, "x", 0), getattr(event, "y", 0))
                if task_ordinal is not None:
                    return self._toggle_preview_task(task_ordinal)
            section_key = self._preview_details_section_at(getattr(event, "x", 0), getattr(event, "y", 0))
            if section_key is not None:
                return self._toggle_preview_details(section_key)
        if getattr(self, "read_only", False):
            return "break"
        was_interactively_active = self._is_interactively_active()
        reactivate_from_external_focus = self.app.should_reactivate_note_click()
        self.app.mark_note_active(self.note_id)
        if reactivate_from_external_focus:
            self.app.clear_note_reactivation()
        if not self.is_collapsed:
            self.show_controls()
        else:
            return None
        if event.widget is self.text:
            if reactivate_from_external_focus or not was_interactively_active:
                self._schedule_text_focus_force()
            return
        if event.widget is self.preview:
            if self._should_show_live_markdown_preview():
                self._move_editor_to_preview_position(getattr(event, "x", 0), getattr(event, "y", 0))
            self._schedule_text_focus_force()
            return None
        if event.widget in self.title_buttons:
            return
        self._schedule_text_focus_if_needed()

    def _on_text_modified(self, _event: tk.Event) -> None:
        if self.text.edit_modified():
            self.text.edit_modified(False)
            if self._suppress_modified_processing:
                self._consume_pending_preview_view_state()
                return
            self._apply_text_change_side_effects(
                preview_view_state=self._consume_pending_preview_view_state(),
            )

    def _hotkey_return(self, _event: tk.Event) -> str | None:
        return self._insert_newline_or_continue_list()

    def _hotkey_backspace(self, _event: tk.Event) -> str | None:
        return self._backspace_markdown_list_structure()

    def _hotkey_tab(self, _event: tk.Event) -> str | None:
        return self._indent_selected_lines()

    def _hotkey_shift_tab(self, _event: tk.Event) -> str:
        return self._outdent_selected_lines()

    def _hotkey_hide_controls(self, _event: tk.Event) -> str:
        if getattr(self, "read_only", False):
            self.app.dismiss_archived_note_preview(self)
            return "break"
        self.hide_controls()
        return "break"

    @staticmethod
    def _shortcut_action_for_keypress(keysym: str, keycode: int, state: int = 0) -> str | None:
        key = (keysym or "").lower()
        code = int(keycode)
        state_value = int(state)
        if state_value & CONTROL_SHORTCUT_SUPPRESSED_MODIFIER_MASK:
            return None
        shift_pressed = bool(state_value & SHIFT_STATE_MASK)
        for shortcut_spec in CONTROL_SHORTCUT_SPECS:
            if shortcut_spec.shift is not None and shortcut_spec.shift != shift_pressed:
                continue
            if key in shortcut_spec.keysyms or code in shortcut_spec.keycodes:
                return shortcut_spec.action
        return None

    @staticmethod
    def _text_control_action_for_keypress(keysym: str, keycode: int, state: int = 0) -> str | None:
        key = (keysym or "").lower()
        code = int(keycode)
        state_value = int(state)
        if state_value & CONTROL_SHORTCUT_SUPPRESSED_MODIFIER_MASK:
            return None
        shift_pressed = bool(state_value & SHIFT_STATE_MASK)
        for shortcut_spec in TEXT_CONTROL_SHORTCUT_SPECS:
            if shortcut_spec.shift is not None and shortcut_spec.shift != shift_pressed:
                continue
            if key in shortcut_spec.keysyms or code in shortcut_spec.keycodes:
                return shortcut_spec.action
        return None

    def _hotkey_control_keypress(self, event: tk.Event) -> str | None:
        action = self._shortcut_action_for_keypress(
            str(getattr(event, "keysym", "")),
            int(event.keycode),
            int(event.state),
        )
        if action in NOTE_COMMANDS_BY_ACTION:
            return self._handle_note_command_event(action)
        text_action = self._text_control_action_for_keypress(
            str(getattr(event, "keysym", "")),
            int(event.keycode),
            int(event.state),
        )
        if text_action is not None and self._control_text_action_event_targets_editor(event):
            return self._handle_text_control_action(text_action)
        return None

    def _control_text_action_event_targets_editor(self, event: tk.Event) -> bool:
        return getattr(event, "widget", self.text) is self.text

    def _handle_text_control_action(self, action: str) -> str | None:
        if action == "word_left":
            return self._move_cursor_by_markdown_word(direction=-1, extend_selection=False)
        if action == "word_right":
            return self._move_cursor_by_markdown_word(direction=1, extend_selection=False)
        if action == "select_word_left":
            return self._move_cursor_by_markdown_word(direction=-1, extend_selection=True)
        if action == "select_word_right":
            return self._move_cursor_by_markdown_word(direction=1, extend_selection=True)
        if action == "document_start":
            return self._move_cursor_document_edge(edge="start", extend_selection=False)
        if action == "document_end":
            return self._move_cursor_document_edge(edge="end", extend_selection=False)
        if action == "select_document_start":
            return self._move_cursor_document_edge(edge="start", extend_selection=True)
        if action == "select_document_end":
            return self._move_cursor_document_edge(edge="end", extend_selection=True)
        if action == "delete_word_forward":
            return self._delete_by_markdown_word(direction=1)
        if action == "delete_word_backward":
            return self._delete_by_markdown_word(direction=-1)
        return None

    def _hotkey_toggle_collapsed(self, _event: tk.Event) -> str:
        self.toggle_collapsed()
        return "break"

    def _save_now(self) -> None:
        self.app.save_now()

    def _import_file(self) -> None:
        self.app.prompt_import_from_file(parent_window=self.window)

    def _export_note(self) -> None:
        self.app.prompt_export_note(self, parent_window=self.window)

    def _export_all_notes(self) -> None:
        self.app.prompt_export_all_notes(parent_window=self.window)

    def _restore_backup_copy(self) -> None:
        self.app.prompt_restore_backup_copy(parent_window=self.window)

    def _open_menu(self, event: tk.Event) -> str:
        self._refresh_context_menu_state()
        self._menu.tk_popup(event.x_root, event.y_root)
        self._menu.grab_release()
        return "break"

    def _command_context(self, *, include_clipboard: bool = False) -> NoteCommandContext:
        try:
            can_undo = bool(self.text.edit("canundo"))
        except tk.TclError:
            can_undo = False
        try:
            can_redo = bool(self.text.edit("canredo"))
        except tk.TclError:
            can_redo = False
        clipboard_has_pasteable_content = self._clipboard_has_pasteable_content() if include_clipboard else None
        return NoteCommandContext(
            mode=self._note_mode(),
            can_edit_text=self._can_edit_text(),
            read_only=getattr(self, "read_only", False),
            can_undo=can_undo,
            can_redo=can_redo,
            can_reopen=bool(self.app.closed_notes),
            editor_has_selection=self._has_text_selection(),
            preview_has_selection=self._has_preview_selection(),
            clipboard_has_pasteable_content=clipboard_has_pasteable_content,
        )

    def _command_decision(self, action: str, *, include_clipboard: bool = False) -> NoteCommandDecision:
        return NoteCommandPolicy.evaluate(action, self._command_context(include_clipboard=include_clipboard))

    @staticmethod
    def _menu_state_for_decision(decision: NoteCommandDecision) -> str:
        return tk.NORMAL if decision.enabled else tk.DISABLED

    def _refresh_context_menu_state(self) -> None:
        command_context = self._command_context()
        indexed_actions = {
            "reopen": "reopen_closed",
            "undo": "undo",
            "redo": "redo",
            "cut": "cut",
            "copy": "copy",
            "paste": "paste",
            "select_all": "select_all",
            "link": "link",
            "image": "image",
        }
        for menu_index_key, action in indexed_actions.items():
            decision = NoteCommandPolicy.evaluate(action, command_context)
            self._menu.entryconfigure(
                self._menu_indices[menu_index_key],
                state=self._menu_state_for_decision(decision),
            )
        self._menu.entryconfigure(
            self._menu_indices["collapse"],
            label=self._menu_label_for_action(
                "toggle_collapsed",
                base_label=("Expand note" if self.is_collapsed else "Collapse note"),
            ),
        )
        self._menu.entryconfigure(
            self._menu_indices["layer"],
            label=self._menu_label_for_action(
                "toggle_layer",
                base_label=("Layer: OVER" if self.layer_mode == "over" else "Layer: UNDER"),
            ),
        )
        self._menu.entryconfigure(
            self._menu_indices["color"],
            label=self._menu_label_for_action(
                "next_color",
                base_label=f"Next color ({self.app.note_themes[self.theme_id]['short']})",
            ),
        )

    def _selection_or_word_range(self) -> tuple[str, str] | None:
        try:
            start = self.text.index("sel.first")
            end = self.text.index("sel.last")
            if not self.text.compare(start, "==", end):
                return start, end
        except tk.TclError:
            pass
        cursor_offset = self._char_offset(self.text.index(tk.INSERT))
        text_value = self._raw_text()
        if cursor_offset >= len(text_value) or not self._is_markdown_word_char(text_value, cursor_offset):
            return None
        word_range = self._markdown_word_range_at_offset(cursor_offset)
        if word_range is None:
            return None
        start_offset, end_offset = word_range
        return self._offset_to_index(start_offset), self._offset_to_index(end_offset)

    def _can_edit_text(self) -> bool:
        return not self.is_collapsed and not getattr(self, "read_only", False)

    def _focus_text_for_edit_action(self) -> bool:
        if not self._can_edit_text():
            return False
        self._cancel_pending_text_focus()
        self.app.mark_note_active(self.note_id)
        if self._note_view_state(include_preview_eligibility=False).needs_editor_reentry():
            self._enter_editor_intent()
            self._apply_visual_state(resize_window=True)
        try:
            self.text.focus_set()
        except tk.TclError:
            return False
        return True

    def _has_text_selection(self) -> bool:
        try:
            return bool(self.text.tag_ranges(tk.SEL))
        except tk.TclError:
            return False

    def _has_preview_selection(self) -> bool:
        try:
            return self._preview_is_mapped() and bool(self.preview.tag_ranges(tk.SEL))
        except tk.TclError:
            return False

    def _preview_selection_text(self) -> str | None:
        if not self._has_preview_selection():
            return None
        try:
            start = self.preview.index("sel.first")
            end = self.preview.index("sel.last")
        except tk.TclError:
            return None
        selected_text = TextWidgetSelectionService.visible_text_range(self.preview, start, end)
        return selected_text if selected_text else None

    def _copy_text_to_clipboard(self, text_value: str) -> None:
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(text_value)

    def _select_all_preview_text(self) -> bool:
        try:
            if not self.preview.winfo_manager():
                return False
            self.text.tag_remove(tk.SEL, "1.0", "end")
            self.preview.tag_remove(tk.SEL, "1.0", "end")
            self.preview.tag_add(tk.SEL, "1.0", "end-1c")
            self.preview.mark_set(tk.INSERT, "1.0")
            self.preview.see("1.0")
        except tk.TclError:
            return False
        return True

    def _explicit_selection_offsets(self) -> tuple[int, int] | None:
        selected = TextWidgetSelectionService.explicit_selection_offsets(self.text)
        if selected is None:
            return None
        start_offset, end_offset = selected
        if not self._text_slice(start_offset, end_offset):
            return None
        return start_offset, end_offset

    def _active_selection_edge_offset(self, *, direction: int) -> int | None:
        return TextWidgetSelectionService.active_selection_edge_offset(self.text, direction=direction)

    def _selection_or_word_offsets(self) -> tuple[int, int] | None:
        selected = self._selection_or_word_range()
        if selected is None:
            return None
        start, end = selected
        start_offset = self._char_offset(start)
        end_offset = self._char_offset(end)
        if not self._text_slice(start_offset, end_offset):
            return None
        return start_offset, end_offset

    def _raw_text(self) -> str:
        return self.text.get("1.0", "end-1c")

    def _text_slice(self, start_offset: int, end_offset: int) -> str:
        text_value = self._raw_text()
        clamped_start = max(0, min(start_offset, len(text_value)))
        clamped_end = max(0, min(end_offset, len(text_value)))
        return text_value[clamped_start:clamped_end]

    @contextlib.contextmanager
    def _atomic_text_edit(self):
        # Group a sequence of self.text edits into one undo unit so a single
        # Ctrl+Z reverses the whole semantic operation. Without this, a
        # delete+insert pair becomes two undo steps and the first Ctrl+Z
        # leaves the user with their selected text deleted.
        outer = self._atomic_text_edit_depth == 0
        self._atomic_text_edit_depth += 1
        previous_autoseparators = True
        if outer:
            try:
                previous_autoseparators = bool(int(self.text.cget("autoseparators")))
            except (tk.TclError, ValueError):
                previous_autoseparators = True
            try:
                self.text.edit_separator()
            except tk.TclError:
                pass
            if previous_autoseparators:
                _safe_tk(self.text.config, autoseparators=False)
        try:
            yield
        finally:
            self._atomic_text_edit_depth -= 1
            if outer:
                if previous_autoseparators:
                    _safe_tk(self.text.config, autoseparators=True)
                _safe_tk(self.text.edit_separator)

    def _replace_offsets(
        self,
        start_offset: int,
        end_offset: int,
        replacement: str,
        *,
        select_inner: tuple[int, int] | None = None,
        cursor_inner_offset: int | None = None,
    ) -> None:
        start_index = self._offset_to_index(start_offset)
        end_index = self._offset_to_index(end_offset)
        with self._atomic_text_edit():
            self.text.delete(start_index, end_index)
            self.text.insert(start_index, replacement)
        self.text.tag_remove(tk.SEL, "1.0", "end")
        if select_inner is not None:
            inner_start, inner_end = select_inner
            select_start = self._offset_to_index(start_offset + inner_start)
            select_end = self._offset_to_index(start_offset + inner_end)
            self.text.tag_add(tk.SEL, select_start, select_end)
            self.text.mark_set(tk.INSERT, select_end)
            self.text.see(select_end)
            return
        if cursor_inner_offset is None:
            cursor_inner_offset = len(replacement)
        cursor_index = self._offset_to_index(start_offset + cursor_inner_offset)
        self.text.mark_set(tk.INSERT, cursor_index)
        self.text.see(cursor_index)

    def _finalize_markdown_edit(self) -> None:
        self.text.focus_set()
        self._refresh_live_markdown_editor_overlay()

    @staticmethod
    def _same_marker_wrapper_boundary_is_clean(
        text_value: str,
        prefix: str,
        suffix: str,
        outer_start: int,
        outer_end: int,
    ) -> bool:
        if prefix != suffix or len(set(prefix)) != 1:
            return True
        marker = prefix[0]
        if outer_start > 0 and text_value[outer_start - 1] == marker:
            return False
        if outer_end < len(text_value) and text_value[outer_end] == marker:
            return False
        return True

    def _surrounding_wrapper_range(
        self,
        start_offset: int,
        end_offset: int,
        prefix: str,
        suffix: str,
        *,
        strict_same_marker_boundary: bool = False,
    ) -> tuple[int, int] | None:
        if start_offset < len(prefix):
            return None
        if self._text_slice(start_offset - len(prefix), start_offset) != prefix:
            return None
        if self._text_slice(end_offset, end_offset + len(suffix)) != suffix:
            return None
        if strict_same_marker_boundary and prefix == suffix and len(set(prefix)) == 1:
            text_value = self._raw_text()
            outer_start = start_offset - len(prefix)
            outer_end = end_offset + len(suffix)
            if not self._same_marker_wrapper_boundary_is_clean(text_value, prefix, suffix, outer_start, outer_end):
                return None
        return start_offset - len(prefix), end_offset + len(suffix)

    def _surrounding_multiline_wrapper_range(
        self,
        start_offset: int,
        end_offset: int,
        prefix: str,
        suffix: str,
        *,
        strict_same_marker_boundary: bool = False,
    ) -> tuple[int, int, int, int] | None:
        text_value = self._raw_text()
        prefix_starts: list[int] = []
        cursor = 0
        while cursor < start_offset:
            prefix_start = text_value.find(prefix, cursor, start_offset)
            if prefix_start < 0:
                break
            prefix_starts.append(prefix_start)
            cursor = prefix_start + 1
        for prefix_start in reversed(prefix_starts):
            inner_start = prefix_start + len(prefix)
            if inner_start > start_offset:
                continue
            suffix_start = text_value.find(suffix, end_offset)
            while suffix_start >= 0:
                outer_end = suffix_start + len(suffix)
                if strict_same_marker_boundary and not self._same_marker_wrapper_boundary_is_clean(
                    text_value,
                    prefix,
                    suffix,
                    prefix_start,
                    outer_end,
                ):
                    suffix_start = text_value.find(suffix, suffix_start + 1)
                    continue
                inner_text = text_value[inner_start:suffix_start]
                if "\n" in inner_text or "\r" in inner_text:
                    return prefix_start, outer_end, inner_start, suffix_start
                suffix_start = text_value.find(suffix, suffix_start + 1)
        return None

    def _surrounding_markdown_link_or_image_range(self, start_offset: int, end_offset: int) -> tuple[int, int, str] | None:
        return find_surrounding_markdown_link_or_image_range(self._raw_text(), start_offset, end_offset)

    @staticmethod
    def _is_markdown_word_char(text_value: str, index: int) -> bool:
        if index < 0 or index >= len(text_value):
            return False
        char = text_value[index]
        if char.isalnum() or char == "_":
            return True
        if char in {"-", "'", "’"}:
            before = text_value[index - 1] if index > 0 else ""
            after = text_value[index + 1] if index + 1 < len(text_value) else ""
            return before.isalnum() and after.isalnum()
        return False

    def _markdown_word_range_at_offset(self, offset: int) -> tuple[int, int] | None:
        text_value = self._raw_text()
        limit = len(text_value)
        if limit <= 0:
            return None
        offset = max(0, min(int(offset), limit))
        if offset == limit or not self._is_markdown_word_char(text_value, offset):
            if offset <= 0 or not self._is_markdown_word_char(text_value, offset - 1):
                return None
            offset -= 1
        start = offset
        while start > 0 and self._is_markdown_word_char(text_value, start - 1):
            start -= 1
        end = offset + 1
        while end < limit and self._is_markdown_word_char(text_value, end):
            end += 1
        return start, end

    def _markdown_word_jump_offset(self, offset: int, direction: int) -> int:
        text_value = self._raw_text()
        limit = len(text_value)
        offset = max(0, min(int(offset), limit))
        if direction > 0:
            cursor = offset
            while cursor < limit and self._is_markdown_word_char(text_value, cursor):
                cursor += 1
            while cursor < limit and not self._is_markdown_word_char(text_value, cursor):
                cursor += 1
            return cursor
        cursor = offset
        while cursor > 0 and not self._is_markdown_word_char(text_value, cursor - 1):
            cursor -= 1
        while cursor > 0 and self._is_markdown_word_char(text_value, cursor - 1):
            cursor -= 1
        return cursor

    def _markdown_selection_jump_offset(self, offset: int, direction: int) -> int:
        text_value = self._raw_text()
        limit = len(text_value)
        offset = max(0, min(int(offset), limit))
        if direction > 0:
            cursor = offset
            while cursor < limit and not self._is_markdown_word_char(text_value, cursor):
                cursor += 1
            while cursor < limit and self._is_markdown_word_char(text_value, cursor):
                cursor += 1
            return cursor
        cursor = offset
        while cursor > 0 and not self._is_markdown_word_char(text_value, cursor - 1):
            cursor -= 1
        while cursor > 0 and self._is_markdown_word_char(text_value, cursor - 1):
            cursor -= 1
        return cursor

    def _line_content_home_index(self, index: str) -> str:
        line_start = self.text.index(f"{index} linestart")
        line_text = self.text.get(line_start, f"{line_start} lineend")
        content_column = markdown_line_content_column(line_text)
        line_number = self._line_number_from_index(line_start)
        return f"{line_number}.{content_column}"

    def _keyboard_selection_anchor_index(self, current_index: str) -> str:
        try:
            selection_start = self.text.index("sel.first")
            selection_end = self.text.index("sel.last")
        except tk.TclError:
            anchor_index = current_index
        else:
            if self.text.compare(current_index, "==", selection_start):
                anchor_index = selection_end
            elif self.text.compare(current_index, "==", selection_end):
                anchor_index = selection_start
            else:
                try:
                    anchor_index = self.text.index("anchor")
                except tk.TclError:
                    anchor_index = current_index
        self.text.mark_set("anchor", anchor_index)
        return anchor_index

    def _move_insert_to_index(self, target_index: str, *, extend_selection: bool = False) -> str:
        target_index = self.text.index(target_index)
        current_index = self.text.index(tk.INSERT)
        if extend_selection:
            anchor_index = self._keyboard_selection_anchor_index(current_index)
            self.text.tag_remove(tk.SEL, "1.0", "end")
            self.text.mark_set(tk.INSERT, target_index)
            if self.text.compare(anchor_index, "<", target_index):
                self.text.tag_add(tk.SEL, anchor_index, target_index)
            elif self.text.compare(anchor_index, ">", target_index):
                self.text.tag_add(tk.SEL, target_index, anchor_index)
        else:
            self.text.tag_remove(tk.SEL, "1.0", "end")
            self.text.mark_set("anchor", target_index)
            self.text.mark_set(tk.INSERT, target_index)
        self.text.see(target_index)
        self._refresh_live_markdown_editor_overlay()
        return "break"

    def _move_cursor_home(self, *, extend_selection: bool = False) -> str:
        if not self._can_edit_text():
            return "break"
        current_index = self.text.index(tk.INSERT)
        line_start = self.text.index(f"{current_index} linestart")
        content_index = self._line_content_home_index(current_index)
        if self.text.compare(current_index, "==", content_index) or self.text.compare(current_index, "<", content_index):
            target_index = line_start
        else:
            target_index = content_index
        return self._move_insert_to_index(target_index, extend_selection=extend_selection)

    def _move_cursor_document_edge(self, *, edge: str, extend_selection: bool = False) -> str:
        if not self._can_edit_text():
            return "break"
        target_index = "1.0" if edge == "start" else "end-1c"
        return self._move_insert_to_index(target_index, extend_selection=extend_selection)

    def _move_cursor_by_markdown_word(self, *, direction: int, extend_selection: bool = False) -> str:
        if not self._can_edit_text():
            return "break"
        active_selection_edge = self._active_selection_edge_offset(direction=direction)
        if active_selection_edge is not None and not extend_selection:
            target_offset = self._markdown_word_jump_offset(active_selection_edge, direction)
            target_index = self._offset_to_index(target_offset)
            return self._move_insert_to_index(target_index, extend_selection=False)
        current_index = self.text.index(tk.INSERT)
        current_offset = self._char_offset(current_index)
        target_offset = (
            self._markdown_selection_jump_offset(current_offset, direction)
            if extend_selection
            else self._markdown_word_jump_offset(current_offset, direction)
        )
        target_index = self._offset_to_index(target_offset)
        return self._move_insert_to_index(target_index, extend_selection=extend_selection)

    def _markdown_delete_jump_offset(self, offset: int, direction: int) -> int:
        text_value = self._raw_text()
        limit = len(text_value)
        offset = max(0, min(int(offset), limit))
        if direction > 0 and offset < limit and not self._is_markdown_word_char(text_value, offset):
            return self._markdown_selection_jump_offset(offset, direction)
        return self._markdown_word_jump_offset(offset, direction)

    def _delete_by_markdown_word(self, *, direction: int) -> str:
        if not self._can_edit_text():
            return "break"
        selected = self._explicit_selection_offsets()
        if selected is not None:
            start_offset, end_offset = selected
        else:
            current_offset = self._char_offset(self.text.index(tk.INSERT))
            target_offset = self._markdown_delete_jump_offset(current_offset, direction)
            start_offset, end_offset = sorted((current_offset, target_offset))
            if start_offset == end_offset:
                self.text.mark_set("anchor", self.text.index(tk.INSERT))
                return "break"
        self._replace_offsets(start_offset, end_offset, "", cursor_inner_offset=0)
        self.text.mark_set("anchor", self.text.index(tk.INSERT))
        self._finalize_markdown_edit()
        return "break"

    def _on_text_double_click(self, event: tk.Event) -> str:
        if not self._can_edit_text():
            return "break"
        try:
            clicked_index = self.text.index(f"@{int(event.x)},{int(event.y)}")
        except (tk.TclError, ValueError, TypeError):
            return "break"
        clicked_offset = self._char_offset(clicked_index)
        word_range = self._markdown_word_range_at_offset(clicked_offset)
        if word_range is None:
            self.text.tag_remove(tk.SEL, "1.0", "end")
            self.text.mark_set(tk.INSERT, clicked_index)
            self.text.mark_set("anchor", clicked_index)
            self._refresh_live_markdown_editor_overlay()
            return "break"
        start_offset, end_offset = word_range
        start_index = self._offset_to_index(start_offset)
        end_index = self._offset_to_index(end_offset)
        self.text.tag_remove(tk.SEL, "1.0", "end")
        self.text.tag_add(tk.SEL, start_index, end_index)
        self.text.mark_set("anchor", start_index)
        self.text.mark_set(tk.INSERT, end_index)
        self.text.see(end_index)
        self._refresh_live_markdown_editor_overlay()
        return "break"

    def _insert_newline_or_continue_list(self) -> str | None:
        if not self._can_edit_text():
            return "break"
        if self._has_text_selection():
            return None
        insert_index = self.text.index(tk.INSERT)
        line_start = self.text.index(f"{insert_index} linestart")
        line_end = self.text.index(f"{insert_index} lineend")
        line_text = self.text.get(line_start, line_end)
        continuation_text, replacement_text = markdown_list_continuation_for_line(line_text)
        if continuation_text is None and replacement_text is None:
            return None
        if replacement_text is not None:
            with self._atomic_text_edit():
                self.text.delete(line_start, line_end)
                if replacement_text:
                    self.text.insert(line_start, replacement_text)
            cursor_index = f"{line_start}+{len(replacement_text)}c"
            self.text.mark_set(tk.INSERT, cursor_index)
            self.text.see(cursor_index)
            self._finalize_markdown_edit()
            return "break"
        self.text.insert(tk.INSERT, continuation_text)
        self._finalize_markdown_edit()
        return "break"

    def _selected_line_block(self) -> tuple[str, str, bool]:
        try:
            selection_start = self.text.index("sel.first")
            selection_end = self.text.index("sel.last")
            had_selection = True
        except tk.TclError:
            selection_start = self.text.index(tk.INSERT)
            selection_end = selection_start
            had_selection = False
        if had_selection and self.text.compare(selection_end, "==", f"{selection_end} linestart") and self.text.compare(
            selection_end, ">", selection_start
        ):
            selection_end = self.text.index(f"{selection_end} -1c")
        start_index = self.text.index(f"{selection_start} linestart")
        end_index = self.text.index(f"{selection_end} lineend")
        return start_index, end_index, had_selection

    @staticmethod
    def _leading_indent_width(line_text: str) -> int:
        width = 0
        for char in str(line_text or ""):
            if char not in {" ", "\t"}:
                break
            width += 1
        return width

    @staticmethod
    def _quote_prefix_end(line_text: str) -> int:
        line_text = str(line_text or "")
        cursor = 0
        limit = len(line_text)
        while cursor < limit and line_text[cursor] in {" ", "\t"}:
            cursor += 1
        saw_quote = False
        while cursor < limit and line_text[cursor] == ">":
            saw_quote = True
            cursor += 1
            if cursor < limit and line_text[cursor] == " ":
                cursor += 1
        return cursor if saw_quote else 0

    @classmethod
    def _indent_structured_markdown_line(cls, line_text: str) -> tuple[str, int]:
        line_text = str(line_text or "")
        insert_at = cls._quote_prefix_end(line_text)
        return f"{line_text[:insert_at]}  {line_text[insert_at:]}", insert_at

    @staticmethod
    def _markdown_fence_token(line_text: str) -> str | None:
        match = MARKDOWN_FENCE_LINE_RE.match(str(line_text or ""))
        if match is None:
            return None
        return str(match.group("fence") or "")

    @classmethod
    def _matching_markdown_fence(cls, active_fence: str, line_text: str) -> bool:
        fence = cls._markdown_fence_token(line_text)
        return bool(fence and active_fence and fence[0] == active_fence[0] and len(fence) >= len(active_fence))

    def _range_is_inside_markdown_fence(self, start_offset: int, end_offset: int) -> bool:
        text_value = self._raw_text()
        if not text_value:
            return False
        start_offset = max(0, min(start_offset, len(text_value)))
        end_offset = max(start_offset, min(end_offset, len(text_value)))
        line_start_offset = text_value.rfind("\n", 0, start_offset) + 1
        active_fence: str | None = None
        for line in text_value[:line_start_offset].splitlines():
            fence = self._markdown_fence_token(line)
            if fence is None:
                continue
            if active_fence is None:
                active_fence = fence
            elif self._matching_markdown_fence(active_fence, line):
                active_fence = None
        if active_fence is None:
            return False
        for line in text_value[line_start_offset:end_offset].splitlines():
            if self._matching_markdown_fence(active_fence, line):
                return False
        return True

    @classmethod
    def _outdent_structured_markdown_line(cls, line_text: str) -> tuple[str, int, int, bool]:
        line_text = str(line_text or "")
        candidate_offsets: list[int] = []
        quote_prefix_end = cls._quote_prefix_end(line_text)
        if quote_prefix_end > 0:
            candidate_offsets.append(quote_prefix_end)
        candidate_offsets.append(0)
        for remove_at in candidate_offsets:
            suffix = line_text[remove_at:]
            if suffix.startswith("\t"):
                return f"{line_text[:remove_at]}{suffix[1:]}", remove_at, 1, True
            if suffix.startswith("  "):
                return f"{line_text[:remove_at]}{suffix[2:]}", remove_at, 2, True
            if suffix.startswith(" "):
                return f"{line_text[:remove_at]}{suffix[1:]}", remove_at, 1, True
        return line_text, 0, 0, False

    def _indent_selected_lines(self) -> str | None:
        if not self._can_edit_text():
            return "break"
        start_index, end_index, had_selection = self._selected_line_block()
        start_offset = self._char_offset(start_index)
        end_offset = self._char_offset(end_index)
        block_text = self._text_slice(start_offset, end_offset)
        if not block_text:
            return None
        if self._range_is_inside_markdown_fence(start_offset, end_offset):
            return None
        lines = block_text.split("\n")
        if had_selection:
            if not any(line.strip() for line in lines):
                return "break"
            replacement_lines: list[str] = []
            for line in lines:
                if not line:
                    replacement_lines.append(line)
                    continue
                indented_line, _insert_at = self._indent_structured_markdown_line(line)
                replacement_lines.append(indented_line)
            replacement = "\n".join(replacement_lines)
            self._replace_offsets(start_offset, end_offset, replacement, select_inner=(0, len(replacement)))
            self._finalize_markdown_edit()
            return "break"

        line_text = lines[0]
        if match_markdown_list_line(line_text) is None:
            return None
        line_start_offset = start_offset
        cursor_offset = self._char_offset(self.text.index(tk.INSERT))
        cursor_col = max(0, cursor_offset - line_start_offset)
        replacement, insert_at = self._indent_structured_markdown_line(line_text)
        cursor_delta = 2 if cursor_col >= insert_at else 0
        self._replace_offsets(
            line_start_offset,
            end_offset,
            replacement,
            cursor_inner_offset=min(len(replacement), cursor_col + cursor_delta),
        )
        self._finalize_markdown_edit()
        return "break"

    def _outdent_selected_lines(self) -> str:
        if not self._can_edit_text():
            return "break"
        start_index, end_index, had_selection = self._selected_line_block()
        start_offset = self._char_offset(start_index)
        end_offset = self._char_offset(end_index)
        block_text = self._text_slice(start_offset, end_offset)
        if not block_text:
            return "break"
        lines = block_text.split("\n")
        if had_selection:
            changed = False
            replacement_lines: list[str] = []
            for line in lines:
                replacement_line, _remove_at, _remove_width, line_changed = self._outdent_structured_markdown_line(line)
                replacement_lines.append(replacement_line)
                changed = changed or line_changed
            if changed:
                replacement = "\n".join(replacement_lines)
                self._replace_offsets(start_offset, end_offset, replacement, select_inner=(0, len(replacement)))
                self._finalize_markdown_edit()
            return "break"

        line_text = lines[0]
        if match_markdown_list_line(line_text) is None:
            return "break"
        replacement, remove_at, remove_width, changed = self._outdent_structured_markdown_line(line_text)
        if not changed:
            return "break"
        line_start_offset = start_offset
        cursor_offset = self._char_offset(self.text.index(tk.INSERT))
        cursor_col = max(0, cursor_offset - line_start_offset)
        removed_before_cursor = 0
        if cursor_col > remove_at:
            removed_before_cursor = min(remove_width, cursor_col - remove_at)
        self._replace_offsets(
            line_start_offset,
            end_offset,
            replacement,
            cursor_inner_offset=max(0, min(len(replacement), cursor_col - removed_before_cursor)),
        )
        self._finalize_markdown_edit()
        return "break"

    def _backspace_markdown_list_structure(self) -> str | None:
        if not self._can_edit_text():
            return "break"
        if self._has_text_selection():
            return None
        insert_index = self.text.index(tk.INSERT)
        line_start = self.text.index(f"{insert_index} linestart")
        line_end = self.text.index(f"{insert_index} lineend")
        line_text = self.text.get(line_start, line_end)
        line_start_offset = self._char_offset(line_start)
        cursor_offset = self._char_offset(insert_index)
        cursor_col = max(0, cursor_offset - line_start_offset)
        replacement, remove_at, remove_width, changed = self._outdent_structured_markdown_line(line_text)
        if changed and cursor_col <= markdown_line_content_column(line_text) and match_markdown_list_line(line_text) is not None:
            removed_before_cursor = 0
            if cursor_col > remove_at:
                removed_before_cursor = min(remove_width, cursor_col - remove_at)
            self._replace_offsets(
                line_start_offset,
                self._char_offset(line_end),
                replacement,
                cursor_inner_offset=max(0, min(len(replacement), cursor_col - removed_before_cursor)),
            )
            self._finalize_markdown_edit()
            return "break"
        if not self.text.compare(insert_index, "==", line_end):
            return None
        _continuation_text, replacement_text = markdown_list_continuation_for_line(line_text)
        if replacement_text is None:
            return None
        replacement_offset = len(replacement_text)
        self._replace_offsets(
            line_start_offset,
            self._char_offset(line_end),
            replacement_text,
            cursor_inner_offset=replacement_offset,
        )
        self._finalize_markdown_edit()
        return "break"

    def _toggle_markup_wrapper(self, wrappers: tuple[tuple[str, str], ...], *, default_prefix: str, default_suffix: str) -> None:
        if not self._focus_text_for_edit_action():
            return
        selected = self._selection_or_word_offsets()
        if selected is None:
            cursor_offset = self._char_offset(self.text.index("insert"))
            self._replace_offsets(
                cursor_offset,
                cursor_offset,
                f"{default_prefix}{default_suffix}",
                cursor_inner_offset=len(default_prefix),
            )
            self._finalize_markdown_edit()
            return

        start_offset, end_offset = selected
        inner_text = self._text_slice(start_offset, end_offset)
        for prefix, suffix in wrappers:
            wrapped_range = self._surrounding_wrapper_range(
                start_offset,
                end_offset,
                prefix,
                suffix,
                strict_same_marker_boundary=True,
            )
            if wrapped_range is None:
                continue
            outer_start, outer_end = wrapped_range
            self._replace_offsets(
                outer_start,
                outer_end,
                inner_text,
                select_inner=(0, len(inner_text)),
            )
            self._finalize_markdown_edit()
            return

        for prefix, suffix in wrappers:
            multiline_wrapped_range = self._surrounding_multiline_wrapper_range(
                start_offset,
                end_offset,
                prefix,
                suffix,
                strict_same_marker_boundary=True,
            )
            if multiline_wrapped_range is None:
                continue
            outer_start, outer_end, inner_start, inner_end = multiline_wrapped_range
            replacement = self._text_slice(inner_start, inner_end)
            self._replace_offsets(
                outer_start,
                outer_end,
                replacement,
                select_inner=(start_offset - inner_start, end_offset - inner_start),
            )
            self._finalize_markdown_edit()
            return

        for prefix, suffix in wrappers:
            unwrapped_multiline = _unwrap_multiline_markup_text(inner_text, prefix, suffix)
            if unwrapped_multiline is None or unwrapped_multiline == inner_text:
                continue
            self._replace_offsets(
                start_offset,
                end_offset,
                unwrapped_multiline,
                select_inner=(0, len(unwrapped_multiline)),
            )
            self._finalize_markdown_edit()
            return

        if _selection_needs_linewise_markup(inner_text):
            replacement = _normalize_html_inner_to_markdown(inner_text, default_prefix, default_suffix)
            self._replace_offsets(
                start_offset,
                end_offset,
                replacement,
                select_inner=(0, len(replacement)),
            )
            self._finalize_markdown_edit()
            return

        replacement = f"{default_prefix}{inner_text}{default_suffix}"
        self._replace_offsets(
            start_offset,
            end_offset,
            replacement,
            select_inner=(len(default_prefix), len(default_prefix) + len(inner_text)),
        )
        self._finalize_markdown_edit()

    def _insert_markdown_snippet(
        self,
        *,
        prefix: str,
        suffix: str,
        default_inner: str,
        selected_text: str | None = None,
        use_word_at_cursor: bool = True,
        escape_inner_as_markdown_label: bool = False,
    ) -> None:
        if not self._focus_text_for_edit_action():
            return
        content_transform = escape_markdown_label if escape_inner_as_markdown_label else None

        def format_inner_text(value: str) -> str:
            return content_transform(value) if content_transform is not None else value

        def insert_placeholder(at_offset: int) -> None:
            inner_text = format_inner_text(default_inner)
            self._replace_offsets(
                at_offset,
                at_offset,
                f"{prefix}{inner_text}{suffix}",
                select_inner=(len(prefix), len(prefix) + len(inner_text)),
            )
            self._finalize_markdown_edit()

        explicit_selection = self._explicit_selection_offsets()
        if explicit_selection is not None:
            start_offset, end_offset = explicit_selection
            surrounding_link_or_image = self._surrounding_markdown_link_or_image_range(start_offset, end_offset)
            if surrounding_link_or_image is not None:
                insert_placeholder(surrounding_link_or_image[1])
                return
            explicit_text = self._text_slice(start_offset, end_offset)
            if not explicit_text.strip():
                inner_text = format_inner_text(default_inner)
                self._replace_offsets(
                    start_offset,
                    end_offset,
                    f"{prefix}{inner_text}{suffix}",
                    select_inner=(len(prefix), len(prefix) + len(inner_text)),
                )
                self._finalize_markdown_edit()
                return
            inner_text = format_inner_text(selected_text if selected_text is not None else explicit_text)
            if _text_has_line_breaks(inner_text):
                replacement = _normalize_html_inner_to_markdown(
                    selected_text if selected_text is not None else explicit_text,
                    prefix,
                    suffix,
                    content_transform=content_transform,
                )
                self._replace_offsets(
                    start_offset,
                    end_offset,
                    replacement,
                    select_inner=(0, len(replacement)),
                )
                self._finalize_markdown_edit()
                return
            self._replace_offsets(
                start_offset,
                end_offset,
                f"{prefix}{inner_text}{suffix}",
                select_inner=(len(prefix), len(prefix) + len(inner_text)),
            )
            self._finalize_markdown_edit()
            return

        cursor_offset = self._char_offset(self.text.index("insert"))
        surrounding_link_or_image = find_surrounding_markdown_link_or_image_range(
            self._raw_text(),
            cursor_offset,
            cursor_offset,
        )
        if surrounding_link_or_image is None:
            selected = self._selection_or_word_offsets() if use_word_at_cursor else None
            if selected is not None:
                start_offset, end_offset = selected
                inner_text = format_inner_text(
                    selected_text if selected_text is not None else self._text_slice(start_offset, end_offset)
                )
                self._replace_offsets(
                    start_offset,
                    end_offset,
                    f"{prefix}{inner_text}{suffix}",
                    select_inner=(len(prefix), len(prefix) + len(inner_text)),
                )
                self._finalize_markdown_edit()
                return
        else:
            cursor_offset = surrounding_link_or_image[1]

        insert_placeholder(cursor_offset)

    def _toggle_markdown_wrapper(self, name: str) -> None:
        wrapper_spec = MARKDOWN_WRAPPERS_BY_NAME[name]
        default_prefix, default_suffix = wrapper_spec.default_pair
        self._toggle_markup_wrapper(
            wrapper_spec.wrapper_pairs,
            default_prefix=default_prefix,
            default_suffix=default_suffix,
        )

    def _toggle_bold(self) -> None:
        self._toggle_markdown_wrapper("bold")

    def _toggle_italic(self) -> None:
        self._toggle_markdown_wrapper("italic")

    def _toggle_underline(self) -> None:
        self._toggle_markdown_wrapper("underline")

    def _toggle_strikethrough(self) -> None:
        self._toggle_markdown_wrapper("strikethrough")

    def _insert_markdown_link(self) -> None:
        self._insert_markdown_snippet(
            prefix="[",
            suffix="](https://example.com)",
            default_inner="link text",
            escape_inner_as_markdown_label=True,
        )

    def _insert_markdown_image_markup(self) -> None:
        self._insert_markdown_snippet(
            prefix="![",
            suffix="](path-or-url)",
            default_inner="alt text",
            escape_inner_as_markdown_label=True,
        )

    def _clear_formatting(self) -> None:
        if not self._focus_text_for_edit_action():
            return
        selected = self._selection_or_word_offsets()
        if selected is None:
            return
        start_offset, end_offset = selected
        inner_text = self._text_slice(start_offset, end_offset)
        wrappers = markdown_clear_formatting_wrapper_pairs()
        changed = False
        with self._atomic_text_edit():
            while True:
                wrapper_removed = False
                for prefix, suffix in wrappers:
                    wrapped_range = self._surrounding_wrapper_range(start_offset, end_offset, prefix, suffix)
                    if wrapped_range is None:
                        continue
                    outer_start, outer_end = wrapped_range
                    self._replace_offsets(
                        outer_start,
                        outer_end,
                        inner_text,
                        select_inner=(0, len(inner_text)),
                    )
                    start_offset = outer_start
                    end_offset = outer_start + len(inner_text)
                    wrapper_removed = True
                    changed = True
                    break
                for prefix, suffix in wrappers:
                    unwrapped_multiline = _unwrap_multiline_markup_text(inner_text, prefix, suffix)
                    if unwrapped_multiline is None or unwrapped_multiline == inner_text:
                        continue
                    self._replace_offsets(
                        start_offset,
                        end_offset,
                        unwrapped_multiline,
                        select_inner=(0, len(unwrapped_multiline)),
                    )
                    inner_text = unwrapped_multiline
                    end_offset = start_offset + len(inner_text)
                    wrapper_removed = True
                    changed = True
                    break
                if wrapper_removed:
                    continue
                surrounding_link_or_image = self._surrounding_markdown_link_or_image_range(start_offset, end_offset)
                if surrounding_link_or_image is not None:
                    outer_start, outer_end, replacement = surrounding_link_or_image
                    self._replace_offsets(
                        outer_start,
                        outer_end,
                        replacement,
                        select_inner=(0, len(replacement)),
                    )
                    start_offset = outer_start
                    inner_text = replacement
                    end_offset = outer_start + len(inner_text)
                    wrapper_removed = True
                    changed = True
                    continue
                unwrapped_link_or_image = _unwrap_multiline_link_or_image_text(inner_text)
                if unwrapped_link_or_image is not None and unwrapped_link_or_image != inner_text:
                    self._replace_offsets(
                        start_offset,
                        end_offset,
                        unwrapped_link_or_image,
                        select_inner=(0, len(unwrapped_link_or_image)),
                    )
                    inner_text = unwrapped_link_or_image
                    end_offset = start_offset + len(inner_text)
                    wrapper_removed = True
                    changed = True
                    continue
                if not wrapper_removed:
                    break
        if changed:
            self._finalize_markdown_edit()

    def _hotkey_word_left(self, _event: tk.Event) -> str:
        return self._move_cursor_by_markdown_word(direction=-1, extend_selection=False)

    def _hotkey_word_right(self, _event: tk.Event) -> str:
        return self._move_cursor_by_markdown_word(direction=1, extend_selection=False)

    def _hotkey_select_word_left(self, _event: tk.Event) -> str:
        return self._move_cursor_by_markdown_word(direction=-1, extend_selection=True)

    def _hotkey_select_word_right(self, _event: tk.Event) -> str:
        return self._move_cursor_by_markdown_word(direction=1, extend_selection=True)

    def _hotkey_home(self, _event: tk.Event) -> str:
        return self._move_cursor_home(extend_selection=False)

    def _hotkey_select_home(self, _event: tk.Event) -> str:
        return self._move_cursor_home(extend_selection=True)

    def _hotkey_document_start(self, _event: tk.Event) -> str:
        return self._move_cursor_document_edge(edge="start", extend_selection=False)

    def _hotkey_document_end(self, _event: tk.Event) -> str:
        return self._move_cursor_document_edge(edge="end", extend_selection=False)

    def _hotkey_select_document_start(self, _event: tk.Event) -> str:
        return self._move_cursor_document_edge(edge="start", extend_selection=True)

    def _hotkey_select_document_end(self, _event: tk.Event) -> str:
        return self._move_cursor_document_edge(edge="end", extend_selection=True)

    def _hotkey_delete_word_forward(self, _event: tk.Event) -> str:
        return self._delete_by_markdown_word(direction=1)

    def _hotkey_delete_word_backward(self, _event: tk.Event) -> str:
        return self._delete_by_markdown_word(direction=-1)

    def _edit_undo(self) -> None:
        decision = self._command_decision("undo")
        if not decision.enabled:
            return
        if not self._focus_text_for_edit_action():
            return
        self._run_text_edit_command(self.text.edit_undo)

    def _edit_redo(self) -> None:
        decision = self._command_decision("redo")
        if not decision.enabled:
            return
        if not self._focus_text_for_edit_action():
            return
        self._run_text_edit_command(self.text.edit_redo)

    def _edit_cut(self) -> None:
        decision = self._command_decision("cut")
        if not decision.enabled:
            return
        if not self._focus_text_for_edit_action():
            return
        self.text.event_generate("<<Cut>>")

    def _edit_copy(self) -> None:
        decision = self._command_decision("copy")
        if not decision.enabled:
            return
        if decision.target is CommandTarget.PREVIEW:
            preview_selection_text = self._preview_selection_text()
            if preview_selection_text is not None:
                self._copy_text_to_clipboard(preview_selection_text)
            return
        if not self._focus_text_for_edit_action():
            return
        self.text.event_generate("<<Copy>>")

    def _clipboard_has_pasteable_content(self) -> bool:
        clipboard_payload: object | None = None
        if ImageGrab is not None:
            try:
                clipboard_payload = ImageGrab.grabclipboard()
            except Exception:
                clipboard_payload = None
        if isinstance(clipboard_payload, list):
            for entry in clipboard_payload:
                raw_source = str(entry or "")
                if is_probable_markdown_image_source(raw_source) or is_probable_markdown_link_source(raw_source):
                    return True
        elif Image is not None and isinstance(clipboard_payload, Image.Image):
            return True
        html_fragment = windows_clipboard_html_fragment()
        if html_fragment and html_clipboard_fragment_to_markdown(html_fragment).strip():
            return True
        try:
            return bool(str(self.app.root.clipboard_get()))
        except tk.TclError:
            return False

    def _replace_selection_or_insert_text(
        self,
        replacement: str,
        *,
        preserve_markdown_constructs: bool = False,
    ) -> None:
        explicit_selection = self._explicit_selection_offsets()
        if explicit_selection is not None:
            start_offset, end_offset = explicit_selection
            if preserve_markdown_constructs:
                surrounding_link_or_image = self._surrounding_markdown_link_or_image_range(start_offset, end_offset)
                if surrounding_link_or_image is not None:
                    start_offset = surrounding_link_or_image[1]
                    end_offset = surrounding_link_or_image[1]
        else:
            cursor_offset = self._char_offset(self.text.index("insert"))
            if preserve_markdown_constructs:
                surrounding_link_or_image = self._surrounding_markdown_link_or_image_range(cursor_offset, cursor_offset)
                if surrounding_link_or_image is not None:
                    cursor_offset = surrounding_link_or_image[1]
            start_offset = cursor_offset
            end_offset = cursor_offset
        self._replace_offsets(start_offset, end_offset, replacement)
        self._finalize_markdown_edit()

    def _file_source_markdown_parts(
        self,
        raw_source: str,
        *,
        image: bool,
        default_attachment_name: str = "pasted-file",
    ) -> tuple[str, str] | None:
        attachment_path = self._copy_file_source_to_attachments(
            raw_source,
            default_name=default_attachment_name,
        )
        if attachment_path is not None:
            normalized_source = markdown_source_for_local_path(self.app.app_dir, attachment_path)
            default_inner = attachment_path.stem if image else attachment_path.name
        else:
            normalized_source = normalize_markdown_clipboard_source(self.app.app_dir, raw_source)
            if not normalized_source:
                return None
            default_inner = suggest_markdown_clipboard_inner(
                self.app.app_dir,
                raw_source,
                image=image,
                default_inner=("alt text" if image else "link text"),
            )
        return escape_markdown_destination(normalized_source), default_inner

    def _copy_file_source_to_attachments(self, raw_source: str, *, default_name: str) -> Path | None:
        resolved_source = resolve_markdown_asset_source(self.app.app_dir, raw_source)
        if not isinstance(resolved_source, Path):
            return None
        try:
            source_path = resolved_source.resolve()
        except Exception:
            source_path = resolved_source
        try:
            if not source_path.is_file():
                return None
        except OSError:
            return None
        try:
            source_path.relative_to(self.app.attachments_dir.resolve())
            return source_path
        except Exception:
            pass
        filename = safe_attachment_filename(source_path.name, default_name=default_name)
        try:
            source_bytes = source_path.read_bytes()
        except OSError:
            return None
        destination, already_exists = attachment_path_for_content(
            self.app.attachments_dir,
            filename=filename,
            content_bytes=source_bytes,
        )
        if already_exists:
            return destination
        try:
            shutil.copy2(source_path, destination)
        except Exception:
            return None
        return destination

    def _insert_file_source_as_markdown(
        self,
        raw_source: str,
        *,
        image: bool,
        default_attachment_name: str = "pasted-file",
    ) -> bool:
        markdown_parts = self._file_source_markdown_parts(
            raw_source,
            image=image,
            default_attachment_name=default_attachment_name,
        )
        if markdown_parts is None:
            return False
        normalized_source, default_inner = markdown_parts
        self._insert_markdown_snippet(
            prefix=("![" if image else "["),
            suffix=f"]({normalized_source})",
            default_inner=default_inner,
            use_word_at_cursor=False,
            escape_inner_as_markdown_label=True,
        )
        return True

    def _insert_file_sources_as_markdown(
        self,
        raw_sources: object,
        *,
        default_attachment_name: str = "pasted-file",
    ) -> bool:
        if not isinstance(raw_sources, list) or not raw_sources:
            return False
        if len(raw_sources) == 1:
            raw_source = str(raw_sources[0] or "")
            if is_probable_markdown_image_source(raw_source):
                return self._insert_file_source_as_markdown(
                    raw_source,
                    image=True,
                    default_attachment_name=default_attachment_name,
                )
            if is_probable_markdown_link_source(raw_source):
                return self._insert_file_source_as_markdown(
                    raw_source,
                    image=False,
                    default_attachment_name=default_attachment_name,
                )
            return False

        snippets: list[str] = []
        for entry in raw_sources:
            raw_source = str(entry or "")
            if is_probable_markdown_image_source(raw_source):
                markdown_parts = self._file_source_markdown_parts(
                    raw_source,
                    image=True,
                    default_attachment_name=default_attachment_name,
                )
                if markdown_parts is None:
                    continue
                normalized_source, alt_text = markdown_parts
                snippets.append(f"![{escape_markdown_label(alt_text)}]({normalized_source})")
                continue
            if is_probable_markdown_link_source(raw_source):
                markdown_parts = self._file_source_markdown_parts(
                    raw_source,
                    image=False,
                    default_attachment_name=default_attachment_name,
                )
                if markdown_parts is None:
                    continue
                normalized_source, label = markdown_parts
                snippets.append(f"[{escape_markdown_label(label)}]({normalized_source})")
        if not snippets:
            return False
        self._replace_selection_or_insert_text(
            "\n".join(snippets),
            preserve_markdown_constructs=True,
        )
        return True

    @staticmethod
    def _file_sources_have_markdown_targets(raw_sources: list[str]) -> bool:
        for raw_source in raw_sources:
            if is_probable_markdown_image_source(raw_source) or is_probable_markdown_link_source(raw_source):
                return True
        return False

    @staticmethod
    def _widget_contains_root_point(widget: tk.Widget, abs_x: int, abs_y: int) -> bool:
        try:
            root_x = int(widget.winfo_rootx())
            root_y = int(widget.winfo_rooty())
            width = int(widget.winfo_width())
            height = int(widget.winfo_height())
        except tk.TclError:
            return False
        return root_x <= abs_x < root_x + max(0, width) and root_y <= abs_y < root_y + max(0, height)

    def _text_insert_index_for_window_point(self, x: int, y: int) -> str | None:
        try:
            abs_x = int(self.window.winfo_rootx()) + int(x)
            abs_y = int(self.window.winfo_rooty()) + int(y)
            target = self.window.winfo_containing(abs_x, abs_y)
        except tk.TclError:
            return None
        if target is self.text or self._widget_contains_root_point(self.text, abs_x, abs_y):
            local_x = abs_x - int(self.text.winfo_rootx())
            local_y = abs_y - int(self.text.winfo_rooty())
            try:
                return str(self.text.index(f"@{local_x},{local_y}"))
            except tk.TclError:
                return None
        if target is self.preview or self._widget_contains_root_point(self.preview, abs_x, abs_y):
            return "end-1c"
        return None

    def _insert_dropped_files_as_markdown(
        self,
        raw_sources: object,
        *,
        drop_point: tuple[int, int] | None = None,
    ) -> bool:
        if not isinstance(raw_sources, list):
            return False
        sources = [str(raw_source or "").strip() for raw_source in raw_sources]
        sources = [raw_source for raw_source in sources if raw_source]
        if not sources or not self._file_sources_have_markdown_targets(sources):
            return False

        target_insert_index = None
        if drop_point is not None:
            target_insert_index = self._text_insert_index_for_window_point(drop_point[0], drop_point[1])

        if self.is_collapsed:
            self.toggle_collapsed(focus_editor_on_expand=False, show_controls_on_expand=True)
        if not self._focus_text_for_edit_action():
            return False
        if target_insert_index is not None:
            _safe_tk(self.text.mark_set, tk.INSERT, target_insert_index)
            _safe_tk(self.text.see, tk.INSERT)
        return self._insert_file_sources_as_markdown(
            sources,
            default_attachment_name="dropped-file",
        )

    def _native_drop_files_and_point(self, drop_handle: int) -> tuple[list[str], tuple[int, int] | None]:
        hdrop = wintypes.HANDLE(int(drop_handle))
        paths: list[str] = []
        drop_point: tuple[int, int] | None = None
        try:
            point = POINT()
            try:
                if shell32.DragQueryPoint(hdrop, ctypes.byref(point)):
                    drop_point = (int(point.x), int(point.y))
            except Exception:
                drop_point = None
            count = int(shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0))
            for index in range(count):
                length = int(shell32.DragQueryFileW(hdrop, index, None, 0))
                if length <= 0:
                    continue
                buffer = ctypes.create_unicode_buffer(length + 1)
                copied = int(shell32.DragQueryFileW(hdrop, index, buffer, length + 1))
                if copied > 0:
                    paths.append(buffer.value)
        finally:
            try:
                shell32.DragFinish(hdrop)
            except Exception:
                pass
        return paths, drop_point

    def _handle_native_file_drop(self, drop_handle: int) -> bool:
        if getattr(self, "read_only", False):
            return False
        paths, drop_point = self._native_drop_files_and_point(drop_handle)
        return self._insert_dropped_files_as_markdown(paths, drop_point=drop_point)

    def _insert_clipboard_bitmap_as_markdown(self, clipboard_payload: object) -> bool:
        if Image is None or not isinstance(clipboard_payload, Image.Image):
            return False
        buffer = io.BytesIO()
        clipboard_payload.save(buffer, format="PNG")
        image_bytes = buffer.getvalue()
        # Hash-based stable filename so re-pasting the same bitmap converges
        # on a single attachment rather than emitting one file per timestamp.
        digest = hashlib.sha256(image_bytes).hexdigest()[:12]
        destination, already_exists = attachment_path_for_content(
            self.app.attachments_dir,
            filename=f"pasted-image-{digest}.png",
            content_bytes=image_bytes,
        )
        if not already_exists:
            try:
                destination.write_bytes(image_bytes)
            except Exception:
                return False
        markdown_source = markdown_source_for_local_path(self.app.app_dir, destination)
        self._insert_markdown_snippet(
            prefix="![",
            suffix=f"]({escape_markdown_destination(markdown_source)})",
            default_inner=destination.stem,
            use_word_at_cursor=False,
            escape_inner_as_markdown_label=True,
        )
        return True

    def _smart_markdown_paste(self) -> bool:
        clipboard_payload: object | None = None
        if ImageGrab is not None:
            try:
                clipboard_payload = ImageGrab.grabclipboard()
            except Exception:
                clipboard_payload = None
        if self._insert_file_sources_as_markdown(clipboard_payload):
            return True
        if self._insert_clipboard_bitmap_as_markdown(clipboard_payload):
            return True
        html_fragment = windows_clipboard_html_fragment()
        if html_fragment:
            markdown_text = html_clipboard_fragment_to_markdown(html_fragment)
            if markdown_text.strip():
                self._replace_selection_or_insert_text(
                    markdown_text,
                    preserve_markdown_constructs=True,
                )
                return True
        try:
            clipboard_text = str(self.app.root.clipboard_get())
        except tk.TclError:
            return False
        clipboard_text = clipboard_text.strip()
        if not clipboard_text:
            return False
        if is_probable_markdown_image_source(clipboard_text):
            return self._insert_file_source_as_markdown(clipboard_text, image=True)
        if is_probable_markdown_link_source(clipboard_text):
            return self._insert_file_source_as_markdown(clipboard_text, image=False)
        return False

    def _edit_paste(self) -> None:
        decision = self._command_decision("paste", include_clipboard=True)
        if not decision.enabled:
            return
        if not self._focus_text_for_edit_action():
            return
        if self._smart_markdown_paste():
            return
        self.text.event_generate("<<Paste>>")

    def _edit_select_all(self) -> None:
        decision = self._command_decision("select_all")
        if not decision.enabled:
            return
        if decision.target is CommandTarget.PREVIEW and self._select_all_preview_text():
            return
        if not self._focus_text_for_edit_action():
            return
        self.text.tag_add(tk.SEL, "1.0", "end-1c")
        self.text.mark_set(tk.INSERT, "1.0")
        self.text.see(tk.INSERT)
        self._refresh_live_markdown_editor_overlay()

    def _reopen_last_closed_note(self) -> None:
        self.app.reopen_last_closed_note()

    def _offset_to_index(self, offset: int) -> str:
        return f"1.0+{max(0, int(offset))}c"

    def _char_offset(self, index: str) -> int:
        try:
            counted = self.text.count("1.0", index, "chars")
        except tk.TclError:
            counted = None
        if counted:
            return int(counted[0])
        # Tk can return no value for equal endpoints; fallback is robust and safe.
        return len(self.text.get("1.0", index))

    def _apply_tag_spans(self, tag_spans: dict[str, list[dict[str, int]]]) -> None:
        if not isinstance(tag_spans, dict):
            return
        text_len = len(self.text.get("1.0", "end-1c"))
        for tag, spans in tag_spans.items():
            if tag not in ALL_FORMAT_TAGS or not isinstance(spans, list):
                continue
            for span in spans:
                if not isinstance(span, dict):
                    continue
                start = span.get("start")
                end = span.get("end")
                if not isinstance(start, int) or not isinstance(end, int):
                    continue
                start = max(0, min(start, text_len))
                end = max(0, min(end, text_len))
                if end > start:
                    self.text.tag_add(tag, self._offset_to_index(start), self._offset_to_index(end))

    def _migrate_loaded_legacy_formatting_to_markdown(self) -> bool:
        tag_spans = self._collect_tag_spans()
        if not tag_spans:
            return False
        text_value = self.text.get("1.0", "end-1c")
        migrated_text = legacy_tag_spans_to_markdown_text(text_value, tag_spans)
        for tag in ALL_FORMAT_TAGS:
            self.text.tag_remove(tag, "1.0", "end")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", migrated_text)
        self._invalidate_markdown_analysis()
        self._clear_markdown_details_state()
        return True

    def _collect_tag_spans(self) -> dict[str, list[dict[str, int]]]:
        result: dict[str, list[dict[str, int]]] = {}
        for tag in ALL_FORMAT_TAGS:
            ranges = self.text.tag_ranges(tag)
            spans: list[dict[str, int]] = []
            for idx in range(0, len(ranges), 2):
                start = self._char_offset(str(ranges[idx]))
                end = self._char_offset(str(ranges[idx + 1]))
                if end > start:
                    spans.append({"start": start, "end": end})
            if spans:
                result[tag] = spans
        return result

    def _apply_theme_colors(self) -> None:
        theme = self.app.note_themes[self.theme_id]
        header_bg = theme["header"] if (self.controls_visible or self.is_collapsed) else theme["header_idle"]

        self.window.configure(bg=theme["border"])
        self.frame.configure(bg=theme["note_bg"])
        self.header.configure(bg=header_bg)
        self.title.configure(bg=header_bg, fg=theme["text_soft"])
        self.button_bar.configure(bg=header_bg)
        self.text.configure(
            bg=theme["note_bg"],
            fg=theme["text"],
            insertbackground=theme["text"],
            selectbackground=theme["selection_bg"],
            selectforeground=theme["selection_fg"],
        )
        if self._should_show_live_markdown_preview():
            self.text.configure(
                bd=1,
                relief="solid",
                highlightthickness=1,
                highlightbackground=theme["border"],
                highlightcolor=theme["border"],
            )
        else:
            self.text.configure(
                bd=0,
                relief="flat",
                highlightthickness=0,
            )
        self.preview.configure(
            bg=theme["note_bg"],
            fg=theme["text"],
            selectbackground=theme["selection_bg"],
            selectforeground=theme["selection_fg"],
        )
        self.preview.tag_configure("md_link", foreground=theme["text_soft"])
        self.preview.tag_configure("md_quote", foreground=theme["text_soft"])
        self.preview.tag_configure("md_hr", foreground=theme["text_soft"])
        self.preview.tag_configure("md_details_summary", foreground=theme["text_soft"])
        self.preview.tag_configure("md_code_inline", foreground=theme["text"], background=theme["header"])
        self.preview.tag_configure("md_code_block", foreground=theme["text"], background=theme["header"])
        self.preview.tag_configure("md_table", foreground=theme["text"], background=theme["header"])
        self.preview.tag_configure("md_missing_image", foreground=theme["text_soft"])
        self._apply_button_hint_theme()
        for grip in self.resize_grips.values():
            grip.configure(bg=theme["grip"])
        for button in self.title_buttons:
            button.configure(
                bg=theme["button_bg"],
                fg=theme["button_fg"],
                activebackground=theme["button_bg_active"],
                activeforeground=theme["button_fg_active"],
            )
        self._refresh_title_button_images()

    def apply_theme(self, theme_id: int, *, save: bool = True) -> None:
        self.theme_id = int(theme_id) % len(self.app.note_themes)
        self._apply_theme_colors()
        if save:
            self.app.schedule_save()

    def cycle_theme(self) -> None:
        preserve_preview_mode = self._in_nonediting_preview_mode()
        self.apply_theme(self.theme_id + 1, save=True)
        if preserve_preview_mode:
            self._cancel_pending_text_focus()
            return
        self._schedule_text_focus_if_needed()

    def toggle_layer(self) -> None:
        preserve_preview_mode = self._in_nonediting_preview_mode()
        self.layer_mode = "under" if self.layer_mode == "over" else "over"
        self._apply_window_layer(save=True)
        if preserve_preview_mode:
            self._cancel_pending_text_focus()
            return
        self._schedule_text_focus_if_needed()

    def _min_window_height(self, expanded: bool | None = None) -> int:
        if self.is_collapsed:
            return COLLAPSED_NOTE_HEADER_HEIGHT + WINDOW_FRAME_PADDING
        if expanded is None:
            expanded = self.controls_visible
        header_h = HEADER_EXPANDED_HEIGHT if expanded else HEADER_COLLAPSED_HEIGHT
        return MIN_BODY_HEIGHT + header_h + WINDOW_FRAME_PADDING

    def _set_window_geometry(self, width: int, height: int, x: int | None = None, y: int | None = None) -> None:
        width = max(MIN_WIDTH, int(width))
        height = max(self._min_window_height(), int(height))
        if x is None:
            x = int(self.window.winfo_x())
        if y is None:
            y = int(self.window.winfo_y())
        bounds = get_virtual_screen_bounds()
        x, y = clamp_to_bounds(int(x), int(y), width, height, bounds)
        self.window.geometry(f"{width}x{height}+{x}+{y}")

    def toggle_collapsed(
        self,
        *,
        focus_editor_on_expand: bool = True,
        show_controls_on_expand: bool | None = None,
    ) -> None:
        if self.is_collapsed:
            self._enter_expanded_intent(
                focus_editor_on_expand=focus_editor_on_expand,
                show_controls_on_expand=show_controls_on_expand,
            )
            self._apply_visual_state(resize_window=True)
            if focus_editor_on_expand:
                self._schedule_text_focus_if_needed()
            self.app.schedule_save()
            return

        self.body_height = self.current_body_height()
        self._enter_collapsed_intent()
        self._apply_visual_state(resize_window=True)
        self.app.schedule_save()

    def hide_controls(self) -> None:
        if self.is_collapsed:
            return
        if not self.controls_visible:
            return
        active_preview = bool(
            self._focus_inside_note()
            and self._supports_nonediting_preview_surface()
        )
        self._enter_nonediting_preview_intent(active_preview=active_preview)
        self._apply_visual_state(resize_window=True)

    def show_controls(self) -> None:
        if self.is_collapsed:
            return
        if getattr(self, "read_only", False):
            return
        if self.controls_visible:
            return
        self._enter_editor_intent()
        self._apply_visual_state(resize_window=True)

    def _drag_start(self, event: tk.Event) -> None:
        self.drag_moved = False
        self.drag_origin = (event.x_root, event.y_root, self.window.winfo_x(), self.window.winfo_y())

    def _drag_motion(self, event: tk.Event) -> None:
        if not self.drag_origin:
            return
        start_x_root, start_y_root, win_x, win_y = self.drag_origin
        dx = event.x_root - start_x_root
        dy = event.y_root - start_y_root
        if abs(dx) > 2 or abs(dy) > 2:
            self.drag_moved = True
        self.window.geometry(f"+{win_x + dx}+{win_y + dy}")

    def _header_press(self, event: tk.Event) -> str:
        self.pending_header_click_activation = not self._is_interactively_active()
        self._drag_start(event)
        return "break"

    def _focus_text_force(self) -> None:
        if self.is_collapsed:
            return
        if self.app.last_active_note_id != self.note_id:
            return
        self._clear_nonediting_preview_intent()
        try:
            self.text.focus_force()
        except tk.TclError:
            return

    def _run_scheduled_text_focus(self) -> None:
        mode = self._text_focus_after_mode
        self._text_focus_after_id = None
        self._text_focus_after_mode = None
        if mode == "force":
            self._focus_text_force()
            return
        if mode == "if_needed":
            self._focus_text_if_needed()

    def _schedule_text_focus(self, mode: str) -> None:
        current_mode = self._text_focus_after_mode
        if current_mode == "force" and mode == "if_needed":
            return
        if self._text_focus_after_id is not None:
            _safe_tk(self.window.after_cancel, self._text_focus_after_id)
        self._text_focus_after_mode = mode
        try:
            self._text_focus_after_id = self.window.after_idle(self._run_scheduled_text_focus)
        except tk.TclError:
            self._text_focus_after_id = None
            self._text_focus_after_mode = None

    def _schedule_text_focus_force(self) -> None:
        self._schedule_text_focus("force")

    def _schedule_text_focus_if_needed(self) -> None:
        self._schedule_text_focus("if_needed")

    def _focus_window_for_passive_reopen(self) -> None:
        if self.is_collapsed or not self.passive_header_reopen_active:
            return
        if self.app.last_active_note_id != self.note_id:
            return
        try:
            self.window.focus_force()
        except tk.TclError:
            return

    def _expand_from_header_click(self) -> None:
        self._enter_nonediting_preview_intent(passive_reopen=True)
        self.toggle_collapsed(
            focus_editor_on_expand=False,
            show_controls_on_expand=False,
        )
        self._focus_window_for_passive_reopen()
        self._schedule_idle_window_callback(
            self._focus_window_for_passive_reopen,
            key="passive_reopen_focus",
        )

    def _activate_from_header_click(self, *, expand_from_collapsed: bool) -> None:
        self.app.mark_note_active(self.note_id)
        try:
            self.window.focus_force()
        except tk.TclError:
            return
        if expand_from_collapsed:
            self._expand_from_header_click()
            return
        if self.is_collapsed:
            try:
                self.window.focus_force()
            except tk.TclError:
                return
            return
        self.show_controls()
        self._schedule_text_focus_force()

    def _reactivate_from_header_click(self) -> None:
        self.app.mark_note_active(self.note_id)
        try:
            self.window.focus_force()
        except tk.TclError:
            return
        self.app.clear_note_reactivation()
        if self.is_collapsed:
            return
        self.show_controls()

    def _drag_stop(self, _event: tk.Event) -> None:
        if self.drag_origin is None:
            self.drag_moved = False
            self.pending_header_click_activation = False
            return
        started_inactive = self.pending_header_click_activation
        click_without_drag = not self.drag_moved
        if getattr(self, "read_only", False):
            self.drag_origin = None
            self.drag_moved = False
            self.pending_header_click_activation = False
            self.snap_inside_virtual_screen()
            return
        should_reactivate_from_click = (
            started_inactive
            and click_without_drag
            and self.app.should_reactivate_note_click()
        )
        should_activate_from_click = self.pending_header_click_activation and click_without_drag
        should_expand_from_click = self.is_collapsed and click_without_drag
        should_collapse_from_click = not started_inactive and not self.is_collapsed and click_without_drag
        self.drag_origin = None
        self.drag_moved = False
        self.pending_header_click_activation = False
        self.snap_inside_virtual_screen()
        if should_reactivate_from_click:
            self._reactivate_from_header_click()
            return
        if should_activate_from_click:
            self._activate_from_header_click(expand_from_collapsed=should_expand_from_click)
            return
        if should_expand_from_click:
            self._expand_from_header_click()
            return
        if should_collapse_from_click:
            self.toggle_collapsed()
            return
        if not self.is_collapsed and not started_inactive and self.controls_visible:
            self._schedule_text_focus_if_needed()
        self.app.schedule_save()

    def _resize_start(self, event: tk.Event, edge: str) -> None:
        self.show_controls()
        self.resize_origin = (
            event.x_root,
            event.y_root,
            self.window.winfo_width(),
            self.window.winfo_height(),
            self.window.winfo_x(),
            self.window.winfo_y(),
            edge,
        )

    def _resize_motion(self, event: tk.Event) -> str | None:
        if not self.resize_origin:
            return None
        start_x_root, start_y_root, start_w, start_h, start_x, start_y, edge = self.resize_origin
        dx = event.x_root - start_x_root
        dy = event.y_root - start_y_root

        new_w = start_w
        new_h = start_h
        new_x = start_x
        new_y = start_y

        if "w" in edge:
            new_w = max(MIN_WIDTH, start_w - dx)
            new_x = start_x + (start_w - new_w)
        elif "e" in edge:
            new_w = max(MIN_WIDTH, start_w + dx)

        if not self.is_collapsed:
            min_h = self._min_window_height()
            if "n" in edge:
                new_h = max(min_h, start_h - dy)
                new_y = start_y + (start_h - new_h)
            elif "s" in edge:
                new_h = max(min_h, start_h + dy)

        self.window.geometry(f"{new_w}x{new_h}+{new_x}+{new_y}")
        if self.is_collapsed:
            self._refresh_header_text()
        return "break"

    def _resize_stop(self, _event: tk.Event) -> str | None:
        if not self.resize_origin:
            return None
        self.resize_origin = None
        self.snap_inside_virtual_screen()
        if not self.is_collapsed:
            self.body_height = self.current_body_height()
        self._refresh_header_text()
        if getattr(self, "read_only", False):
            return "break"
        self.app.schedule_save()
        return "break"

    def _on_focus_in(self, _event: tk.Event) -> None:
        self._schedule_focus_sync()

    def _on_focus_out(self, _event: tk.Event) -> None:
        self._schedule_focus_sync()

    def _on_text_focus_in(self, _event: tk.Event) -> None:
        if self.is_collapsed:
            return
        if self.app.last_active_note_id != self.note_id:
            return
        # Focus-in can beat a pending <<Modified>> event after a fast same-note edit.
        # Avoid refreshing lazy markdown-analysis state unless this note is already in
        # a non-editing preview mode that actually needs repair.
        view_state = self._note_view_state(include_preview_eligibility=False)
        if not view_state.has_nonediting_preview_intent():
            return
        if not self._should_show_nonediting_preview():
            return
        self._apply_visual_state(resize_window=False)

    def _on_preview_configure(self, _event: tk.Event) -> None:
        if self.preview.winfo_manager() and not self._should_show_live_markdown_preview():
            self._render_preview_surface()
            return
        self._refresh_live_markdown_editor_overlay()

    def _window_needs_desktop_restore(self) -> bool:
        try:
            hwnd = get_tk_root_window(self.window)
        except tk.TclError:
            return False
        try:
            cloak_state = get_dwm_cloak_state(hwnd)
            return (
                bool(user32.IsIconic(hwnd))
                or not bool(user32.IsWindowVisible(hwnd))
                or bool(cloak_state and not is_shell_managed_cloak(cloak_state))
            )
        except Exception:
            return False

    def needs_desktop_shell_z_order_repair(self) -> bool:
        try:
            hwnd = get_tk_root_window(self.window)
        except tk.TclError:
            return False
        try:
            return desktop_shell_covers_window(hwnd)
        except Exception:
            return False

    def refresh_under_layer_below_apps(self) -> bool:
        if self.layer_mode != "under":
            return False
        try:
            hwnd = get_tk_root_window(self.window)
        except tk.TclError:
            return False
        self._cancel_tracked_window_callback("desktop_override_lift")
        self.desktop_override_active = False
        self.desktop_override_streak = 0
        self.shell_cover_streak = 0
        self._apply_window_layer(save=False, hwnd=hwnd)
        return True

    def _on_window_unmap(self, _event: tk.Event) -> None:
        # Windows "minimize all/show desktop" can unmap tool windows; restore them.
        if not self._window_needs_desktop_restore():
            return
        self.app.arm_note_reactivation()
        self._schedule_window_callback(0, self.ensure_visible, key="ensure_visible")

    def create_neighbor_note(self) -> None:
        self.app.create_note(near=self, inherit_from=self)

    def close(self) -> None:
        if getattr(self, "read_only", False):
            self.app.dismiss_archived_note_preview(self)
            return
        self.app.remove_note(self.note_id)

    def current_body_height(self) -> int:
        if self.is_collapsed:
            return max(MIN_BODY_HEIGHT, int(self.body_height))
        self.window.update_idletasks()
        header_h = self._current_header_height()
        return max(MIN_BODY_HEIGHT, int(self.window.winfo_height()) - header_h - WINDOW_FRAME_PADDING)

    def snapshot(self) -> dict[str, object]:
        if self.resident_hidden:
            x, y, width, body_height, is_collapsed = self._resident_hidden_geometry
            header_height = COLLAPSED_NOTE_HEADER_HEIGHT if is_collapsed else HEADER_COLLAPSED_HEIGHT
            return {
                "id": self.note_id,
                "x": x,
                "y": y,
                "width": max(MIN_WIDTH, width),
                "height": (
                    COLLAPSED_NOTE_HEADER_HEIGHT + WINDOW_FRAME_PADDING
                    if is_collapsed
                    else max(MIN_BODY_HEIGHT, body_height) + header_height + WINDOW_FRAME_PADDING
                ),
                "body_height": max(MIN_BODY_HEIGHT, body_height),
                "text": self.text.get("1.0", "end-1c"),
                "theme_id": int(self.theme_id),
                "layer_mode": self.layer_mode,
                "collapsed": is_collapsed,
            }
        self.window.update_idletasks()
        body_height = self.current_body_height()
        payload: dict[str, object] = {
            "id": self.note_id,
            "x": int(self.window.winfo_x()),
            "y": int(self.window.winfo_y()),
            "width": int(max(MIN_WIDTH, self.window.winfo_width())),
            "height": int(max(self._min_window_height(), self.window.winfo_height())),
            "body_height": int(body_height),
            "text": self.text.get("1.0", "end-1c"),
            "theme_id": int(self.theme_id),
            "layer_mode": self.layer_mode,
            "collapsed": bool(self.is_collapsed),
        }
        return payload

    def snap_inside_virtual_screen(self) -> None:
        self.window.update_idletasks()
        width = int(max(MIN_WIDTH, self.window.winfo_width()))
        height = int(max(self._min_window_height(), self.window.winfo_height()))
        x = int(self.window.winfo_x())
        y = int(self.window.winfo_y())
        bounds = get_virtual_screen_bounds()
        new_x, new_y = clamp_to_bounds(x, y, width, height, bounds)
        if new_x != x or new_y != y:
            self.window.geometry(f"{width}x{height}+{new_x}+{new_y}")

    def reveal_from_resident(self) -> bool:
        if not self.resident_hidden:
            return False
        self.resident_hidden = False
        _safe_tk(self.window.deiconify)
        self._apply_os_window_traits()
        return True

    def _raise_above_desktop_shell(self, hwnd: int) -> None:
        if self.layer_mode == "over":
            self.window.attributes("-topmost", True)
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
            return
        self._apply_under_desktop_override(hwnd)

    def ensure_visible(self, desktop_mode: bool | None = None, *, allow_z_order_repair: bool = True) -> None:
        if self.resident_hidden:
            return
        try:
            if not self.window.winfo_exists():
                return
            hwnd = get_tk_root_window(self.window)
        except tk.TclError:
            return

        if desktop_mode is None:
            desktop_mode = desktop_shell_is_foreground()

        try:
            iconic = bool(user32.IsIconic(hwnd))
            visible = bool(user32.IsWindowVisible(hwnd))
            cloak_state = get_dwm_cloak_state(hwnd)
            if not iconic and visible and is_shell_managed_cloak(cloak_state):
                self.shell_cover_streak = 0
                self._schedule_idle_window_callback(
                    self._refresh_header_text,
                    key="deferred_refresh_header_text",
                )
                return

            pre_sync_shell_covered = desktop_shell_covers_window(hwnd)
            if allow_z_order_repair:
                self._sync_desktop_override(
                    bool(desktop_mode),
                    shell_covered=pre_sync_shell_covered,
                    hwnd=hwnd,
                )
            shell_covered = desktop_shell_covers_window(hwnd)
            changed_state = False
            if iconic:
                self.shell_cover_streak = 0
                user32.ShowWindow(hwnd, SW_RESTORE)
                changed_state = True
            elif not visible:
                self.shell_cover_streak = 0
                user32.ShowWindow(hwnd, SW_SHOWNA)
                changed_state = True
            elif cloak_state:
                self.shell_cover_streak = 0
                set_dwm_bool_attribute(hwnd, DWMWA_CLOAK, False)
                user32.ShowWindow(hwnd, SW_SHOWNA)
                changed_state = True

            if not allow_z_order_repair and not changed_state:
                self.shell_cover_streak = 0
                self._schedule_idle_window_callback(
                    self._refresh_header_text,
                    key="deferred_refresh_header_text",
                )
                return

            if self.layer_mode == "under":
                if self.desktop_override_active and (shell_covered or changed_state):
                    self.shell_cover_streak = 0
                    if changed_state or self._desktop_override_reapply_due():
                        self._apply_window_layer(save=False, hwnd=hwnd)
                        changed_state = True
                    else:
                        self._schedule_idle_window_callback(
                            self._refresh_header_text,
                            key="deferred_refresh_header_text",
                        )
                        return
                else:
                    self.shell_cover_streak = 0
                    if changed_state and not self.desktop_override_active:
                        self._schedule_idle_window_callback(
                            self._apply_os_window_traits,
                            key="deferred_apply_os_window_traits",
                        )
                    self._schedule_idle_window_callback(
                        self._refresh_header_text,
                        key="deferred_refresh_header_text",
                    )
                    return
            else:
                in_focus_grace = (time.monotonic() - self.last_focus_transition_at) * 1000.0 < FOCUS_TRANSITION_GRACE_MS
                if shell_covered and in_focus_grace and not desktop_mode and not changed_state:
                    self.shell_cover_streak = 0
                    return
                if shell_covered:
                    self.shell_cover_streak += 1
                else:
                    self.shell_cover_streak = 0
                if shell_covered and self.shell_cover_streak >= SHELL_COVER_STREAK_REQUIRED:
                    self.shell_cover_streak = 0
                    self._raise_above_desktop_shell(hwnd)
                    changed_state = True
                elif not changed_state:
                    return
        except Exception:
            return

        if not self.desktop_override_active and not desktop_shell_covers_window(hwnd):
            self._schedule_idle_window_callback(
                self._apply_os_window_traits,
                key="deferred_apply_os_window_traits",
            )
        self._schedule_idle_window_callback(
            self._refresh_header_text,
            key="deferred_refresh_header_text",
        )

    def destroy(self) -> None:
        self._hide_button_hint()
        self._cancel_pending_focus_work()
        try:
            shell32.DragAcceptFiles(wintypes.HWND(get_tk_root_window(self.window)), False)
        except Exception:
            pass
        if self._native_prev_wndproc is not None:
            try:
                hwnd = get_tk_root_window(self.window)
                _set_window_long(hwnd, GWL_WNDPROC, _LONG_PTR(self._native_prev_wndproc))
            except Exception:
                pass
        self._native_wndproc = None
        self._native_prev_wndproc = None
        for after_id in self._trait_after_ids:
            _safe_tk(self.window.after_cancel, after_id)
        self._trait_after_ids.clear()
        self._trait_after_ids_by_key.clear()
        self.window.destroy()


class ClosedNotesBinWindow:
    """Show the recoverable closed-note archive on the Tk thread."""

    def __init__(self, app: "StickyApp") -> None:
        self.app = app
        self.entry_ids: list[int] = []
        self.window = tk.Toplevel(app.root)
        self.window.withdraw()
        self.window.title(f"{APP_NAME} Bin")
        self.window.geometry("520x360")
        self.window.minsize(360, 240)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        self.window.bind("<Escape>", self._hide_event)

        container = tk.Frame(self.window, padx=12, pady=12)
        container.pack(fill="both", expand=True)

        heading = tk.Label(container, text="Closed notes", anchor="w")
        heading.pack(fill="x", pady=(0, 8))

        list_frame = tk.Frame(container)
        list_frame.pack(fill="both", expand=True)
        scrollbar = tk.Scrollbar(list_frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.listbox = tk.Listbox(
            list_frame,
            activestyle="dotbox",
            exportselection=False,
            selectmode=tk.BROWSE,
            yscrollcommand=scrollbar.set,
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self._selection_changed)
        self.listbox.bind("<Double-Button-1>", self._view_event)
        self.listbox.bind("<Return>", self._view_event)
        self.listbox.bind("<Control-Return>", self._restore_event)

        button_row = tk.Frame(container)
        button_row.pack(fill="x", pady=(10, 0))
        self.view_button = tk.Button(button_row, text="View", command=self.view_selected)
        self.view_button.pack(side="left")
        self.restore_button = tk.Button(button_row, text="Restore", command=self.restore_selected)
        self.restore_button.pack(side="left", padx=(8, 0))
        tk.Button(button_row, text="Close", command=self.hide).pack(side="right")
        self.refresh()

    def refresh(self) -> None:
        selected_id: int | None = None
        selection = self.listbox.curselection()
        if selection and selection[0] < len(self.entry_ids):
            selected_id = self.entry_ids[selection[0]]

        entries = closed_note_bin_entries(self.app.closed_notes)
        self.entry_ids = [entry.note_id for entry in entries]
        self.listbox.delete(0, tk.END)
        if not entries:
            self.listbox.insert(tk.END, "Bin is empty.")
            self.view_button.configure(state=tk.DISABLED)
            self.restore_button.configure(state=tk.DISABLED)
            return

        for entry in entries:
            self.listbox.insert(tk.END, entry.label)
        selected_index = self.entry_ids.index(selected_id) if selected_id in self.entry_ids else 0
        self.listbox.selection_set(selected_index)
        self.listbox.activate(selected_index)
        self.listbox.see(selected_index)
        self.view_button.configure(state=tk.NORMAL)
        self.restore_button.configure(state=tk.NORMAL)

    def show(self) -> None:
        self.refresh()
        self.window.deiconify()
        self.window.lift()
        self.listbox.focus_set()

    def hide(self) -> None:
        self.app.dismiss_archived_note_preview()
        self.window.withdraw()

    def view_selected(self) -> None:
        selection = self.listbox.curselection()
        if not selection or selection[0] >= len(self.entry_ids):
            return
        self.app.open_archived_note_preview(self.entry_ids[selection[0]])

    def restore_selected(self) -> None:
        selection = self.listbox.curselection()
        if not selection or selection[0] >= len(self.entry_ids):
            return
        self.app.dismiss_archived_note_preview()
        self.app.reopen_closed_note(self.entry_ids[selection[0]])

    def _selection_changed(self, _event: tk.Event) -> None:
        has_note = bool(self.listbox.curselection()) and bool(self.entry_ids)
        self.view_button.configure(state=tk.NORMAL if has_note else tk.DISABLED)
        self.restore_button.configure(state=tk.NORMAL if has_note else tk.DISABLED)

    def _view_event(self, _event: tk.Event) -> str:
        self.view_selected()
        return "break"

    def _restore_event(self, _event: tk.Event) -> str:
        self.restore_selected()
        return "break"

    def _hide_event(self, _event: tk.Event) -> str:
        self.hide()
        return "break"


def prepare_single_instance_coordinator(app_dir: Path) -> SingleInstanceCoordinator | None:
    coordinator = SingleInstanceCoordinator(app_dir)
    if coordinator.try_acquire_primary():
        return coordinator
    coordinator.signal_existing_instance()
    coordinator.close()
    return None


class StickyApp:
    def __init__(
        self,
        *,
        instance_coordinator: SingleInstanceCoordinator | None = None,
        resident: bool = False,
    ) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self.notes: dict[int, StickyNoteWindow] = {}
        self.closed_notes: list[dict[str, object]] = []
        self.closed_notes_bin_window: ClosedNotesBinWindow | None = None
        self.archived_note_preview: StickyNoteWindow | None = None
        self.note_themes = NOTE_THEMES
        self.next_id = 1
        self.save_after_id: str | None = None
        self.periodic_save_after_id: str | None = None
        self.minimize_guard_after_id: str | None = None
        self.desktop_shell_recovery_streak = 0
        self.runtime_command_after_id: str | None = None
        self.last_active_note_id: int | None = None
        self.note_reactivation_pending = False
        self.exit_requested = False
        self.exit_save_committed = False
        self.last_save_barrier_error: dict[str, str] | None = None
        self.last_notified_message: dict[str, str] | None = None
        self.app_dir = resolve_app_dir()
        self.data_path = self.app_dir / "notes.json"
        self.backup_path = self.data_path.with_suffix(f"{self.data_path.suffix}.bak")
        self.daily_backup_dir = self.app_dir / DAILY_BACKUP_DIR_NAME
        self.attachments_dir = self.app_dir / ATTACHMENTS_DIR_NAME
        self.legacy_data_path = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME / "notes.json"
        self.legacy_backup_path = self.legacy_data_path.with_suffix(f"{self.legacy_data_path.suffix}.bak")
        self.markdown_image_cache: dict[str, bytes | None] = {}
        self.instance_coordinator = instance_coordinator
        self.tray_command_queue: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.tray_icon = (
            SystemTrayController(self.tray_command_queue.put)
            if self.instance_coordinator is not None
            else None
        )
        self._create_notes_resident_hidden = bool(resident)

        for action in GLOBAL_CONTROL_ACTIONS:
            for sequence in NOTE_COMMANDS_BY_ACTION[action].bind_sequences:
                self.root.bind_all(sequence, lambda event, action_name=action: self._handle_global_command_event(action_name, event), add="+")
        self.root.bind_all("<Control-KeyPress>", self._global_control_keypress, add="+")

        self._migrate_legacy_data_if_needed()
        self._load_notes()
        if not self.notes and not resident:
            self.create_note()
        self._create_notes_resident_hidden = False
        self.periodic_save_after_id = self.root.after(AUTOSAVE_INTERVAL_MS, self._periodic_autosave)
        self.minimize_guard_after_id = self.root.after(MINIMIZE_GUARD_INTERVAL_MS, self._minimize_guard_tick)
        if self.instance_coordinator is not None or self.tray_icon is not None:
            self.runtime_command_after_id = self.root.after(INSTANCE_COMMAND_POLL_MS, self._poll_runtime_commands)

    @staticmethod
    def _to_int(value: object, default: int) -> int:
        try:
            return int(value)  # type: ignore[arg-type]
        except Exception:
            return default

    def _move_file_if_possible(self, source: Path, target: Path) -> bool:
        if not source.exists():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(source, target)
            return True
        except Exception:
            try:
                shutil.copy2(source, target)
                source.unlink()
                return True
            except Exception:
                return False

    def _migrate_legacy_data_if_needed(self) -> None:
        # Migrate old %APPDATA% storage to local project directory once.
        if self.data_path.exists() or self.backup_path.exists():
            return
        moved_data = self._move_file_if_possible(self.legacy_data_path, self.data_path)
        moved_backup = self._move_file_if_possible(self.legacy_backup_path, self.backup_path)
        if moved_data or moved_backup:
            try:
                legacy_dir = self.legacy_data_path.parent
                if legacy_dir.exists() and not any(legacy_dir.iterdir()):
                    legacy_dir.rmdir()
            except Exception:
                pass

    def mark_note_active(self, note_id: int) -> None:
        if note_id not in self.notes:
            return
        active_note = self.notes[note_id]
        self.last_active_note_id = note_id
        for other_note_id, note in self.notes.items():
            if other_note_id == note_id:
                continue
            cancel_focus_work = getattr(note, "_cancel_pending_focus_work", None)
            if callable(cancel_focus_work):
                cancel_focus_work()
            hide_controls = getattr(note, "hide_controls", None)
            if callable(hide_controls):
                hide_controls()
        promote = getattr(active_note, "_promote_for_activation", None)
        if callable(promote):
            promote()

    def arm_note_reactivation(self) -> None:
        self.note_reactivation_pending = True

    def clear_note_reactivation(self) -> None:
        self.note_reactivation_pending = False

    def should_reactivate_note_click(self) -> bool:
        return self.note_reactivation_pending

    def _note_windows_with_preview(self) -> tuple[StickyNoteWindow, ...]:
        note_windows = list(self.notes.values())
        archived_preview = getattr(self, "archived_note_preview", None)
        if archived_preview is not None:
            note_windows.append(archived_preview)
        return tuple(note_windows)

    def focus_inside_any_note(self) -> bool:
        try:
            focus_widget = self.root.focus_get()
        except tk.TclError:
            return False
        if focus_widget is None:
            return False
        return any(note._belongs_to_note(focus_widget) for note in self._note_windows_with_preview())

    def foreground_inside_any_note(self) -> bool:
        try:
            foreground_hwnd = get_root_window(int(user32.GetForegroundWindow() or 0))
        except Exception:
            return False
        if foreground_hwnd <= 0:
            return False
        for note in self._note_windows_with_preview():
            try:
                if get_tk_root_window(note.window) == foreground_hwnd:
                    return True
            except Exception:
                continue
        return False

    def _get_last_active_note(self) -> StickyNoteWindow | None:
        if self.last_active_note_id is None:
            return None
        return self.notes.get(self.last_active_note_id)

    def _resolve_inherit_source(
        self,
        inherit_from: StickyNoteWindow | None,
        from_load: bool,
    ) -> StickyNoteWindow | None:
        if from_load:
            return None
        if inherit_from is not None:
            return inherit_from
        return self._get_last_active_note()

    def _store_closed_note_snapshot(self, snapshot: dict[str, object]) -> None:
        archived_state, _changed = deserialize_note_payload_item(snapshot)
        if archived_state is None or archived_state.note_id is None:
            return
        archived = archived_state.as_closed().to_payload_item()
        for idx, existing in enumerate(self.closed_notes):
            if isinstance(existing, dict) and existing.get("id") == archived_state.note_id:
                self.closed_notes.pop(idx)
                break
        self.closed_notes.append(archived)
        self._refresh_closed_notes_bin()

    def _refresh_closed_notes_bin(self) -> None:
        archived_preview = getattr(self, "archived_note_preview", None)
        if (
            archived_preview is not None
            and closed_note_archive_match(self.closed_notes, archived_preview.note_id) is None
        ):
            self.dismiss_archived_note_preview(archived_preview)
        bin_window = getattr(self, "closed_notes_bin_window", None)
        if bin_window is not None:
            bin_window.refresh()

    def show_closed_notes_bin(self) -> None:
        if self.closed_notes_bin_window is None:
            self.closed_notes_bin_window = ClosedNotesBinWindow(self)
        self.closed_notes_bin_window.show()

    def open_archived_note_preview(self, note_id: int) -> StickyNoteWindow | None:
        if note_id in self.notes:
            return None
        archive_match = closed_note_archive_match(self.closed_notes, note_id)
        if archive_match is None:
            return None
        _archived, archived_state = archive_match

        width = max(MIN_WIDTH, int(archived_state.width))
        body_height = max(MIN_BODY_HEIGHT, int(archived_state.body_height))
        full_height = body_height + HEADER_COLLAPSED_HEIGHT + WINDOW_FRAME_PADDING
        x, y = clamp_to_bounds(
            int(archived_state.x),
            int(archived_state.y),
            width,
            full_height,
            get_virtual_screen_bounds(),
        )

        self.dismiss_archived_note_preview()
        preview = StickyNoteWindow(
            app=self,
            note_id=note_id,
            x=x,
            y=y,
            width=width,
            body_height=body_height,
            is_collapsed=False,
            text_value=archived_state.text,
            theme_id=archived_state.theme_id,
            layer_mode="over",
            tag_spans=None,
            read_only=True,
        )
        self.archived_note_preview = preview
        preview._enter_nonediting_preview_intent(active_preview=True)
        preview._apply_visual_state(resize_window=False)
        self._repair_new_note_visibility_for_activation(preview)
        preview.window.focus_force()
        return preview

    def dismiss_archived_note_preview(self, expected: StickyNoteWindow | None = None) -> bool:
        preview = getattr(self, "archived_note_preview", None)
        if preview is None or (expected is not None and preview is not expected):
            return False
        self.archived_note_preview = None
        preview.destroy()
        return True

    def _global_new_note(self, _event: tk.Event) -> str:
        self.create_note()
        return "break"

    def _global_save(self, _event: tk.Event) -> str:
        self.save_now()
        return "break"

    def _global_import_file(self, _event: tk.Event) -> str:
        self.prompt_import_from_file()
        return "break"

    def _global_reopen_last_closed_note(self, _event: tk.Event) -> str:
        self.reopen_last_closed_note()
        return "break"

    def _handle_global_command_event(self, action: str, event: tk.Event) -> str | None:
        if action == "new_note":
            return self._global_new_note(event)
        if action == "save":
            return self._global_save(event)
        if action == "import_file":
            return self._global_import_file(event)
        if action == "reopen_closed":
            return self._global_reopen_last_closed_note(event)
        return None

    def _global_control_keypress(self, event: tk.Event) -> str | None:
        action = StickyNoteWindow._shortcut_action_for_keypress(
            str(getattr(event, "keysym", "")),
            int(event.keycode),
            int(event.state),
        )
        active_note = self._get_last_active_note()
        if action in GLOBAL_CONTROL_ACTIONS:
            return self._handle_global_command_event(action, event)
        if action == "toggle_layer" and active_note is not None:
            active_note.toggle_layer()
            return "break"
        if action == "next_color" and active_note is not None:
            active_note.cycle_theme()
            return "break"
        if action == "toggle_collapsed" and active_note is not None:
            active_note.toggle_collapsed()
            return "break"
        if action in NOTE_COMMANDS_BY_ACTION and active_note is not None:
            return active_note._handle_note_command_event(action)
        return None

    def _payload_snapshot(self) -> dict[str, object]:
        active_notes: list[PersistedNoteState] = []
        for note_id in sorted(self.notes.keys()):
            snapshot_state, _changed = deserialize_note_payload_item(self.notes[note_id].snapshot())
            if snapshot_state is not None:
                active_notes.append(snapshot_state)

        archived_notes: list[PersistedNoteState] = []
        for item in self.closed_notes:
            archived_state, _changed = deserialize_note_payload_item(dict(item) if isinstance(item, dict) else item)
            if archived_state is not None:
                archived_notes.append(archived_state.as_closed())

        active_id = self.last_active_note_id if self.last_active_note_id in self.notes else None
        return PersistedNoteCollection(
            next_id=self.next_id,
            last_active_note_id=active_id,
            notes=tuple(active_notes + archived_notes),
        ).to_payload()

    def _referenced_attachment_names(self, payload: dict[str, object] | None = None) -> set[str]:
        if payload is None:
            payload = self._payload_snapshot()
        raw_notes = payload.get("notes", []) if isinstance(payload, dict) else []
        if not isinstance(raw_notes, list):
            return set()
        referenced: set[str] = set()
        for item in raw_notes:
            if not isinstance(item, dict):
                continue
            raw_text = item.get("text", "")
            text_value = raw_text if isinstance(raw_text, str) else str(raw_text)
            referenced.update(markdown_attachment_names_from_text(text_value))
        return referenced

    def prune_orphan_attachments(
        self,
        *,
        payload: dict[str, object] | None = None,
        grace_seconds: int = ATTACHMENT_ORPHAN_GRACE_SECONDS,
        now: float | None = None,
    ) -> tuple[Path, ...]:
        attachments_dir = getattr(self, "attachments_dir", None)
        if not isinstance(attachments_dir, Path):
            return ()
        if not attachments_dir.exists():
            return ()
        referenced_names = self._referenced_attachment_names(payload)
        timestamp_now = time.time() if now is None else float(now)
        grace = max(0, int(grace_seconds))
        trash_dir = attachments_dir / ATTACHMENTS_TRASH_DIR_NAME
        moved: list[Path] = []
        for path in sorted(attachments_dir.iterdir(), key=lambda candidate: candidate.name.lower()):
            if path.name == ATTACHMENTS_TRASH_DIR_NAME or not path.is_file():
                continue
            if path.name in referenced_names:
                continue
            try:
                age_seconds = timestamp_now - path.stat().st_mtime
            except OSError:
                continue
            if age_seconds < grace:
                continue
            try:
                destination = unique_attachment_path(trash_dir, path.name)
                path.replace(destination)
            except OSError:
                continue
            moved.append(destination)
        return tuple(moved)

    @staticmethod
    def _write_json_payload(path: Path, payload: dict[str, object]) -> Path:
        StickyApp._atomic_write_text(path, json.dumps(payload, indent=2))
        return path

    @staticmethod
    def _read_json_payload(path: Path) -> dict[str, object]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JSON note data must be an object.")
        return payload

    def _note_create_kwargs_from_payload_item(
        self,
        item: dict[str, object],
        *,
        imported_offset: int = 0,
        force_new_id: bool = False,
    ) -> dict[str, object]:
        note_state, _changed = deserialize_note_payload_item(item)
        if note_state is None:
            raise ValueError("JSON note data must contain a note object.")
        return note_state.to_create_kwargs(imported_offset=imported_offset, force_new_id=force_new_id, from_load=True)

    def _focus_note_after_batch_change(self, note: StickyNoteWindow | None) -> None:
        if note is None:
            return
        self.mark_note_active(note.note_id)
        if note.is_collapsed:
            try:
                note.window.focus_force()
            except tk.TclError:
                return
            return
        note.show_controls()
        note._schedule_text_focus_force()

    def _try_focus_note_after_batch_change(self, note: StickyNoteWindow | None) -> None:
        try:
            self._focus_note_after_batch_change(note)
        except Exception:
            pass

    def _restore_primary_payload(self, payload: dict[str, object]) -> None:
        try:
            self._atomic_write_text(self.data_path, json.dumps(payload, indent=2))
        except Exception:
            pass

    def _dialog_parent(self, parent_window: object | None = None) -> object:
        if parent_window is not None:
            return parent_window
        active_note = self._get_last_active_note()
        if active_note is not None:
            return active_note.window
        return self.root

    def export_note_to_path(self, note: StickyNoteWindow, path: Path) -> Path:
        target_path = Path(path)
        note_state, _changed = deserialize_note_payload_item(note.snapshot())
        if note_state is None:
            raise ValueError("Unable to serialize note state.")
        suffix = target_path.suffix.lower()
        if suffix == ".json":
            payload = PersistedNoteCollection(
                next_id=max(self.next_id, (note_state.note_id or 0) + 1),
                last_active_note_id=note_state.note_id,
                notes=(note_state,),
            ).to_payload()
            return self._write_json_payload(target_path, payload)
        self._atomic_write_text(target_path, note_state.text)
        return target_path

    def export_all_notes_to_path(self, path: Path) -> Path:
        target_path = Path(path)
        return self._write_json_payload(target_path, self._payload_snapshot())

    def import_from_path(self, path: Path) -> int:
        source_path = Path(path)
        suffix = source_path.suffix.lower()
        previous_payload = self._payload_snapshot()
        if suffix in {".md", ".markdown", ".txt"}:
            existing_note_ids = set(self.notes.keys())
            previous_next_id = self.next_id
            previous_last_active_id = self.last_active_note_id
            previous_closed_notes = [dict(item) if isinstance(item, dict) else item for item in self.closed_notes]
            imported_note = None
            try:
                imported_note = self.create_note(
                    inherit_from=self._get_last_active_note(),
                    text_value=source_path.read_text(encoding="utf-8"),
                )
                if imported_note is not None:
                    self.save_now()
                    self._try_focus_note_after_batch_change(imported_note)
            except Exception:
                for note_id in list(self.notes.keys()):
                    if note_id in existing_note_ids:
                        continue
                    note = self.notes.pop(note_id, None)
                    if note is not None:
                        try:
                            note.destroy()
                        except Exception:
                            pass
                self.next_id = previous_next_id
                self.last_active_note_id = previous_last_active_id
                self.closed_notes = [dict(item) if isinstance(item, dict) else item for item in previous_closed_notes]
                self._refresh_closed_notes_bin()
                self._restore_primary_payload(previous_payload)
                raise
            return 1 if imported_note is not None else 0
        if suffix != ".json":
            raise ValueError(f"Unsupported import type: {source_path.suffix or '(no extension)'}")

        payload = self._read_json_payload(source_path)
        note_collection, _changed = deserialize_note_collection_payload(payload, allow_single_note=True)

        imported_notes: list[StickyNoteWindow] = []
        prepared_states = [note_state for note_state in note_collection.notes if not note_state.closed]
        closed_states = [note_state for note_state in note_collection.notes if note_state.closed]
        existing_note_ids = set(self.notes.keys())
        previous_next_id = self.next_id
        previous_last_active_id = self.last_active_note_id
        previous_closed_notes = [dict(item) if isinstance(item, dict) else item for item in self.closed_notes]
        try:
            for index, note_state in enumerate(prepared_states):
                note = self.create_note(**note_state.to_create_kwargs(imported_offset=24 * index, force_new_id=True, from_load=True))
                imported_notes.append(note)
            for note_state in closed_states:
                StickyApp._store_closed_note_snapshot(self, note_state.to_payload_item())
            if imported_notes or closed_states:
                self.save_now()
        except Exception:
            for note_id in list(self.notes.keys()):
                if note_id in existing_note_ids:
                    continue
                note = self.notes.pop(note_id, None)
                if note is None:
                    continue
                try:
                    note.destroy()
                except Exception:
                    pass
            self.next_id = previous_next_id
            self.last_active_note_id = previous_last_active_id
            self.closed_notes = [dict(item) if isinstance(item, dict) else item for item in previous_closed_notes]
            self._refresh_closed_notes_bin()
            self._restore_primary_payload(previous_payload)
            raise
        if imported_notes:
            self._try_focus_note_after_batch_change(imported_notes[-1])
        return len(imported_notes)

    def _replace_notes_from_payload(self, payload: dict[str, object], *, save: bool, focus: bool) -> int:
        raw_notes = payload.get("notes")
        if not isinstance(raw_notes, list):
            raise ValueError("Restore payload must contain a notes list.")
        note_collection, _changed = deserialize_note_collection_payload(payload)

        for note in tuple(self.notes.values()):
            note.destroy()
        self.notes = {}
        self.closed_notes = []
        self._refresh_closed_notes_bin()
        self.last_active_note_id = None

        self.next_id = note_collection.next_id

        restored_notes: list[StickyNoteWindow] = []
        try:
            for note_state in note_collection.notes:
                if note_state.closed:
                    self._store_closed_note_snapshot(note_state.to_payload_item())
                    continue
                note = self.create_note(**note_state.to_create_kwargs(from_load=True))
                restored_notes.append(note)
        except Exception:
            for note in tuple(self.notes.values()):
                try:
                    note.destroy()
                except Exception:
                    pass
            self.notes = {}
            self.closed_notes = []
            self._refresh_closed_notes_bin()
            self.last_active_note_id = None
            raise

        active_note: StickyNoteWindow | None = None
        saved_active_id = note_collection.last_active_note_id
        if saved_active_id is not None and saved_active_id in self.notes:
            self.last_active_note_id = saved_active_id
            active_note = self.notes[saved_active_id]
        elif restored_notes:
            active_note = restored_notes[-1]
            self.last_active_note_id = active_note.note_id
        if active_note is None:
            active_note = self.create_note(from_load=True)
            self.last_active_note_id = active_note.note_id

        if save:
            self.save_now()
        if focus:
            self._try_focus_note_after_batch_change(active_note)
        return len(restored_notes)

    def restore_from_path(self, path: Path) -> int:
        payload = self._read_json_payload(Path(path))
        previous_payload = self._payload_snapshot()
        try:
            return self._replace_notes_from_payload(payload, save=True, focus=True)
        except Exception:
            try:
                self._replace_notes_from_payload(previous_payload, save=False, focus=False)
            except Exception:
                pass
            self._restore_primary_payload(previous_payload)
            active_note = self._get_last_active_note()
            self._try_focus_note_after_batch_change(active_note)
            raise

    def restore_from_backup_copy(self) -> int:
        return self.restore_from_path(self.backup_path)

    def prompt_import_from_file(self, *, parent_window: object | None = None) -> int:
        dialog_parent = self._dialog_parent(parent_window)
        selected = filedialog.askopenfilename(
            parent=dialog_parent,
            title="Import note or note set",
            filetypes=[
                ("Note files", "*.md *.markdown *.txt *.json"),
                ("Markdown files", "*.md *.markdown"),
                ("Text files", "*.txt"),
                ("JSON files", "*.json"),
                ("All files", "*.*"),
            ],
        )
        if not selected:
            return 0
        try:
            return self.import_from_path(Path(selected))
        except Exception as exc:
            self._notify_user("import", f"Import failed: {exc}")
            return 0

    def prompt_export_note(self, note: StickyNoteWindow, *, parent_window: object | None = None) -> Path | None:
        dialog_parent = self._dialog_parent(parent_window or note.window)
        selected = filedialog.asksaveasfilename(
            parent=dialog_parent,
            title="Export note",
            defaultextension=".md",
            initialfile=f"note-{note.note_id}.md",
            filetypes=[
                ("Markdown files", "*.md"),
                ("Text files", "*.txt"),
                ("JSON files", "*.json"),
                ("All files", "*.*"),
            ],
        )
        if not selected:
            return None
        try:
            return self.export_note_to_path(note, Path(selected))
        except Exception as exc:
            self._notify_user("export-note", f"Export failed: {exc}")
            return None

    def prompt_export_all_notes(self, *, parent_window: object | None = None) -> Path | None:
        dialog_parent = self._dialog_parent(parent_window)
        selected = filedialog.asksaveasfilename(
            parent=dialog_parent,
            title="Export all notes",
            defaultextension=".json",
            initialfile="ghoststicky-notes.json",
            filetypes=[
                ("JSON files", "*.json"),
                ("All files", "*.*"),
            ],
        )
        if not selected:
            return None
        try:
            return self.export_all_notes_to_path(Path(selected))
        except Exception as exc:
            self._notify_user("export-all", f"Export failed: {exc}")
            return None

    def prompt_restore_backup_copy(self, *, parent_window: object | None = None) -> int:
        dialog_parent = self._dialog_parent(parent_window)
        if not self.backup_path.exists():
            self._notify_user("restore-backup", NO_BACKUP_COPY_MESSAGE)
            return 0
        # Deliberate confirmation, not an error: this replaces the whole live note
        # set, the user just asked for it, and they are at the keyboard. The rule
        # against blocking dialogs governs error delivery, not a gate like this.
        confirmed = messagebox.askyesno(
            "Restore backup copy",
            "Replace the current note set with the saved backup copy?",
            parent=dialog_parent,
        )
        if not confirmed:
            return 0
        try:
            return self.restore_from_backup_copy()
        except Exception as exc:
            self._notify_user("restore-backup", f"Restore failed: {exc}")
            return 0

    @staticmethod
    def _repair_new_note_visibility_for_activation(note: StickyNoteWindow) -> None:
        note.ensure_visible(desktop_mode=False, allow_z_order_repair=False)
        note._schedule_window_callback(
            0,
            lambda: note.ensure_visible(desktop_mode=False, allow_z_order_repair=False),
            key="post_create_visibility_repair",
        )

    def create_note(
        self,
        near: StickyNoteWindow | None = None,
        *,
        inherit_from: StickyNoteWindow | None = None,
        note_id: int | None = None,
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        body_height: int | None = None,
        is_collapsed: bool | None = None,
        text_value: str = "",
        theme_id: int | None = None,
        layer_mode: str | None = None,
        tag_spans: dict[str, list[dict[str, int]]] | None = None,
        from_load: bool = False,
    ) -> StickyNoteWindow:
        if note_id is None:
            note_id = self.next_id
            self.next_id += 1
        else:
            self.next_id = max(self.next_id, note_id + 1)

        source_note = self._resolve_inherit_source(inherit_from=inherit_from, from_load=from_load)

        if width is None:
            if source_note is not None:
                source_note.window.update_idletasks()
                width = int(source_note.window.winfo_width())
            else:
                width = DEFAULT_WIDTH
        if body_height is None:
            if source_note is not None:
                body_height = source_note.current_body_height()
            else:
                body_height = DEFAULT_BODY_HEIGHT
        if theme_id is None:
            theme_id = source_note.theme_id if source_note is not None else 0
        if layer_mode is None:
            layer_mode = source_note.layer_mode if source_note is not None else "over"
        if is_collapsed is None:
            is_collapsed = False

        width = max(MIN_WIDTH, self._to_int(width, DEFAULT_WIDTH))
        body_height = max(MIN_BODY_HEIGHT, self._to_int(body_height, DEFAULT_BODY_HEIGHT))
        layer_mode = layer_mode if layer_mode in {"over", "under"} else "over"
        is_collapsed = bool(is_collapsed)
        full_height = (
            COLLAPSED_NOTE_HEADER_HEIGHT + WINDOW_FRAME_PADDING
            if is_collapsed
            else body_height + HEADER_COLLAPSED_HEIGHT + WINDOW_FRAME_PADDING
        )

        if x is None or y is None:
            x, y = self._suggest_position(width, full_height, near=near)
        else:
            x, y = clamp_to_bounds(
                self._to_int(x, 80),
                self._to_int(y, 80),
                width,
                full_height,
                get_virtual_screen_bounds(),
            )

        note = StickyNoteWindow(
            app=self,
            note_id=note_id,
            x=x,
            y=y,
            width=width,
            body_height=body_height,
            is_collapsed=is_collapsed,
            text_value=text_value,
            theme_id=theme_id,
            layer_mode=layer_mode,
            tag_spans=tag_spans,
            resident_hidden=bool(from_load and self._create_notes_resident_hidden),
        )
        self.notes[note_id] = note
        closed_note_count = len(self.closed_notes)
        self.closed_notes = [
            item for item in self.closed_notes
            if not (isinstance(item, dict) and item.get("id") == note_id)
        ]
        if len(self.closed_notes) != closed_note_count:
            self._refresh_closed_notes_bin()

        if not from_load:
            self._repair_new_note_visibility_for_activation(note)
            self.mark_note_active(note.note_id)
            if note.is_collapsed:
                note.window.focus_force()
            else:
                note.text.focus_force()
            self.schedule_save()
        return note

    def _suggest_position(self, width: int, height: int, near: StickyNoteWindow | None = None) -> tuple[int, int]:
        bounds = get_virtual_screen_bounds()
        if near is not None:
            x = near.window.winfo_x() + 30
            y = near.window.winfo_y() + 30
            return clamp_to_bounds(x, y, width, height, bounds)

        index = len(self.notes)
        span_x = max(80, bounds.width - width - 80)
        span_y = max(80, bounds.height - height - 120)
        x = bounds.x + 50 + ((index * 37) % span_x)
        y = bounds.y + 60 + ((index * 31) % span_y)
        return clamp_to_bounds(x, y, width, height, bounds)

    def remove_note(self, note_id: int) -> None:
        note = self.notes.get(note_id)
        if note is None:
            return
        snapshot = note.snapshot()
        self._store_closed_note_snapshot(snapshot)
        self.notes.pop(note_id, None)
        if self.last_active_note_id == note_id:
            self.last_active_note_id = None
        note.destroy()
        self.schedule_save()

    def reopen_closed_note(self, note_id: int) -> StickyNoteWindow | None:
        archive_match = closed_note_archive_match(self.closed_notes, note_id)
        if archive_match is None:
            return None
        selected_archive, selected_state = archive_match

        restored_id = selected_state.note_id if selected_state.note_id not in self.notes else None
        note = self.create_note(
            **selected_state.to_create_kwargs(
                force_new_id=(restored_id is None),
                from_load=False,
            )
        )
        self.closed_notes = [
            archived for archived in self.closed_notes
            if archived is not selected_archive
        ]
        self._refresh_closed_notes_bin()
        self.schedule_save()
        return note

    def reopen_last_closed_note(self) -> StickyNoteWindow | None:
        for archived in reversed(self.closed_notes):
            archived_state = closed_note_state_from_archive_item(archived)
            if archived_state is None or archived_state.note_id is None:
                continue
            return self.reopen_closed_note(archived_state.note_id)
        return None

    def schedule_save(self) -> None:
        if self.save_after_id is not None:
            self.root.after_cancel(self.save_after_id)
        self.save_after_id = self.root.after(SAVE_DEBOUNCE_MS, self.save_now)

    def flush_pending_save(self, *, reason: str = "") -> bool:
        if self.save_after_id is not None:
            try:
                self.root.after_cancel(self.save_after_id)
            except Exception:
                pass
            self.save_after_id = None
        try:
            self.save_now()
            self.last_save_barrier_error = None
            return True
        except Exception as exc:
            self.last_save_barrier_error = {"reason": reason, "error": repr(exc)}
            # A failed save barrier used to be recorded here and surfaced nowhere.
            # Shutdown paths in particular have no on-screen surface left, so the
            # log is the only place the owner can still learn a save was lost.
            log_event("save-barrier", f"save failed during {reason or 'unspecified'}: {exc!r}")
            return False

    def _notify_user(self, site: str, message: str) -> str:
        """Deliver one message without blocking and report the channel used.

        A modal dialog is never used for this. On an unattended machine a dialog
        waits forever for a click it will not get, and while it waits it holds the
        event loop, the pending save and the shutdown behind it. The log always
        records the event, so the owner keeps a durable record even when every
        on-screen surface is gone.

        Returns "tray", "banner" or "log" so callers and tests can assert on the
        delivery that actually happened instead of on a dialog that did not.
        """
        log_event(site, message)
        self.last_notified_message = {"site": site, "message": message}
        tray = getattr(self, "tray_icon", None)
        notify_callable = getattr(tray, "notify", None) if tray is not None else None
        if callable(notify_callable):
            try:
                if notify_callable(message):
                    return "tray"
            except Exception as exc:
                log_event(site, f"tray notification failed: {exc!r}")
        if self._schedule_notification_banner(message):
            return "banner"
        return "log"

    def _schedule_notification_banner(self, message: str) -> bool:
        """Queue a non-modal banner for the next turn of the event loop.

        Going through after() is what makes a startup failure survivable: the
        tray can fail before mainloop() is running, and anything drawn right then
        would block the loop from ever starting. Deferring means the notes open
        first and the notice arrives once there is a loop to run it.
        """
        root = getattr(self, "root", None)
        if root is None:
            return False
        schedule_failed = object()
        scheduled = _safe_tk(
            root.after,
            0,
            lambda: self._build_notification_banner(message),
            default=schedule_failed,
        )
        return scheduled is not schedule_failed

    def _build_notification_banner(self, message: str) -> object | None:
        """Build one self-dismissing, non-modal notice window.

        There is deliberately no grab_set, no wait_window and no focus_force here:
        the event loop keeps running, the owner keeps their focus, and the notice
        clears itself so an unread one cannot pile up in front of the notes.
        """
        banner = _safe_tk(tk.Toplevel, self.root)
        if banner is None:
            return None

        def dismiss() -> None:
            _safe_tk(banner.destroy)

        _safe_tk(banner.title, APP_NAME)
        _safe_tk(banner.resizable, False, False)
        _safe_tk(banner.attributes, "-topmost", True)
        _safe_tk(banner.protocol, "WM_DELETE_WINDOW", dismiss)
        frame = _safe_tk(tk.Frame, banner)
        if frame is None:
            dismiss()
            return None
        _safe_tk(frame.pack, fill="both", expand=True, padx=14, pady=12)
        label = _safe_tk(
            tk.Label,
            frame,
            text=str(message),
            wraplength=NOTIFICATION_BANNER_WRAP_PIXELS,
            justify="left",
        )
        if label is not None:
            _safe_tk(label.pack, anchor="w")
        button = _safe_tk(tk.Button, frame, text="Dismiss", command=dismiss)
        if button is not None:
            _safe_tk(button.pack, anchor="e", pady=(10, 0))
        _safe_tk(banner.after, NOTIFICATION_BANNER_DURATION_MS, dismiss)
        return banner

    def _show_exit_save_error(self) -> None:
        self._notify_user("exit-save", EXIT_SAVE_ERROR_MESSAGE)

    def _show_tray_start_error(self) -> None:
        self._notify_user("tray-start", TRAY_START_ERROR_MESSAGE)

    def request_exit(self, *, reason: str) -> bool:
        """Commit pending note state and request one process-level shutdown."""
        if self.exit_requested:
            return False
        self.exit_requested = True
        if not self.flush_pending_save(reason=reason):
            self.exit_requested = False
            self.exit_save_committed = False
            self._show_exit_save_error()
            return False

        self.exit_save_committed = True
        self.dismiss_archived_note_preview()
        quit_failed = object()
        if _safe_tk(self.root.quit, default=quit_failed) is quit_failed:
            self.exit_requested = False
            return False
        return True

    @staticmethod
    def _atomic_write_text(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, path)

    @staticmethod
    def _read_note_payload_text(path: Path) -> tuple[str, dict[str, object]] | None:
        if not path.exists():
            return None
        try:
            text = path.read_text(encoding="utf-8")
            payload = json.loads(text)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        if not isinstance(payload.get("notes"), list):
            return None
        return text, payload

    def _preserve_current_data_as_backup(self) -> dict[str, object] | None:
        current = self._read_note_payload_text(self.data_path)
        if current is None:
            return None
        current_text, current_payload = current
        if note_payload_recovery_score(current_payload).is_recoverable():
            self._atomic_write_text(self.backup_path, current_text)
            return current_payload
        return None

    def _attachment_prune_payload_for_save(
        self,
        payload: dict[str, object],
        *,
        previous_payload: dict[str, object] | None,
    ) -> dict[str, object]:
        if note_payload_recovery_score(payload).is_recoverable():
            return payload
        if previous_payload is not None and note_payload_recovery_score(previous_payload).is_recoverable():
            return previous_payload
        backup = self._read_note_payload_text(self.backup_path)
        if backup is not None and note_payload_recovery_score(backup[1]).is_recoverable():
            return backup[1]
        return payload

    def _daily_backup_path_for_date(self, date_key: str | None = None) -> Path:
        if date_key is None:
            date_key = time.strftime("%Y-%m-%d", time.localtime())
        daily_backup_dir = getattr(self, "daily_backup_dir", None)
        if not isinstance(daily_backup_dir, Path):
            daily_backup_dir = self.data_path.parent / DAILY_BACKUP_DIR_NAME
        return daily_backup_dir / f"notes-{date_key}.json"

    def _best_daily_backup_payload(self) -> dict[str, object] | None:
        daily_backup_dir = getattr(self, "daily_backup_dir", None)
        if not isinstance(daily_backup_dir, Path):
            daily_backup_dir = self.data_path.parent / DAILY_BACKUP_DIR_NAME
        if not daily_backup_dir.exists():
            return None

        best_key: tuple[object, ...] | None = None
        best_payload: dict[str, object] | None = None
        for backup_path in sorted(daily_backup_dir.glob("notes-*.json")):
            existing = self._read_note_payload_text(backup_path)
            if existing is None:
                continue
            payload = existing[1]
            rank = payload_recovery_rank(payload)
            if not rank[0]:
                continue
            key: tuple[object, ...] = (*rank, backup_path.name)
            if best_key is None or key > best_key:
                best_key = key
                best_payload = payload
        return best_payload

    def _best_recovery_payload(
        self,
        rolling_backup_payload: dict[str, object] | None = None,
    ) -> dict[str, object] | None:
        best_key: tuple[object, ...] | None = None
        best_payload: dict[str, object] | None = None
        for payload, source_priority in (
            (rolling_backup_payload, 1),
            (self._best_daily_backup_payload(), 0),
        ):
            if payload is None:
                continue
            rank = payload_recovery_rank(payload)
            if not rank[0]:
                continue
            key: tuple[object, ...] = (*rank, source_priority)
            if best_key is None or key > best_key:
                best_key = key
                best_payload = payload
        return best_payload

    def _write_daily_backup_if_needed(
        self,
        payload: dict[str, object],
        serialized: str,
        *,
        date_key: str | None = None,
    ) -> Path | None:
        if not note_payload_recovery_score(payload).is_recoverable():
            return None
        backup_path = self._daily_backup_path_for_date(date_key)
        existing = self._read_note_payload_text(backup_path)
        if existing is not None and payload_recovery_rank(existing[1]) > payload_recovery_rank(payload):
            return backup_path
        self._atomic_write_text(backup_path, serialized)
        return backup_path

    def _periodic_autosave(self) -> None:
        self.periodic_save_after_id = None
        try:
            self.save_now()
        finally:
            self.periodic_save_after_id = self.root.after(AUTOSAVE_INTERVAL_MS, self._periodic_autosave)

    @staticmethod
    def _minimize_guard_allows_z_order_repair_for_note(
        note: StickyNoteWindow,
        *,
        desktop_mode: bool,
        stable_desktop_recovery: bool,
    ) -> bool:
        if not desktop_mode:
            return False
        if not stable_desktop_recovery:
            return False
        try:
            return bool(note.needs_desktop_shell_z_order_repair())
        except Exception:
            return False

    def _refresh_note_for_foreground_state(
        self,
        note: StickyNoteWindow,
        *,
        desktop_mode: bool,
        stable_desktop_recovery: bool,
        foreground_inside_notes: bool = False,
    ) -> None:
        if getattr(note, "resident_hidden", False):
            return
        if (
            not desktop_mode
            and not foreground_inside_notes
            and getattr(note, "layer_mode", None) == "under"
        ):
            refresh_under_layer = getattr(note, "refresh_under_layer_below_apps", None)
            if callable(refresh_under_layer):
                refresh_under_layer()
        note_allow_z_order_repair = self._minimize_guard_allows_z_order_repair_for_note(
            note,
            desktop_mode=desktop_mode,
            stable_desktop_recovery=stable_desktop_recovery,
        )
        note.ensure_visible(
            desktop_mode=desktop_mode,
            allow_z_order_repair=note_allow_z_order_repair,
        )

    def _minimize_guard_tick(self) -> None:
        self.minimize_guard_after_id = None
        desktop_mode = desktop_shell_is_foreground()
        if desktop_mode:
            self.desktop_shell_recovery_streak = min(
                DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED,
                getattr(self, "desktop_shell_recovery_streak", 0) + 1,
            )
        else:
            self.desktop_shell_recovery_streak = 0
        foreground_inside_notes = False if desktop_mode else self.foreground_inside_any_note()
        allow_z_order_repair = (
            self.desktop_shell_recovery_streak >= DESKTOP_SHELL_RECOVERY_STREAK_REQUIRED
        )
        for note in tuple(self.notes.values()):
            self._refresh_note_for_foreground_state(
                note,
                desktop_mode=desktop_mode,
                stable_desktop_recovery=allow_z_order_repair,
                foreground_inside_notes=foreground_inside_notes,
            )
        self.minimize_guard_after_id = self.root.after(MINIMIZE_GUARD_INTERVAL_MS, self._minimize_guard_tick)

    def save_now(self) -> None:
        if self.save_after_id is not None:
            self.root.after_cancel(self.save_after_id)
            self.save_after_id = None
        payload = self._payload_snapshot()
        serialized = json.dumps(payload, indent=2)
        self.data_path.parent.mkdir(parents=True, exist_ok=True)
        previous_payload = self._preserve_current_data_as_backup()
        self._atomic_write_text(self.data_path, serialized)
        if not self.backup_path.exists() and note_payload_recovery_score(payload).is_recoverable():
            self._atomic_write_text(self.backup_path, serialized)
        self._write_daily_backup_if_needed(payload, serialized)
        prune_payload = self._attachment_prune_payload_for_save(payload, previous_payload=previous_payload)
        self.prune_orphan_attachments(payload=prune_payload)

    def _load_payload_from_disk(self) -> tuple[dict[str, object] | None, bool]:
        primary = self._read_note_payload_text(self.data_path)
        backup = self._read_note_payload_text(self.backup_path)
        if primary is not None:
            primary_payload = primary[1]
            if not note_payload_recovery_score(primary_payload).is_recoverable():
                recovery_payload = self._best_recovery_payload(backup[1] if backup is not None else None)
                if recovery_payload is not None:
                    return recovery_payload, True
            return primary_payload, False
        if backup is not None:
            recovery_payload = self._best_recovery_payload(backup[1])
            if recovery_payload is not None:
                return recovery_payload, True
            return backup[1], True
        recovery_payload = self._best_recovery_payload()
        if recovery_payload is not None:
            return recovery_payload, True
        return None, False

    def _load_notes(self) -> None:
        payload, loaded_from_backup = self._load_payload_from_disk()
        if payload is None:
            return
        raw_notes = payload.get("notes", [])
        if not isinstance(raw_notes, list):
            return
        note_collection, payload_changed = deserialize_note_collection_payload(payload)
        self.next_id = note_collection.next_id

        for note_state in note_collection.notes:
            if note_state.closed:
                self._store_closed_note_snapshot(note_state.to_payload_item())
                continue
            if note_state.note_id is None:
                continue
            self.create_note(**note_state.to_create_kwargs(from_load=True))

        saved_active_id = note_collection.last_active_note_id
        if saved_active_id is not None and saved_active_id in self.notes:
            self.last_active_note_id = saved_active_id
        elif self.notes:
            self.last_active_note_id = max(self.notes.keys())
        if loaded_from_backup or payload_changed:
            # Startup repair/migration should hit disk immediately so a fast close
            # cannot leave backup-restored or legacy-formatted notes unpersisted.
            self.save_now()

    def _dispatch_runtime_command(self, command: str) -> None:
        if command == "activate":
            self._renew_existing_instance()
        elif command == RUNTIME_COMMAND_SHOW_NOTES:
            self._renew_existing_instance()
        elif command == RUNTIME_COMMAND_NEW_NOTE:
            self.create_note()
        elif command == RUNTIME_COMMAND_SHOW_BIN:
            self.show_closed_notes_bin()
        elif command == RUNTIME_COMMAND_EXIT:
            self.request_exit(reason="tray-menu")
        elif command == RUNTIME_COMMAND_TRAY_ERROR:
            self._show_tray_start_error()

    def _poll_runtime_commands(self) -> None:
        self.runtime_command_after_id = None
        while True:
            try:
                command = self.tray_command_queue.get_nowait()
            except queue.Empty:
                break
            self._dispatch_runtime_command(command)
            if self.exit_requested:
                return

        coordinator = self.instance_coordinator
        if coordinator is not None:
            while True:
                command = coordinator.next_command()
                if command is None:
                    break
                self._dispatch_runtime_command(command)
                if self.exit_requested:
                    return

        self.runtime_command_after_id = self.root.after(
            INSTANCE_COMMAND_POLL_MS,
            self._poll_runtime_commands,
        )

    def _renew_existing_instance(self) -> None:
        if not self.notes:
            self.create_note()
        desktop_mode = desktop_shell_is_foreground()
        ordered_notes = [self.notes[note_id] for note_id in sorted(self.notes.keys())]
        for note in ordered_notes:
            reveal_from_resident = getattr(note, "reveal_from_resident", None)
            if callable(reveal_from_resident):
                reveal_from_resident()
            note.ensure_visible(desktop_mode=desktop_mode)
        active_note = self._get_last_active_note()
        if active_note is None and ordered_notes:
            active_note = ordered_notes[-1]
        if active_note is None:
            return
        self.mark_note_active(active_note.note_id)
        if active_note.is_collapsed:
            try:
                active_note.window.focus_force()
            except tk.TclError:
                return
            return
        active_note.show_controls()
        active_note._schedule_text_focus_force()

    def run(self) -> None:
        try:
            if self.tray_icon is not None:
                try:
                    self.tray_icon.start()
                except Exception as exc:
                    # This runs before mainloop(), so the report must not block:
                    # anything waiting for a click here would stop the notes from
                    # ever opening. The banner is deferred into the loop instead.
                    log_event("tray-start", f"tray icon failed to start: {exc!r}")
                    self._show_tray_start_error()
            self.root.mainloop()
        finally:
            try:
                if not self.exit_save_committed:
                    self.flush_pending_save(reason="run-finally")
            finally:
                if self.runtime_command_after_id is not None:
                    _safe_tk(self.root.after_cancel, self.runtime_command_after_id)
                    self.runtime_command_after_id = None
                try:
                    if self.tray_icon is not None:
                        self.tray_icon.stop()
                finally:
                    if self.instance_coordinator is not None:
                        self.instance_coordinator.close()
                        self.instance_coordinator = None


def main(argv: list[str] | None = None) -> None:
    if argv is None:
        argv = sys.argv[1:]
    resident = "--resident" in argv
    instance_coordinator = prepare_single_instance_coordinator(resolve_app_dir())
    if instance_coordinator is None:
        return
    app = StickyApp(instance_coordinator=instance_coordinator, resident=resident)
    app.run()


if __name__ == "__main__":
    main()
