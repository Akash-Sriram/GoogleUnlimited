#!/usr/bin/env python3
"""
GoogleUnlimited - Native Linux Desktop Controller
Clean Mint/Adwaita-inspired PyQt5 desktop app with:
- Left Sidebar Rail navigation (Upload, Accounts, Watchdog, Ledger, Logs)
- Light & Dark themes inheriting the native Linux system font + crisp vector SVG icons
- Native Account Manager with Isolated Firefox auto cookie grab (sessionstore + cookies.sqlite) & manual fallback
- Smart Bulk Uploader (bulk_upload.py) & Direct CLI (gotohp-cli_amd64) with live slog/JSON progress
- Watchdog control (inotifywait / systemd login autostart / watch_dirs / retry queue)
- SQLite Ledger viewer (gphotos.db) & Linux desktop notifications (notify-send)
"""

import fnmatch
import json
import os
import re
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer, QSettings, QUrl, QSize, QByteArray
from PyQt5.QtGui import QColor, QPalette, QDesktopServices, QIcon, QPixmap, QPainter, QKeySequence
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QStackedWidget, QTabWidget, QLabel, QLineEdit, QPushButton, QCheckBox,
    QSpinBox, QDoubleSpinBox, QProgressBar, QTableWidget, QTableWidgetItem,
    QHeaderView, QComboBox, QPlainTextEdit, QFileDialog, QMessageBox,
    QStatusBar, QDialog, QListWidget, QRadioButton, QButtonGroup,
    QScrollArea, QFrame, QAbstractItemView, QSplitter, QShortcut, QSizePolicy
)

SCRIPT_DIR = Path(__file__).resolve().parent.parent
GOTOHP_BIN = SCRIPT_DIR / "bin" / "gotohp-cli_amd64"
BULK_UPLOAD_SCRIPT = SCRIPT_DIR / "bulk_upload.py"
APP_ICON_SVG = SCRIPT_DIR / "assets" / "google-unlimited.svg"
LOCAL_CONFIG_FILE = SCRIPT_DIR / "gotohp.config"
CONFIG_FILE = LOCAL_CONFIG_FILE if LOCAL_CONFIG_FILE.exists() else (Path.home() / ".config" / "gotohp" / "gotohp.config")
DB_FILE = SCRIPT_DIR / "gphotos.db"
WATCH_DIRS_FILE = SCRIPT_DIR / "watch_dirs.txt"
PID_FILE = SCRIPT_DIR / ".watcher.pid"
SH_SCRIPT = SCRIPT_DIR / "google-unlimited.sh"

EMBEDDED_SETUP_URL = "https://accounts.google.com/EmbeddedSetup"
GUI_EVENT_PREFIX = "@@GUI_EVENT@@ "
MAX_ACTIVITY_ROWS = 500
MAX_LOG_LINES = 10000

MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp",
    ".tiff", ".tif", ".svg", ".ico", ".jfif", ".avif",
    ".dng", ".raw", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2",
    ".pef", ".srw", ".raf",
    ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".3gp", ".3g2", ".wmv",
    ".webm", ".mpg", ".mpeg", ".mts", ".m2ts", ".ts", ".flv", ".vob",
}

_SLOG_KV_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_.-]*)=(?:"((?:\\.|[^"\\])*)"|(\S+))')


# =============================================================================
# Vector SVG Icons (Crisp HiDPI, Zero Emojis)
# =============================================================================

SVG_PATHS = {
    "upload": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "eye": '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
    "database": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/>',
    "terminal": '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
    "folder-plus": '<path d="M12 10v6"/><path d="M9 13h6"/><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
    "file-plus": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M9 15h6"/><path d="M12 18v-6"/>',
    "list": '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>',
    "trash": '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
    "play": '<polygon points="6 3 20 12 6 21 6 3"/>',
    "square": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "refresh": '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M3 21v-5h5"/>',
    "plus": '<path d="M5 12h14"/><path d="M12 5v14"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
    "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "bell": '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
    "copy": '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    "globe": '<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
    "sliders": '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/>',
    "check": '<polyline points="20 6 9 17 4 12"/>',
    "power": '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>',
}


def make_svg_icon(name: str, color: str = "#374151", size: int = 18) -> QIcon:
    inner = SVG_PATHS.get(name, "")
    svg_str = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round">{inner}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg_str.encode("utf-8")))
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return QIcon(pm)


def load_app_icon() -> QIcon:
    if APP_ICON_SVG.exists():
        return QIcon(str(APP_ICON_SVG))
    return make_svg_icon("upload", "#0d9488", 32)


# =============================================================================
# Theme Definitions (Mint/Adwaita Light & Dark)
# =============================================================================

THEMES = {
    "light": {
        "window_bg": "#f5f6f8",
        "sidebar_bg": "#eceff3",
        "sidebar_border": "#dce1e8",
        "card_bg": "#ffffff",
        "card_border": "#e1e5ec",
        "subtle_bg": "#f8fafc",
        "input_bg": "#ffffff",
        "input_border": "#cbd5e1",
        "text_primary": "#111827",
        "text_secondary": "#4b5563",
        "text_muted": "#6b7280",
        "accent": "#0d9488",
        "accent_hover": "#0f766e",
        "accent_soft": "#ccfbf1",
        "accent_text": "#115e59",
        "nav_hover": "#e2e7ee",
        "nav_active_bg": "#ffffff",
        "nav_active_text": "#0f766e",
        "btn_bg": "#ffffff",
        "btn_hover": "#f3f4f6",
        "btn_border": "#d1d5db",
        "danger": "#dc2626",
        "danger_hover": "#b91c1c",
        "danger_soft": "#fee2e2",
        "danger_text": "#991b1b",
        "success_soft": "#dcfce7",
        "success_text": "#166534",
        "warn_soft": "#fef3c7",
        "warn_text": "#92400e",
        "info_soft": "#e0f2fe",
        "info_text": "#075985",
        "table_alt": "#f9fafb",
        "table_grid": "#edf0f4",
        "table_header": "#f3f5f8",
        "console_bg": "#11161d",
        "console_fg": "#e2e8f0",
        "icon_color": "#374151",
        "icon_muted": "#6b7280",
    },
    "dark": {
        "window_bg": "#181b20",
        "sidebar_bg": "#121519",
        "sidebar_border": "#262b33",
        "card_bg": "#20242b",
        "card_border": "#2d333d",
        "subtle_bg": "#1a1e24",
        "input_bg": "#16191f",
        "input_border": "#363d49",
        "text_primary": "#f3f4f6",
        "text_secondary": "#b0b7c3",
        "text_muted": "#8b94a3",
        "accent": "#14b8a6",
        "accent_hover": "#0d9488",
        "accent_soft": "#134e4a",
        "accent_text": "#99f6e4",
        "nav_hover": "#1d2229",
        "nav_active_bg": "#232933",
        "nav_active_text": "#2dd4bf",
        "btn_bg": "#262b34",
        "btn_hover": "#303642",
        "btn_border": "#3a4250",
        "danger": "#ef4444",
        "danger_hover": "#dc2626",
        "danger_soft": "#451a1a",
        "danger_text": "#fca5a5",
        "success_soft": "#143525",
        "success_text": "#86efac",
        "warn_soft": "#422c0c",
        "warn_text": "#fde68a",
        "info_soft": "#123047",
        "info_text": "#7dd3fc",
        "table_alt": "#1c2026",
        "table_grid": "#2a303a",
        "table_header": "#191d23",
        "console_bg": "#0e1116",
        "console_fg": "#d1d5db",
        "icon_color": "#d1d5db",
        "icon_muted": "#9ca3af",
    },
}

