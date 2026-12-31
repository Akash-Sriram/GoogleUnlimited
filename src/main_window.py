"""Main window (EngineControllerApp) and application entrypoint."""

import fnmatch
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from PyQt5.QtCore import Qt, QSettings, QSize, QTimer
from PyQt5.QtGui import QColor, QKeySequence, QPalette
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .config import (
    BULK_UPLOAD_SCRIPT,
    CONFIG_FILE,
    DB_FILE,
    GOTOHP_BIN,
    LOCAL_CONFIG_FILE,
    MAX_ACTIVITY_ROWS,
    MAX_LOG_LINES,
    PID_FILE,
    SCRIPT_DIR,
    SH_SCRIPT,
    THEMES,
    WATCH_DIRS_FILE,
    load_app_icon,
    make_svg_icon,
)
from .helpers import fmt_bytes, fmt_eta, send_desktop_notification
from .widgets import AddAccountDialog, CardFrame, MetricTile, PathListWidget
from .workers import BulkUploadWorker, DirectUploadWorker

# =============================================================================
# Main Window (Left Sidebar Rail + 5 Clean Linux Views)
# =============================================================================

class EngineControllerApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GoogleUnlimited")
        self.setWindowIcon(load_app_icon())
        self.resize(1220, 780)
        self.setMinimumSize(980, 640)

        self.settings = QSettings("GoogleUnlimited", "EngineController")
        self.theme_name = self.settings.value("theme", "light", type=str)
        if self.theme_name not in THEMES:
            self.theme_name = "light"

        self.upload_worker = None
        self.current_log_file = ""
        self._saved_manual_album = ""
        self._activity_rows = {}
        self._activity_status = {}
        self._watch_dirs_dirty = False
        self._watcher_active = False
        self._last_run_was_dry = False
        self._last_done_summary = {}
        self._accounts_cache = []
        self._active_account_cache = ""

        self.nav_buttons = []
        self._themed_buttons = []  # (button, icon_name, size, style_role)

        self.init_ui()
        self.setup_shortcuts()
        self.apply_theme(self.theme_name)
        self.restore_preferences()
        self.load_accounts()
        self.check_watchdog_status()
        self.load_watch_dirs()
        self.refresh_database_ledger()

        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.check_watchdog_status)
        self.status_timer.start(3500)

    def _register_icon_btn(self, btn: QPushButton, icon_name: str, size: int = 16, role: str = "default"):
        btn.setCursor(Qt.PointingHandCursor)
        self._themed_buttons.append((btn, icon_name, size, role))
        return btn

    def apply_theme(self, theme_name: str):
        self.theme_name = theme_name if theme_name in THEMES else "light"
        self.settings.setValue("theme", self.theme_name)
        t = THEMES[self.theme_name]

        palette = QPalette()
        palette.setColor(QPalette.Window, QColor(t["window_bg"]))
        palette.setColor(QPalette.WindowText, QColor(t["text_primary"]))
        palette.setColor(QPalette.Base, QColor(t["input_bg"]))
        palette.setColor(QPalette.AlternateBase, QColor(t["table_alt"]))
        palette.setColor(QPalette.ToolTipBase, QColor(t["card_bg"]))
        palette.setColor(QPalette.ToolTipText, QColor(t["text_primary"]))
        palette.setColor(QPalette.Text, QColor(t["text_primary"]))
        palette.setColor(QPalette.Button, QColor(t["btn_bg"]))
        palette.setColor(QPalette.ButtonText, QColor(t["text_primary"]))
        palette.setColor(QPalette.Highlight, QColor(t["accent"]))
        palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
        self.setPalette(palette)

        self.setStyleSheet(f"""
            QMainWindow, QDialog {{
                background-color: {t["window_bg"]};
            }}
            QWidget {{
                color: {t["text_primary"]};
            }}
            QFrame#Sidebar {{
                background-color: {t["sidebar_bg"]};
                border-right: 1px solid {t["sidebar_border"]};
            }}
            QFrame#Card {{
                background-color: {t["card_bg"]};
                border: 1px solid {t["card_border"]};
                border-radius: 10px;
            }}
            QFrame#MetricTile {{
                background-color: {t["subtle_bg"]};
                border: 1px solid {t["card_border"]};
                border-radius: 8px;
            }}
            QFrame#Divider {{
                background-color: {t["sidebar_border"]};
                max-height: 1px;
                min-height: 1px;
            }}
            QLabel#BrandTitle {{
                font-size: 14px;
                font-weight: 700;
                color: {t["text_primary"]};
            }}
            QLabel#BrandSub {{
                font-size: 11px;
                color: {t["text_muted"]};
            }}
            QLabel#PageTitle {{
                font-size: 18px;
                font-weight: 700;
                color: {t["text_primary"]};
            }}
            QLabel#SectionTitle {{
                font-size: 13px;
                font-weight: 700;
                color: {t["text_primary"]};
            }}
            QLabel#Subtitle {{
                color: {t["text_secondary"]};
                font-size: 12px;
            }}
            QLabel#MutedLabel {{
                color: {t["text_muted"]};
                font-size: 11px;
            }}
            QLabel#MetricLabel {{
                color: {t["text_muted"]};
                font-size: 11px;
                font-weight: 600;
            }}
            QLabel#MetricValue {{
                color: {t["text_primary"]};
                font-size: 16px;
                font-weight: 700;
            }}
            QLabel#InfoBox {{
                background-color: {t["subtle_bg"]};
                border: 1px solid {t["card_border"]};
                border-radius: 8px;
                padding: 10px 12px;
                color: {t["text_secondary"]};
            }}
            QPushButton#NavButton {{
                text-align: left;
                padding: 9px 12px;
                border-radius: 8px;
                border: 1px solid transparent;
                background-color: transparent;
                color: {t["text_secondary"]};
                font-weight: 600;
            }}
            QPushButton#NavButton:hover {{
                background-color: {t["nav_hover"]};
                color: {t["text_primary"]};
            }}
            QPushButton#NavButton:checked {{
                background-color: {t["nav_active_bg"]};
                border: 1px solid {t["card_border"]};
                color: {t["nav_active_text"]};
            }}
            QPushButton {{
                background-color: {t["btn_bg"]};
                border: 1px solid {t["btn_border"]};
                border-radius: 7px;
                padding: 6px 13px;
                font-weight: 600;
                color: {t["text_primary"]};
            }}
            QPushButton:hover {{
                background-color: {t["btn_hover"]};
            }}
            QPushButton:disabled {{
                opacity: 0.5;
                color: {t["text_muted"]};
                background-color: {t["subtle_bg"]};
                border-color: {t["card_border"]};
            }}
            QPushButton#PrimaryButton {{
                background-color: {t["accent"]};
                border: 1px solid {t["accent"]};
                color: #ffffff;
                padding: 8px 16px;
                font-weight: 700;
            }}
            QPushButton#PrimaryButton:hover {{
                background-color: {t["accent_hover"]};
                border-color: {t["accent_hover"]};
            }}
            QPushButton#PrimaryButton:disabled {{
                background-color: {t["subtle_bg"]};
                border-color: {t["card_border"]};
                color: {t["text_muted"]};
            }}
            QPushButton#DangerButton {{
                background-color: {t["danger"]};
                border: 1px solid {t["danger"]};
                color: #ffffff;
                padding: 8px 14px;
                font-weight: 700;
            }}
            QPushButton#DangerButton:hover {{
                background-color: {t["danger_hover"]};
            }}
            QPushButton#DangerButton:disabled {{
                background-color: {t["subtle_bg"]};
                border-color: {t["card_border"]};
                color: {t["text_muted"]};
            }}
            QPushButton#DangerGhostButton {{
                background-color: transparent;
                border: 1px solid {t["btn_border"]};
                color: {t["danger_text"]};
            }}
            QPushButton#DangerGhostButton:hover {{
                background-color: {t["danger_soft"]};
                border-color: {t["danger"]};
            }}
            QPushButton#GhostButton {{
                background-color: transparent;
                border: 1px solid transparent;
                color: {t["text_secondary"]};
                padding: 6px 10px;
            }}
            QPushButton#GhostButton:hover {{
                background-color: {t["nav_hover"]};
                color: {t["text_primary"]};
            }}
            QPushButton#AccordionButton {{
                text-align: left;
                background-color: {t["subtle_bg"]};
                border: 1px solid {t["card_border"]};
                border-radius: 8px;
                padding: 8px 12px;
                color: {t["text_primary"]};
                font-weight: 600;
            }}
            QPushButton#AccordionButton:hover {{
                background-color: {t["btn_hover"]};
            }}
            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget {{
                background-color: {t["input_bg"]};
                border: 1px solid {t["input_border"]};
                border-radius: 6px;
                padding: 5px 8px;
                color: {t["text_primary"]};
                selection-background-color: {t["accent"]};
                selection-color: #ffffff;
            }}
            QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QListWidget:focus {{
                border: 1px solid {t["accent"]};
            }}
            QCheckBox, QRadioButton {{
                color: {t["text_primary"]};
                spacing: 7px;
            }}
            QCheckBox::indicator {{
                width: 15px;
                height: 15px;
                border: 1px solid {t["input_border"]};
                border-radius: 4px;
                background-color: {t["input_bg"]};
            }}
            QCheckBox::indicator:checked {{
                border: 1px solid {t["accent"]};
                background-color: {t["accent"]};
            }}
            QTableWidget {{
                background-color: {t["card_bg"]};
                alternate-background-color: {t["table_alt"]};
                gridline-color: {t["table_grid"]};
                color: {t["text_primary"]};
                border: 1px solid {t["card_border"]};
                border-radius: 8px;
                selection-background-color: {t["accent_soft"]};
                selection-color: {t["accent_text"]};
            }}
            QHeaderView::section {{
                background-color: {t["table_header"]};
                color: {t["text_secondary"]};
                padding: 7px 8px;
                border: none;
                border-bottom: 1px solid {t["card_border"]};
                border-right: 1px solid {t["table_grid"]};
                font-weight: 600;
                font-size: 12px;
            }}
            QProgressBar {{
                border: none;
                border-radius: 5px;
                background-color: {t["table_grid"]};
                height: 10px;
                text-align: center;
            }}
            QProgressBar::chunk {{
                background-color: {t["accent"]};
                border-radius: 5px;
            }}
            QPlainTextEdit {{
                background-color: {t["console_bg"]};
                color: {t["console_fg"]};
                font-family: "Ubuntu Mono", "DejaVu Sans Mono", monospace;
                font-size: 12px;
                border: 1px solid {t["card_border"]};
                border-radius: 8px;
                padding: 8px;
            }}
            QTabWidget::pane {{
                border: 1px solid {t["card_border"]};
                background-color: {t["card_bg"]};
                border-radius: 8px;
                top: -1px;
            }}
            QTabBar::tab {{
                background: {t["subtle_bg"]};
                color: {t["text_secondary"]};
                padding: 7px 16px;
                margin-right: 4px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                border: 1px solid {t["card_border"]};
                font-weight: 600;
            }}
            QTabBar::tab:selected {{
                background: {t["card_bg"]};
                color: {t["accent"]};
                border-bottom: 2px solid {t["accent"]};
            }}
            QScrollArea {{
                border: none;
                background: transparent;
            }}
            QSplitter::handle {{
                background-color: transparent;
                width: 10px;
            }}
            QStatusBar {{
                background-color: {t["sidebar_bg"]};
                color: {t["text_secondary"]};
                border-top: 1px solid {t["sidebar_border"]};
                font-size: 12px;
            }}
        """)

        # Refresh SVG icon colors
        for btn, icon_name, size, role in self._themed_buttons:
            if role == "primary":
                color = "#ffffff"
            elif role == "danger":
                color = t["danger_text"]
            elif role == "nav":
                color = t["nav_active_text"] if btn.isChecked() else t["icon_muted"]
            else:
                color = t["icon_color"]
            btn.setIcon(make_svg_icon(icon_name, color, size))
            btn.setIconSize(QSize(size, size))

        # Update theme toggle button text/icon
        if hasattr(self, "btn_theme_toggle"):
            if self.theme_name == "light":
                self.btn_theme_toggle.setText("Dark Mode")
                self.btn_theme_toggle.setIcon(make_svg_icon("moon", t["icon_color"], 15))
            else:
                self.btn_theme_toggle.setText("Light Mode")
                self.btn_theme_toggle.setIcon(make_svg_icon("sun", t["icon_color"], 15))

        if hasattr(self, "chk_delete"):
            self.chk_delete.setStyleSheet(f"QCheckBox {{ color: {t['danger_text']}; font-weight: 600; }}")

        if hasattr(self, "lbl_phase_banner"):
            self._set_phase_banner_style(getattr(self, "_phase_banner_state", "idle"))
        if hasattr(self, "btn_sidebar_watch_pill"):
            self._render_watchdog_badges()
        if hasattr(self, "banner_watch_restart"):
            self.banner_watch_restart.setStyleSheet(
                f"background-color: {t['warn_soft']}; color: {t['warn_text']}; "
                f"border: 1px solid {t['card_border']}; border-radius: 8px; padding: 8px 12px;"
            )

    def toggle_theme(self):
        self.apply_theme("dark" if self.theme_name == "light" else "light")

    # ----------------- Main Layout & Sidebar -----------------

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Left Sidebar Rail ----
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(224)
        v_side = QVBoxLayout(sidebar)
        v_side.setContentsMargins(12, 16, 12, 12)
        v_side.setSpacing(6)

        # Brand Header
        h_brand = QHBoxLayout()
        h_brand.setSpacing(10)
        lbl_logo = QLabel()
        lbl_logo.setPixmap(load_app_icon().pixmap(QSize(30, 30)))
        v_btext = QVBoxLayout()
        v_btext.setSpacing(0)
        lbl_btitle = QLabel("GoogleUnlimited")
        lbl_btitle.setObjectName("BrandTitle")
        lbl_bsub = QLabel("Photos Sync Controller")
        lbl_bsub.setObjectName("BrandSub")
        v_btext.addWidget(lbl_btitle)
        v_btext.addWidget(lbl_bsub)
        h_brand.addWidget(lbl_logo)
        h_brand.addLayout(v_btext, 1)
        v_side.addLayout(h_brand)
        v_side.addSpacing(12)

        # Navigation Buttons
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        nav_specs = [
            ("Upload", "upload"),
            ("Accounts", "users"),
            ("Watchdog", "eye"),
            ("Ledger", "database"),
            ("Logs", "terminal"),
        ]
        for idx, (label, icon_name) in enumerate(nav_specs):
            btn = QPushButton(f"  {label}")
            btn.setObjectName("NavButton")
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            self._register_icon_btn(btn, icon_name, 17, role="nav")
            btn.clicked.connect(lambda _chk, i=idx: self.switch_page(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append(btn)
            v_side.addWidget(btn)

        v_side.addStretch(1)

        # Divider
        div1 = QFrame()
        div1.setObjectName("Divider")
        v_side.addWidget(div1)
        v_side.addSpacing(6)

        # Quick Active Account Selector in Sidebar Footer
        lbl_qacc = QLabel("ACTIVE ACCOUNT")
        lbl_qacc.setObjectName("MutedLabel")
        v_side.addWidget(lbl_qacc)

        self.cb_account = QComboBox()
        self.cb_account.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.cb_account.currentIndexChanged.connect(self.on_account_changed)
        v_side.addWidget(self.cb_account)

        # Watchdog Quick Status Pill
        self.btn_sidebar_watch_pill = QPushButton("Watcher: Checking...")
        self.btn_sidebar_watch_pill.setCursor(Qt.PointingHandCursor)
        self.btn_sidebar_watch_pill.setToolTip("Open Watchdog controls")
        self.btn_sidebar_watch_pill.clicked.connect(lambda: self.switch_page(2))
        v_side.addWidget(self.btn_sidebar_watch_pill)

        v_side.addSpacing(4)

        # Desktop Notifications & Theme Switch
        self.chk_desktop_notify = QCheckBox("Desktop alerts")
        self.chk_desktop_notify.setChecked(True)
        self.chk_desktop_notify.toggled.connect(lambda v: self.settings.setValue("desktop_notify", v))
        v_side.addWidget(self.chk_desktop_notify)

        self.btn_theme_toggle = QPushButton("Dark Mode")
        self.btn_theme_toggle.setObjectName("GhostButton")
        self.btn_theme_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_theme_toggle.setStyleSheet("text-align: left;")
        self.btn_theme_toggle.clicked.connect(self.toggle_theme)
        v_side.addWidget(self.btn_theme_toggle)

        root.addWidget(sidebar)

        # ---- Stacked Content Area ----
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)

        self.page_upload = QWidget()
        self.page_accounts = QWidget()
        self.page_watchdog = QWidget()
        self.page_ledger = QWidget()
        self.page_logs = QWidget()

        self.pages.addWidget(self.page_upload)
        self.pages.addWidget(self.page_accounts)
        self.pages.addWidget(self.page_watchdog)
        self.pages.addWidget(self.page_ledger)
        self.pages.addWidget(self.page_logs)

        self.setup_upload_page()
        self.setup_accounts_page()
        self.setup_watchdog_page()
        self.setup_ledger_page()
        self.setup_logs_page()

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready.")

    def setup_shortcuts(self):
        for idx in range(5):
            sc = QShortcut(QKeySequence(f"Ctrl+{idx + 1}"), self)
            sc.activated.connect(lambda i=idx: self.switch_page(i))
        QShortcut(QKeySequence("Ctrl+O"), self).activated.connect(self.browse_add_folder)
        QShortcut(QKeySequence("Ctrl+Return"), self).activated.connect(lambda: self.start_upload(dry_run=False))
        QShortcut(QKeySequence("F5"), self).activated.connect(self._refresh_current_view)
        QShortcut(QKeySequence("Ctrl+Q"), self).activated.connect(self.close)

    def _refresh_current_view(self):
        idx = self.pages.currentIndex()
        if idx == 1:
            self.load_accounts()
        elif idx == 2:
            self.check_watchdog_status()
            self.load_watch_dirs()
        elif idx == 3:
            self.refresh_database_ledger()

    def switch_page(self, index: int):
        self.pages.setCurrentIndex(index)
        if 0 <= index < len(self.nav_buttons):
            self.nav_buttons[index].setChecked(True)
        # Re-tint nav icons cleanly
        t = THEMES[self.theme_name]
        for btn, icon_name, size, role in self._themed_buttons:
            if role == "nav":
                color = t["nav_active_text"] if btn.isChecked() else t["icon_muted"]
                btn.setIcon(make_svg_icon(icon_name, color, size))
        if index == 3:
            self.refresh_database_ledger()

    # =========================================================================
    # Page 1: Upload Controller
    # =========================================================================

    def setup_upload_page(self):
        outer = QVBoxLayout(self.page_upload)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(14)

        # Page header
        h_hdr = QHBoxLayout()
        v_title = QVBoxLayout()
        v_title.setSpacing(2)
        lbl_t = QLabel("Upload")
        lbl_t.setObjectName("PageTitle")
        lbl_s = QLabel("Select folders or files, choose Smart Bulk or Direct CLI mode, and monitor live progress.")
        lbl_s.setObjectName("Subtitle")
        v_title.addWidget(lbl_t)
        v_title.addWidget(lbl_s)
        h_hdr.addLayout(v_title, 1)
        outer.addLayout(h_hdr)

        splitter = QSplitter(Qt.Horizontal)
        outer.addWidget(splitter, 1)

        # ---- Left Pane (Scrollable Config + Pinned Actions) ----
        left_wrap = QWidget()
        left_container = QVBoxLayout(left_wrap)
        left_container.setContentsMargins(0, 0, 0, 0)
        left_container.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_inner = QWidget()
        left_col = QVBoxLayout(scroll_inner)
        left_col.setContentsMargins(0, 0, 6, 0)
        left_col.setSpacing(12)

        # Card 1: Sources
        card_src = CardFrame()
        v_src = QVBoxLayout(card_src)
        v_src.setContentsMargins(14, 14, 14, 14)
        v_src.setSpacing(8)

        lbl_src = QLabel("Sources")
        lbl_src.setObjectName("SectionTitle")
        v_src.addWidget(lbl_src)

        h_quick = QHBoxLayout()
        h_quick.setSpacing(6)
        self.txt_add_path = QLineEdit()
        self.txt_add_path.setPlaceholderText("Paste folder or file path, or drop items below...")
        self.txt_add_path.returnPressed.connect(self.add_typed_source_path)
        btn_add_typed = self._register_icon_btn(QPushButton("Add"), "plus", 14)
        btn_add_typed.clicked.connect(self.add_typed_source_path)
        h_quick.addWidget(self.txt_add_path, 1)
        h_quick.addWidget(btn_add_typed)
        v_src.addLayout(h_quick)

        self.list_sources = PathListWidget()
        self.list_sources.paths_dropped.connect(self.add_source_paths)
        v_src.addWidget(self.list_sources)

        h_sbtns = QHBoxLayout()
        h_sbtns.setSpacing(6)
        btn_folder = self._register_icon_btn(QPushButton("Folder"), "folder-plus", 15)
        btn_folder.setToolTip("Add a folder (Ctrl+O)")
        btn_folder.clicked.connect(self.browse_add_folder)
        btn_files = self._register_icon_btn(QPushButton("Files"), "file-plus", 15)
        btn_files.clicked.connect(self.browse_add_files)
        btn_list = self._register_icon_btn(QPushButton("Import .txt"), "list", 15)
        btn_list.clicked.connect(self.import_paths_from_file)
        btn_rem = self._register_icon_btn(QPushButton("Remove"), "trash", 14)
        btn_rem.clicked.connect(self.remove_selected_sources)
        btn_clr = QPushButton("Clear")
        btn_clr.setObjectName("GhostButton")
        btn_clr.setCursor(Qt.PointingHandCursor)
        btn_clr.clicked.connect(self.list_sources.clear)

        h_sbtns.addWidget(btn_folder)
        h_sbtns.addWidget(btn_files)
        h_sbtns.addWidget(btn_list)
        h_sbtns.addStretch()
        h_sbtns.addWidget(btn_rem)
        h_sbtns.addWidget(btn_clr)
        v_src.addLayout(h_sbtns)
        left_col.addWidget(card_src)

        # Card 2: Engine & Common Options
        card_opt = CardFrame()
        v_opt = QVBoxLayout(card_opt)
        v_opt.setContentsMargins(14, 14, 14, 14)
        v_opt.setSpacing(10)

        lbl_opt = QLabel("Engine & Options")
        lbl_opt.setObjectName("SectionTitle")
        v_opt.addWidget(lbl_opt)

        h_mode = QHBoxLayout()
        self.rb_smart_bulk = QRadioButton("Smart Bulk (bulk_upload.py)")
        self.rb_smart_bulk.setChecked(True)
        self.rb_direct_cli = QRadioButton("Direct CLI (gotohp-cli)")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.rb_smart_bulk)
        self.mode_group.addButton(self.rb_direct_cli)
        self.rb_smart_bulk.toggled.connect(self.on_mode_changed)
        h_mode.addWidget(self.rb_smart_bulk)
        h_mode.addWidget(self.rb_direct_cli)
        h_mode.addStretch()
        v_opt.addLayout(h_mode)

        self.lbl_mode_hint = QLabel()
        self.lbl_mode_hint.setObjectName("Subtitle")
        self.lbl_mode_hint.setWordWrap(True)
        v_opt.addWidget(self.lbl_mode_hint)

        h_album = QHBoxLayout()
        lbl_alb = QLabel("Album:")
        lbl_alb.setMinimumWidth(80)
        self.txt_album = QLineEdit()
        self.txt_album.setPlaceholderText("Optional (leave empty for none)")
        self.chk_auto_album = QCheckBox("AUTO (folders)")
        self.chk_auto_album.toggled.connect(self.on_auto_album_toggled)
        h_album.addWidget(lbl_alb)
        h_album.addWidget(self.txt_album, 1)
        h_album.addWidget(self.chk_auto_album)
        v_opt.addLayout(h_album)

        # Smart Bulk concurrency grid
        self.w_bulk_conc = QWidget()
        g_bulk = QGridLayout(self.w_bulk_conc)
        g_bulk.setContentsMargins(0, 0, 0, 0)
        g_bulk.setHorizontalSpacing(10)
        g_bulk.setVerticalSpacing(6)

        self.spin_large_threads = QSpinBox()
        self.spin_large_threads.setRange(1, 16)
        self.spin_large_threads.setValue(3)
        self.spin_small_threads = QSpinBox()
        self.spin_small_threads.setRange(1, 16)
        self.spin_small_threads.setValue(4)
        self.spin_size_mb = QDoubleSpinBox()
        self.spin_size_mb.setRange(1.0, 500.0)
        self.spin_size_mb.setDecimals(0)
        self.spin_size_mb.setValue(15.0)
        self.spin_size_mb.setSuffix(" MB")
        self.spin_max_retries = QSpinBox()
        self.spin_max_retries.setRange(0, 20)
        self.spin_max_retries.setValue(5)

        g_bulk.addWidget(QLabel("Large Threads:"), 0, 0)
        g_bulk.addWidget(self.spin_large_threads, 0, 1)
        g_bulk.addWidget(QLabel("Small Threads:"), 0, 2)
        g_bulk.addWidget(self.spin_small_threads, 0, 3)
        g_bulk.addWidget(QLabel("Size Split:"), 1, 0)
        g_bulk.addWidget(self.spin_size_mb, 1, 1)
        g_bulk.addWidget(QLabel("Auto Retries:"), 1, 2)
        g_bulk.addWidget(self.spin_max_retries, 1, 3)
        v_opt.addWidget(self.w_bulk_conc)

        # Direct CLI concurrency
        self.w_direct_conc = QWidget()
        h_dir = QHBoxLayout(self.w_direct_conc)
        h_dir.setContentsMargins(0, 0, 0, 0)
        lbl_t = QLabel("Threads (-t):")
        lbl_t.setMinimumWidth(80)
        self.spin_direct_threads = QSpinBox()
        self.spin_direct_threads.setRange(1, 16)
        self.spin_direct_threads.setValue(3)
        self.spin_direct_threads.setSuffix(" threads")
        h_dir.addWidget(lbl_t)
        h_dir.addWidget(self.spin_direct_threads)
        h_dir.addStretch()
        self.w_direct_conc.setVisible(False)
        v_opt.addWidget(self.w_direct_conc)

        h_rec = QHBoxLayout()
        self.chk_recursive = QCheckBox("Recursive (-r)")
        self.chk_recursive.setChecked(True)
        lbl_log = QLabel("Log Level:")
        self.cb_log_level = QComboBox()
        self.cb_log_level.addItems(["debug", "info", "warn", "error"])
        self.cb_log_level.setCurrentText("debug")
        h_rec.addWidget(self.chk_recursive)
        h_rec.addStretch()
        h_rec.addWidget(lbl_log)
        h_rec.addWidget(self.cb_log_level)
        v_opt.addLayout(h_rec)

        h_excl = QHBoxLayout()
        lbl_ex = QLabel("Exclude (-e):")
        lbl_ex.setMinimumWidth(80)
        self.txt_exclude = QLineEdit()
        self.txt_exclude.setPlaceholderText("Directory pattern to skip, e.g. @eaDir")
        h_excl.addWidget(lbl_ex)
        h_excl.addWidget(self.txt_exclude, 1)
        v_opt.addLayout(h_excl)

        left_col.addWidget(card_opt)

        # Collapsible Advanced / Live Photos / Network Section
        self.btn_toggle_advanced = self._register_icon_btn(
            QPushButton("  Advanced, Live Photos && Network Flags"), "sliders", 15
        )
        self.btn_toggle_advanced.setObjectName("AccordionButton")
        self.btn_toggle_advanced.setCheckable(True)
        self.btn_toggle_advanced.setChecked(False)
        self.btn_toggle_advanced.toggled.connect(self.on_toggle_advanced)
        left_col.addWidget(self.btn_toggle_advanced)

        self.adv_panel = CardFrame()
        self.adv_panel.setVisible(False)
        v_adv = QVBoxLayout(self.adv_panel)
        v_adv.setContentsMargins(14, 12, 14, 12)
        v_adv.setSpacing(7)

        lbl_beh = QLabel("Upload Behavior & Quality")
        lbl_beh.setObjectName("SectionTitle")
        v_adv.addWidget(lbl_beh)

        self.chk_force = QCheckBox("--force (Bypass cloud SHA-1 dedup & re-upload)")
        self.chk_delete = QCheckBox("--delete (Permanently delete local files after upload)")
        self.chk_date_from_name = QCheckBox("--date-from-filename (Extract timestamp from filename)")
        self.chk_saver = QCheckBox("--saver (Storage Saver quality instead of Original)")
        self.chk_use_quota = QCheckBox("--use-quota (Count uploads against Drive quota)")
        self.chk_disable_filter = QCheckBox("--disable-filter (Disable media extension filter)")

        for cb in (
            self.chk_force, self.chk_delete, self.chk_date_from_name,
            self.chk_saver, self.chk_use_quota, self.chk_disable_filter
        ):
            cb.toggled.connect(self.update_advanced_badge)
            v_adv.addWidget(cb)

        lbl_lp = QLabel("Apple Live Photos")
        lbl_lp.setObjectName("SectionTitle")
        lbl_lp.setContentsMargins(0, 6, 0, 0)
        v_adv.addWidget(lbl_lp)

        self.chk_pair_live = QCheckBox("--pair-live-photos (Pair JPG/HEIC + MOV bursts)")
        self.chk_upload_incomplete_live = QCheckBox("--upload-incomplete-live-photos")
        self.chk_update_existing_live = QCheckBox("--update-existing-photos-to-live")
        self.chk_ignore_apple_meta = QCheckBox("--ignore-apple-metadata (Match by filename stem)")

        for cb in (
            self.chk_pair_live, self.chk_upload_incomplete_live,
            self.chk_update_existing_live, self.chk_ignore_apple_meta
        ):
            cb.toggled.connect(self.update_advanced_badge)
            v_adv.addWidget(cb)

        lbl_net = QLabel("Network & Batch Tuning")
        lbl_net.setObjectName("SectionTitle")
        lbl_net.setContentsMargins(0, 6, 0, 0)
        v_adv.addWidget(lbl_net)

        h_prx = QHBoxLayout()
        lbl_prx = QLabel("Proxy:")
        lbl_prx.setMinimumWidth(80)
        self.txt_proxy = QLineEdit()
        self.txt_proxy.setPlaceholderText("http://host:port or socks5://host:port")
        self.txt_proxy.textChanged.connect(self.update_advanced_badge)
        h_prx.addWidget(lbl_prx)
        h_prx.addWidget(self.txt_proxy, 1)
        v_adv.addLayout(h_prx)

        self.w_bulk_tuning = QWidget()
        g_tune = QGridLayout(self.w_bulk_tuning)
        g_tune.setContentsMargins(0, 4, 0, 0)
        g_tune.setHorizontalSpacing(10)
        g_tune.setVerticalSpacing(6)

        self.spin_large_batch = QSpinBox()
        self.spin_large_batch.setRange(1, 200)
        self.spin_large_batch.setValue(15)
        self.spin_small_batch = QSpinBox()
        self.spin_small_batch.setRange(1, 500)
        self.spin_small_batch.setValue(50)
        self.spin_retry_threads = QSpinBox()
        self.spin_retry_threads.setRange(1, 8)
        self.spin_retry_threads.setValue(2)
        self.spin_cooldown = QSpinBox()
        self.spin_cooldown.setRange(5, 600)
        self.spin_cooldown.setValue(65)
        self.spin_cooldown.setSuffix(" s")

        g_tune.addWidget(QLabel("Large Batch:"), 0, 0)
        g_tune.addWidget(self.spin_large_batch, 0, 1)
        g_tune.addWidget(QLabel("Small Batch:"), 0, 2)
        g_tune.addWidget(self.spin_small_batch, 0, 3)
        g_tune.addWidget(QLabel("Retry Threads:"), 1, 0)
        g_tune.addWidget(self.spin_retry_threads, 1, 1)
        g_tune.addWidget(QLabel("Cooldown:"), 1, 2)
        g_tune.addWidget(self.spin_cooldown, 1, 3)
        v_adv.addWidget(self.w_bulk_tuning)

        left_col.addWidget(self.adv_panel)
        left_col.addStretch()

        scroll.setWidget(scroll_inner)
        left_container.addWidget(scroll, 1)

        # Pinned Action Bar
        h_act = QHBoxLayout()
        h_act.setSpacing(8)
        self.btn_start_upload = self._register_icon_btn(QPushButton("Start Upload"), "play", 15, role="primary")
        self.btn_start_upload.setObjectName("PrimaryButton")
        self.btn_start_upload.setToolTip("Start uploading selected sources (Ctrl+Enter)")
        self.btn_start_upload.clicked.connect(lambda: self.start_upload(dry_run=False))

        self.btn_dry_run = self._register_icon_btn(QPushButton("Dry Run"), "search", 15)
        self.btn_dry_run.setToolTip("Scan files and preview large/small split without uploading")
        self.btn_dry_run.clicked.connect(lambda: self.start_upload(dry_run=True))

        self.btn_cancel_upload = self._register_icon_btn(QPushButton("Cancel"), "square", 14, role="primary")
        self.btn_cancel_upload.setObjectName("DangerButton")
        self.btn_cancel_upload.setEnabled(False)
        self.btn_cancel_upload.clicked.connect(self.cancel_upload)

        h_act.addWidget(self.btn_start_upload, 2)
        h_act.addWidget(self.btn_dry_run, 1)
        h_act.addWidget(self.btn_cancel_upload, 1)
        left_container.addLayout(h_act)

        # ---- Right Pane (Live Execution Card) ----
        right_card = CardFrame()
        v_right = QVBoxLayout(right_card)
        v_right.setContentsMargins(16, 16, 16, 16)
        v_right.setSpacing(12)

        self.lbl_phase_banner = QLabel("Ready — add folder(s) or file(s) and click Start Upload or Dry Run.")
        self.lbl_phase_banner.setWordWrap(True)
        self._phase_banner_state = "idle"
        v_right.addWidget(self.lbl_phase_banner)

        # Slim modern progress header + bar
        h_prog_meta = QHBoxLayout()
        self.lbl_progress_count = QLabel("0 / 0 files")
        self.lbl_progress_count.setObjectName("SectionTitle")
        self.lbl_progress_bytes = QLabel("0 B / 0 B")
        self.lbl_progress_bytes.setObjectName("Subtitle")
        h_prog_meta.addWidget(self.lbl_progress_count)
        h_prog_meta.addStretch()
        h_prog_meta.addWidget(self.lbl_progress_bytes)
        v_right.addLayout(h_prog_meta)

        self.prog_bar = QProgressBar()
        self.prog_bar.setRange(0, 100)
        self.prog_bar.setValue(0)
        self.prog_bar.setTextVisible(False)
        v_right.addWidget(self.prog_bar)

        # 4-Tile KPI Summary Strip
        h_kpi = QHBoxLayout()
        h_kpi.setSpacing(8)
        self.tile_uploaded = MetricTile("UPLOADED", "0")
        self.tile_skipped = MetricTile("SKIPPED", "0")
        self.tile_failed = MetricTile("FAILED", "0")
        self.tile_speed = MetricTile("SPEED / ETA", "--")
        for tile in (self.tile_uploaded, self.tile_skipped, self.tile_failed, self.tile_speed):
            h_kpi.addWidget(tile, 1)
        v_right.addLayout(h_kpi)

        # Activity table header + filter
        h_act_hdr = QHBoxLayout()
        lbl_act = QLabel("Live File Activity")
        lbl_act.setObjectName("SectionTitle")
        self.cb_activity_filter = QComboBox()
        self.cb_activity_filter.addItems(["All", "Failed Only", "Uploading", "Uploaded", "Skipped"])
        self.cb_activity_filter.currentTextChanged.connect(self.apply_activity_filter)
        btn_clr_act = QPushButton("Clear")
        btn_clr_act.setObjectName("GhostButton")
        btn_clr_act.setCursor(Qt.PointingHandCursor)
        btn_clr_act.clicked.connect(self.clear_activity_table)
        h_act_hdr.addWidget(lbl_act)
        h_act_hdr.addStretch()
        h_act_hdr.addWidget(QLabel("Filter:"))
        h_act_hdr.addWidget(self.cb_activity_filter)
        h_act_hdr.addWidget(btn_clr_act)
        v_right.addLayout(h_act_hdr)

        self.table_activity = QTableWidget(0, 4)
        self.table_activity.setHorizontalHeaderLabels(["File", "Size", "Status", "Details"])
        self.table_activity.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table_activity.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_activity.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table_activity.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table_activity.verticalHeader().setVisible(False)
        self.table_activity.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_activity.setAlternatingRowColors(True)
        v_right.addWidget(self.table_activity, 1)

        splitter.addWidget(left_wrap)
        splitter.addWidget(right_card)
        splitter.setSizes([470, 530])

    # =========================================================================
    # Page 2: Accounts
    # =========================================================================

    def setup_accounts_page(self):
        layout = QVBoxLayout(self.page_accounts)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        h_hdr = QHBoxLayout()
        v_t = QVBoxLayout()
        v_t.setSpacing(2)
        lbl_t = QLabel("Accounts")
        lbl_t.setObjectName("PageTitle")
        lbl_s = QLabel("Manage Google Photos credentials stored in gotohp.config. Add accounts natively via isolated Firefox.")
        lbl_s.setObjectName("Subtitle")
        v_t.addWidget(lbl_t)
        v_t.addWidget(lbl_s)
        h_hdr.addLayout(v_t, 1)

        self.btn_add_account = self._register_icon_btn(QPushButton("Add Account"), "plus", 16, role="primary")
        self.btn_add_account.setObjectName("PrimaryButton")
        self.btn_add_account.clicked.connect(self.open_add_account_dialog)
        h_hdr.addWidget(self.btn_add_account)
        layout.addLayout(h_hdr)

        card = CardFrame()
        v_card = QVBoxLayout(card)
        v_card.setContentsMargins(16, 16, 16, 16)
        v_card.setSpacing(12)

        h_top = QHBoxLayout()
        lbl_list = QLabel("Configured Accounts")
        lbl_list.setObjectName("SectionTitle")
        btn_ref_acc = self._register_icon_btn(QPushButton("Refresh"), "refresh", 14)
        btn_ref_acc.clicked.connect(self.load_accounts)
        h_top.addWidget(lbl_list)
        h_top.addStretch()
        h_top.addWidget(btn_ref_acc)
        v_card.addLayout(h_top)

        self.table_accounts = QTableWidget(0, 3)
        self.table_accounts.setHorizontalHeaderLabels(["Account Email", "Status", "Actions"])
        self.table_accounts.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table_accounts.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_accounts.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table_accounts.verticalHeader().setVisible(False)
        self.table_accounts.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_accounts.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table_accounts.setSelectionBehavior(QAbstractItemView.SelectRows)
        v_card.addWidget(self.table_accounts, 1)

        lbl_cfg = QLabel(f"Config file: {CONFIG_FILE}")
        lbl_cfg.setObjectName("MutedLabel")
        v_card.addWidget(lbl_cfg)

        layout.addWidget(card, 1)

    # =========================================================================
    # Page 3: Watchdog & Monitored Directories
    # =========================================================================

    def setup_watchdog_page(self):
        layout = QVBoxLayout(self.page_watchdog)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        v_t = QVBoxLayout()
        v_t.setSpacing(2)
        lbl_t = QLabel("Watchdog")
        lbl_t.setObjectName("PageTitle")
        lbl_s = QLabel("Control the background inotifywait watcher, login auto-start service, monitored folders, and retry queue.")
        lbl_s.setObjectName("Subtitle")
        v_t.addWidget(lbl_t)
        v_t.addWidget(lbl_s)
        layout.addLayout(v_t)

        # Service Control Card
        card_svc = CardFrame()
        v_svc = QVBoxLayout(card_svc)
        v_svc.setContentsMargins(16, 14, 16, 14)
        v_svc.setSpacing(10)

        h_svc = QHBoxLayout()
        self.lbl_watchdog_status = QLabel("Checking watcher status...")
        self.lbl_autostart_status = QLabel("Auto-start: checking...")
        self.lbl_autostart_status.setObjectName("Subtitle")

        self.btn_start_watch = self._register_icon_btn(QPushButton("Start Watcher"), "play", 15, role="primary")
        self.btn_start_watch.setObjectName("PrimaryButton")
        self.btn_start_watch.clicked.connect(self.start_watchdog)

        self.btn_stop_watch = self._register_icon_btn(QPushButton("Stop Watcher"), "square", 14, role="primary")
        self.btn_stop_watch.setObjectName("DangerButton")
        self.btn_stop_watch.clicked.connect(self.stop_watchdog)

        self.btn_toggle_autostart = self._register_icon_btn(QPushButton("Enable Auto-Start"), "power", 14)
        self.btn_toggle_autostart.clicked.connect(self.toggle_systemd_autostart)

        h_svc.addWidget(self.lbl_watchdog_status)
        h_svc.addSpacing(8)
        h_svc.addWidget(self.lbl_autostart_status)
        h_svc.addStretch()
        h_svc.addWidget(self.btn_toggle_autostart)
        h_svc.addWidget(self.btn_start_watch)
        h_svc.addWidget(self.btn_stop_watch)
        v_svc.addLayout(h_svc)

        # Retry Queue Action Row
        div = QFrame()
        div.setObjectName("Divider")
        v_svc.addWidget(div)

        h_retry = QHBoxLayout()
        self.lbl_retry_summary = QLabel("Retry queue: 0 pending file(s)")
        self.lbl_retry_summary.setObjectName("Subtitle")
        self.btn_flush_queue = self._register_icon_btn(QPushButton("Reset Retry Attempts"), "refresh", 14)
        self.btn_flush_queue.clicked.connect(self.flush_retries)
        self.btn_run_retry_now = self._register_icon_btn(QPushButton("Upload Retry Queue Now"), "upload", 14)
        self.btn_run_retry_now.clicked.connect(self.run_retry_queue_now)
        h_retry.addWidget(self.lbl_retry_summary)
        h_retry.addStretch()
        h_retry.addWidget(self.btn_flush_queue)
        h_retry.addWidget(self.btn_run_retry_now)
        v_svc.addLayout(h_retry)

        layout.addWidget(card_svc)

        # Restart Warning Banner (shown when watch_dirs.txt changes while watcher is running)
        self.banner_watch_restart = QFrame()
        self.banner_watch_restart.setVisible(False)
        h_warn = QHBoxLayout(self.banner_watch_restart)
        h_warn.setContentsMargins(10, 6, 10, 6)
        lbl_warn = QLabel("watch_dirs.txt was updated while the watcher is running. Restart the watcher to apply changes.")
        btn_restart_w = QPushButton("Restart Watcher")
        btn_restart_w.setCursor(Qt.PointingHandCursor)
        btn_restart_w.clicked.connect(self.restart_watchdog)
        h_warn.addWidget(lbl_warn, 1)
        h_warn.addWidget(btn_restart_w)
        layout.addWidget(self.banner_watch_restart)

        # Monitored Directories Card
        card_dirs = CardFrame()
        v_dirs = QVBoxLayout(card_dirs)
        v_dirs.setContentsMargins(16, 14, 16, 14)
        v_dirs.setSpacing(10)

        lbl_dtitle = QLabel("Monitored Directories (watch_dirs.txt)")
        lbl_dtitle.setObjectName("SectionTitle")
        v_dirs.addWidget(lbl_dtitle)

        self.table_dirs = QTableWidget(0, 2)
        self.table_dirs.setHorizontalHeaderLabels(["Directory Path", "Accessibility"])
        self.table_dirs.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table_dirs.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_dirs.verticalHeader().setVisible(False)
        self.table_dirs.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_dirs.setAlternatingRowColors(True)
        v_dirs.addWidget(self.table_dirs, 1)

        h_dbtn = QHBoxLayout()
        btn_add_dir = self._register_icon_btn(QPushButton("Add Directory"), "folder-plus", 15)
        btn_add_dir.clicked.connect(self.add_watch_dir)
        btn_rem_dir = self._register_icon_btn(QPushButton("Remove Selected"), "trash", 14)
        btn_rem_dir.clicked.connect(self.remove_watch_dir)
        btn_save_dirs = self._register_icon_btn(QPushButton("Save watch_dirs.txt"), "check", 15, role="primary")
        btn_save_dirs.setObjectName("PrimaryButton")
        btn_save_dirs.clicked.connect(self.save_watch_dirs)
        h_dbtn.addWidget(btn_add_dir)
        h_dbtn.addWidget(btn_rem_dir)
        h_dbtn.addStretch()
        h_dbtn.addWidget(btn_save_dirs)
        v_dirs.addLayout(h_dbtn)

        layout.addWidget(card_dirs, 1)

    # =========================================================================
    # Page 4: Database Ledger (gphotos.db)
    # =========================================================================

    def setup_ledger_page(self):
        layout = QVBoxLayout(self.page_ledger)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        v_t = QVBoxLayout()
        v_t.setSpacing(2)
        lbl_t = QLabel("Database Ledger")
        lbl_t.setObjectName("PageTitle")
        lbl_s = QLabel("Browse recorded uploads and pending retry entries tracked by the background watcher in gphotos.db.")
        lbl_s.setObjectName("Subtitle")
        v_t.addWidget(lbl_t)
        v_t.addWidget(lbl_s)
        layout.addLayout(v_t)

        # Summary KPI Strip
        h_kpi = QHBoxLayout()
        h_kpi.setSpacing(10)
        self.tile_db_uploads = MetricTile("RECORDED UPLOADS", "0")
        self.tile_db_size = MetricTile("RECORDED SIZE", "0 B")
        self.tile_db_retries = MetricTile("PENDING RETRIES", "0")
        for tile in (self.tile_db_uploads, self.tile_db_size, self.tile_db_retries):
            h_kpi.addWidget(tile, 1)
        layout.addLayout(h_kpi)

        card = CardFrame()
        v_card = QVBoxLayout(card)
        v_card.setContentsMargins(16, 14, 16, 14)
        v_card.setSpacing(10)

        h_ctrl = QHBoxLayout()
        self.txt_db_filter = QLineEdit()
        self.txt_db_filter.setPlaceholderText("Filter by file name or path...")
        self.txt_db_filter.textChanged.connect(self.filter_ledger)
        btn_refresh = self._register_icon_btn(QPushButton("Refresh"), "refresh", 14)
        btn_refresh.setToolTip("Refresh ledger (F5)")
        btn_refresh.clicked.connect(self.refresh_database_ledger)
        h_ctrl.addWidget(self.txt_db_filter, 1)
        h_ctrl.addWidget(btn_refresh)
        v_card.addLayout(h_ctrl)

        self.ledger_tabs = QTabWidget()

        # Uploads sub-tab
        self.table_ledger = QTableWidget(0, 5)
        self.table_ledger.setHorizontalHeaderLabels(["File Name", "Size", "SHA-256 Hash", "Uploaded At", "Full Path"])
        self.table_ledger.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_ledger.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_ledger.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table_ledger.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table_ledger.verticalHeader().setVisible(False)
        self.table_ledger.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_ledger.setAlternatingRowColors(True)
        self.ledger_tabs.addTab(self.table_ledger, "Uploads")

        # Retry queue sub-tab
        self.table_retries = QTableWidget(0, 3)
        self.table_retries.setHorizontalHeaderLabels(["File Path", "Attempts", "Last Attempt"])
        self.table_retries.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table_retries.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_retries.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table_retries.verticalHeader().setVisible(False)
        self.table_retries.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_retries.setAlternatingRowColors(True)
        self.ledger_tabs.addTab(self.table_retries, "Retry Queue")

        v_card.addWidget(self.ledger_tabs, 1)
        layout.addWidget(card, 1)

    # =========================================================================
    # Page 5: Logs
    # =========================================================================

    def setup_logs_page(self):
        layout = QVBoxLayout(self.page_logs)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        v_t = QVBoxLayout()
        v_t.setSpacing(2)
        lbl_t = QLabel("Terminal Output")
        lbl_t.setObjectName("PageTitle")
        lbl_s = QLabel("Live process logs and checkpoint history. Full per-file logs are also persisted to /tmp/bulk_upload_*.log.")
        lbl_s.setObjectName("Subtitle")
        v_t.addWidget(lbl_t)
        v_t.addWidget(lbl_s)
        layout.addLayout(v_t)

        card = CardFrame()
        v_card = QVBoxLayout(card)
        v_card.setContentsMargins(14, 14, 14, 14)
        v_card.setSpacing(10)

        h_top = QHBoxLayout()
        self.chk_show_raw_cli = QCheckBox("Show raw [cli] slog lines")
        self.chk_show_raw_cli.setChecked(False)
        self.chk_auto_scroll = QCheckBox("Auto-scroll")
        self.chk_auto_scroll.setChecked(True)
        self.lbl_log_file = QLabel("Log file: none yet")
        self.lbl_log_file.setObjectName("Subtitle")
        self.btn_copy_log_path = self._register_icon_btn(QPushButton("Copy Path"), "copy", 14)
        self.btn_copy_log_path.setEnabled(False)
        self.btn_copy_log_path.clicked.connect(self.copy_log_path)
        btn_clear = QPushButton("Clear")
        btn_clear.setObjectName("GhostButton")
        btn_clear.setCursor(Qt.PointingHandCursor)
        btn_clear.clicked.connect(self.txt_raw_log.clear if hasattr(self, "txt_raw_log") else lambda: None)

        h_top.addWidget(self.chk_show_raw_cli)
        h_top.addWidget(self.chk_auto_scroll)
        h_top.addSpacing(12)
        h_top.addWidget(self.lbl_log_file, 1)
        h_top.addWidget(self.btn_copy_log_path)
        h_top.addWidget(btn_clear)
        v_card.addLayout(h_top)

        self.txt_raw_log = QPlainTextEdit()
        self.txt_raw_log.setReadOnly(True)
        self.txt_raw_log.document().setMaximumBlockCount(MAX_LOG_LINES)
        btn_clear.clicked.disconnect()
        btn_clear.clicked.connect(self.txt_raw_log.clear)
        v_card.addWidget(self.txt_raw_log, 1)

        layout.addWidget(card, 1)

    # =========================================================================
    # Preferences & UI State Helpers
    # =========================================================================

    def restore_preferences(self):
        saved_paths = self.settings.value("source_paths", [], type=list)
        if saved_paths:
            self.add_source_paths(saved_paths, save=False)

        mode = self.settings.value("engine_mode", "bulk", type=str)
        if mode == "direct":
            self.rb_direct_cli.setChecked(True)
        else:
            self.rb_smart_bulk.setChecked(True)

        self.spin_large_threads.setValue(self.settings.value("large_threads", 3, type=int))
        self.spin_small_threads.setValue(self.settings.value("small_threads", 4, type=int))
        self.spin_direct_threads.setValue(self.settings.value("direct_threads", 3, type=int))
        self.spin_size_mb.setValue(self.settings.value("size_mb", 15.0, type=float))
        self.spin_max_retries.setValue(self.settings.value("max_retries", 5, type=int))
        self.txt_exclude.setText(self.settings.value("exclude", "", type=str))
        self.txt_proxy.setText(self.settings.value("proxy", "", type=str))
        self.cb_log_level.setCurrentText(self.settings.value("log_level", "debug", type=str))
        self.chk_desktop_notify.setChecked(self.settings.value("desktop_notify", True, type=bool))
        self.on_mode_changed()
        self.update_advanced_badge()

    def save_preferences(self):
        paths = [self.list_sources.item(i).text() for i in range(self.list_sources.count())]
        self.settings.setValue("source_paths", paths)
        self.settings.setValue("engine_mode", "bulk" if self.rb_smart_bulk.isChecked() else "direct")
        self.settings.setValue("large_threads", self.spin_large_threads.value())
        self.settings.setValue("small_threads", self.spin_small_threads.value())
        self.settings.setValue("direct_threads", self.spin_direct_threads.value())
        self.settings.setValue("size_mb", self.spin_size_mb.value())
        self.settings.setValue("max_retries", self.spin_max_retries.value())
        self.settings.setValue("exclude", self.txt_exclude.text().strip())
        self.settings.setValue("proxy", self.txt_proxy.text().strip())
        self.settings.setValue("log_level", self.cb_log_level.currentText())
        self.settings.setValue("desktop_notify", self.chk_desktop_notify.isChecked())

    def on_mode_changed(self):
        is_bulk = self.rb_smart_bulk.isChecked()
        self.w_bulk_conc.setVisible(is_bulk)
        self.w_bulk_tuning.setVisible(is_bulk)
        self.w_direct_conc.setVisible(not is_bulk)
        if is_bulk:
            self.lbl_mode_hint.setText(
                "Splits large/small files, skips dotfiles, checkpoints batches, and retries 409/429 with cooldown."
            )
        else:
            self.lbl_mode_hint.setText(
                "Single-pass direct gotohp-cli upload --no-tui with pre-scan totals and live slog/JSON tracking."
            )

    def on_auto_album_toggled(self, checked: bool):
        if checked:
            self._saved_manual_album = self.txt_album.text()
            self.txt_album.setText("AUTO")
            self.txt_album.setEnabled(False)
        else:
            self.txt_album.setEnabled(True)
            self.txt_album.setText(self._saved_manual_album if self._saved_manual_album != "AUTO" else "")

    def on_toggle_advanced(self, expanded: bool):
        self.adv_panel.setVisible(expanded)
        self.update_advanced_badge()

    def update_advanced_badge(self):
        active = sum([
            self.chk_force.isChecked(),
            self.chk_delete.isChecked(),
            self.chk_date_from_name.isChecked(),
            self.chk_saver.isChecked(),
            self.chk_use_quota.isChecked(),
            self.chk_disable_filter.isChecked(),
            self.chk_pair_live.isChecked(),
            self.chk_upload_incomplete_live.isChecked(),
            self.chk_update_existing_live.isChecked(),
            self.chk_ignore_apple_meta.isChecked(),
            bool(self.txt_proxy.text().strip()),
        ])
        state_lbl = "Hide" if self.btn_toggle_advanced.isChecked() else "Show"
        suffix = f" ({active} active)" if active > 0 else ""
        self.btn_toggle_advanced.setText(f"  {state_lbl} Advanced, Live Photos && Network Flags{suffix}")

    def _set_phase_banner_style(self, state: str):
        self._phase_banner_state = state
        t = THEMES[self.theme_name]
        mapping = {
            "idle": (t["subtle_bg"], t["text_secondary"]),
            "running": (t["info_soft"], t["info_text"]),
            "cooldown": (t["warn_soft"], t["warn_text"]),
            "success": (t["success_soft"], t["success_text"]),
            "error": (t["danger_soft"], t["danger_text"]),
        }
        bg, fg = mapping.get(state, mapping["idle"])
        self.lbl_phase_banner.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {t['card_border']}; "
            "border-radius: 7px; padding: 9px 12px; font-weight: 600;"
        )

    # =========================================================================
    # Source Paths
    # =========================================================================

    def add_source_paths(self, paths: list, save: bool = True):
        existing = {self.list_sources.item(i).text() for i in range(self.list_sources.count())}
        added = 0
        for raw in paths:
            p = str(raw).strip()
            if p and p not in existing:
                self.list_sources.addItem(p)
                existing.add(p)
                added += 1
        if added and save:
            self.save_preferences()

    def add_typed_source_path(self):
        p = self.txt_add_path.text().strip()
        if not p:
            return
        expanded = str(Path(p).expanduser())
        if not Path(expanded).exists():
            QMessageBox.warning(self, "Path Not Found", f"Path does not exist:\n{expanded}")
            return
        self.add_source_paths([expanded])
        self.txt_add_path.clear()

    def _last_browse_dir(self) -> str:
        if self.list_sources.count() > 0:
            last = Path(self.list_sources.item(self.list_sources.count() - 1).text())
            if last.is_dir():
                return str(last)
            if last.parent.exists():
                return str(last.parent)
        return str(Path.home())

    def browse_add_folder(self):
        dir_path = QFileDialog.getExistingDirectory(self, "Select Folder to Upload", self._last_browse_dir())
        if dir_path:
            self.add_source_paths([dir_path])

    def browse_add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select Media File(s)", self._last_browse_dir())
        if files:
            self.add_source_paths(files)

    def import_paths_from_file(self):
        txt_path, _ = QFileDialog.getOpenFileName(
            self, "Select File List (.txt)", str(Path.home()), "Text Files (*.txt);;All Files (*)"
        )
        if not txt_path:
            return
        try:
            lines = [
                ln.strip()
                for ln in Path(txt_path).read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            self.add_source_paths(lines)
            self.status_bar.showMessage(f"Imported {len(lines)} path(s) from {Path(txt_path).name}", 4000)
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", f"Could not read file list:\n{exc}")

    def remove_selected_sources(self):
        for item in self.list_sources.selectedItems():
            self.list_sources.takeItem(self.list_sources.row(item))
        self.save_preferences()

    # =========================================================================
    # Account Management
    # =========================================================================

    def load_accounts(self):
        self.cb_account.blockSignals(True)
        self.cb_account.clear()

        accounts = []
        selected = ""

        if GOTOHP_BIN.exists():
            try:
                cmd = [str(GOTOHP_BIN)]
                if CONFIG_FILE.exists():
                    cmd.extend(["--config", str(CONFIG_FILE)])
                cmd.extend(["creds", "list"])
                res = subprocess.run(cmd, cwd=str(SCRIPT_DIR), capture_output=True, text=True, timeout=5)
                for line in res.stdout.splitlines():
                    m = re.match(r"^\s*(\*)?\s*([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\s*$", line)
                    if m:
                        is_sel, email = m.groups()
                        if email not in accounts:
                            accounts.append(email)
                        if is_sel:
                            selected = email
            except Exception:
                pass

        if not accounts and CONFIG_FILE.exists():
            try:
                content = CONFIG_FILE.read_text(errors="ignore")
                emails = re.findall(r"Email=([a-zA-Z0-9._%+-]+(?:%40|@)[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", content)
                for e in emails:
                    c = e.replace("%40", "@")
                    if c not in accounts:
                        accounts.append(c)
                m_sel = re.search(
                    r"selected:\s*['\"]?([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})['\"]?", content
                )
                if m_sel:
                    selected = m_sel.group(1)
            except Exception:
                pass

        self._accounts_cache = accounts
        self._active_account_cache = selected or (accounts[0] if accounts else "")

        for acc in accounts:
            self.cb_account.addItem(acc)

        if self._active_account_cache:
            idx = self.cb_account.findText(self._active_account_cache)
            if idx >= 0:
                self.cb_account.setCurrentIndex(idx)

        self.cb_account.blockSignals(False)
        self._populate_accounts_table()

    def _populate_accounts_table(self):
        t = THEMES[self.theme_name]
        self.table_accounts.setRowCount(0)
        for email in self._accounts_cache:
            r = self.table_accounts.rowCount()
            self.table_accounts.insertRow(r)
            self.table_accounts.setRowHeight(r, 42)
            is_active = email == self._active_account_cache

            self.table_accounts.setItem(r, 0, QTableWidgetItem(email))
            st_item = QTableWidgetItem("Active" if is_active else "Available")
            st_item.setForeground(QColor(t["accent"] if is_active else t["text_muted"]))
            self.table_accounts.setItem(r, 1, st_item)

            act_widget = QWidget()
            h = QHBoxLayout(act_widget)
            h.setContentsMargins(6, 4, 6, 4)
            h.setSpacing(6)
            if not is_active:
                btn_use = QPushButton("Set Active")
                btn_use.setCursor(Qt.PointingHandCursor)
                btn_use.clicked.connect(lambda _chk, e=email: self.set_active_account(e))
                h.addWidget(btn_use)
            btn_rm = QPushButton("Remove")
            btn_rm.setObjectName("DangerGhostButton")
            btn_rm.setCursor(Qt.PointingHandCursor)
            btn_rm.clicked.connect(lambda _chk, e=email: self.remove_account(e))
            h.addWidget(btn_rm)
            h.addStretch()
            self.table_accounts.setCellWidget(r, 2, act_widget)

    def set_active_account(self, email: str):
        idx = self.cb_account.findText(email)
        if idx >= 0:
            self.cb_account.setCurrentIndex(idx)

    def on_account_changed(self):
        email = self.cb_account.currentText().strip()
        if not email:
            return
        self.append_log(f"Switching active account to {email}...")
        try:
            cmd = [str(GOTOHP_BIN)]
            if CONFIG_FILE.exists():
                cmd.extend(["--config", str(CONFIG_FILE)])
            cmd.extend(["creds", "set", email])
            res = subprocess.run(cmd, cwd=str(SCRIPT_DIR), capture_output=True, text=True, timeout=5)
            if res.returncode == 0:
                self._active_account_cache = email
                self._populate_accounts_table()
                self.status_bar.showMessage(f"Active account set to {email}", 4000)
            else:
                err = (res.stderr or res.stdout).strip()
                self.append_log(f"[ERROR] Failed to switch account: {err}")
        except Exception as e:
            self.append_log(f"[ERROR] Failed to switch account: {e}")

    def open_add_account_dialog(self):
        dlg = AddAccountDialog(
            default_proxy=self.txt_proxy.text().strip(),
            theme_name=self.theme_name,
            parent=self,
        )
        dlg.account_added.connect(self._on_account_added)
        dlg.exec_()

    def _on_account_added(self, msg: str):
        self.append_log(f"[AUTH] {msg}")
        self.load_accounts()
        active = self.cb_account.currentText()
        if active:
            self.status_bar.showMessage(f"Connected & switched to {active}", 5000)

    def remove_account(self, email: str):
        if not email:
            return
        ans = QMessageBox.question(
            self,
            "Remove Account",
            f"Remove stored credentials for:\n\n{email}\n\nfrom {CONFIG_FILE.name}?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return

        try:
            cmd = [str(GOTOHP_BIN)]
            if CONFIG_FILE.exists():
                cmd.extend(["--config", str(CONFIG_FILE)])
            cmd.extend(["creds", "remove", email])
            res = subprocess.run(cmd, cwd=str(SCRIPT_DIR), capture_output=True, text=True, timeout=10)
            if res.returncode == 0:
                self.append_log(f"[AUTH] Removed account: {email}")
                self.load_accounts()
                self.status_bar.showMessage(f"Removed account {email}", 4000)
            else:
                err = (res.stderr or res.stdout).strip()
                QMessageBox.warning(self, "Remove Failed", err or "Failed to remove account.")
                self.append_log(f"[ERROR] Failed to remove {email}: {err}")
        except Exception as exc:
            QMessageBox.warning(self, "Remove Failed", str(exc))

    # =========================================================================
    # Watchdog & Monitored Directories
    # =========================================================================

    def _render_watchdog_badges(self):
        t = THEMES[self.theme_name]
        if self._watcher_active:
            self.lbl_watchdog_status.setStyleSheet(
                f"background-color: {t['success_soft']}; color: {t['success_text']}; "
                "border-radius: 6px; padding: 5px 10px; font-weight: 700;"
            )
            self.btn_sidebar_watch_pill.setStyleSheet(
                f"text-align: left; background-color: {t['success_soft']}; color: {t['success_text']}; "
                "border: none; border-radius: 6px; padding: 6px 10px; font-size: 12px; font-weight: 600;"
            )
        else:
            self.lbl_watchdog_status.setStyleSheet(
                f"background-color: {t['subtle_bg']}; color: {t['text_secondary']}; "
                f"border: 1px solid {t['card_border']}; border-radius: 6px; padding: 5px 10px; font-weight: 700;"
            )
            self.btn_sidebar_watch_pill.setStyleSheet(
                f"text-align: left; background-color: {t['card_bg']}; color: {t['text_secondary']}; "
                f"border: 1px solid {t['card_border']}; border-radius: 6px; padding: 6px 10px; font-size: 12px; font-weight: 600;"
            )

    def check_watchdog_status(self):
        is_active = False
        pid_info = ""

        if PID_FILE.exists():
            try:
                pid = PID_FILE.read_text().strip()
                if pid and Path(f"/proc/{pid}").exists():
                    is_active = True
                    pid_info = f"PID {pid}"
            except Exception:
                pass

        autostart_enabled = False
        try:
            res = subprocess.run(
                ["systemctl", "--user", "is-active", "google-unlimited.service"],
                capture_output=True, text=True, timeout=2,
            )
            if res.stdout.strip() == "active":
                is_active = True
                pid_info = "systemd active"
            res_en = subprocess.run(
                ["systemctl", "--user", "is-enabled", "google-unlimited.service"],
                capture_output=True, text=True, timeout=2,
            )
            autostart_enabled = res_en.stdout.strip() == "enabled"
        except Exception:
            pass

        self._watcher_active = is_active
        self._autostart_enabled = autostart_enabled

        if is_active:
            self.lbl_watchdog_status.setText(f"Watcher Active ({pid_info})")
            self.btn_sidebar_watch_pill.setText(f"Watcher: Active")
            self.btn_start_watch.setEnabled(False)
            self.btn_stop_watch.setEnabled(True)
        else:
            self.lbl_watchdog_status.setText("Watcher Stopped")
            self.btn_sidebar_watch_pill.setText("Watcher: Stopped")
            self.btn_start_watch.setEnabled(True)
            self.btn_stop_watch.setEnabled(False)
            self._watch_dirs_dirty = False
            self.banner_watch_restart.setVisible(False)

        self.lbl_autostart_status.setText(f"Login auto-start: {'Enabled' if autostart_enabled else 'Disabled'}")
        self.btn_toggle_autostart.setText("Disable Auto-Start" if autostart_enabled else "Enable Auto-Start")
        self._render_watchdog_badges()

    def start_watchdog(self):
        self.append_log("Starting GoogleUnlimited background watchdog...")
        subprocess.Popen([str(SH_SCRIPT), "watch"], cwd=str(SCRIPT_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        QTimer.singleShot(900, self.check_watchdog_status)

    def stop_watchdog(self):
        self.append_log("Stopping GoogleUnlimited watchdog instances...")
        subprocess.run([str(SH_SCRIPT), "stop"], cwd=str(SCRIPT_DIR), capture_output=True, timeout=10)
        self.check_watchdog_status()

    def restart_watchdog(self):
        self.stop_watchdog()
        self._watch_dirs_dirty = False
        self.banner_watch_restart.setVisible(False)
        self.start_watchdog()
        self.status_bar.showMessage("Watcher restarted with updated watch_dirs.txt", 4000)

    def toggle_systemd_autostart(self):
        action = "disable" if getattr(self, "_autostart_enabled", False) else "enable"
        self.append_log(f"Running google-unlimited.sh {action}...")
        try:
            res = subprocess.run([str(SH_SCRIPT), action], cwd=str(SCRIPT_DIR), capture_output=True, text=True, timeout=15)
            out = (res.stdout or res.stderr or "").strip()
            if out:
                self.append_log(out)
            self.check_watchdog_status()
            if res.returncode != 0:
                QMessageBox.warning(self, "Auto-Start Update", out or f"Failed to {action} service.")
        except Exception as exc:
            QMessageBox.warning(self, "Auto-Start Update", str(exc))

    def flush_retries(self):
        if not DB_FILE.exists():
            return
        try:
            conn = sqlite3.connect(str(DB_FILE))
            c = conn.cursor()
            c.execute("UPDATE retry_queue SET attempts = 0;")
            affected = c.rowcount
            conn.commit()
            conn.close()
            self.append_log(f"Reset retry attempts for {affected} queued item(s).")
            self.status_bar.showMessage(f"Reset retry attempts for {affected} item(s).", 4000)
            self.refresh_database_ledger()
        except Exception as e:
            self.append_log(f"[ERROR] Database error: {e}")

    def run_retry_queue_now(self):
        if not DB_FILE.exists():
            QMessageBox.information(self, "Retry Queue Empty", "No database found yet.")
            return
        try:
            conn = sqlite3.connect(str(DB_FILE))
            rows = [r[0] for r in conn.execute("SELECT path FROM retry_queue ORDER BY last_attempt ASC;").fetchall()]
            conn.close()
        except Exception as exc:
            QMessageBox.warning(self, "Database Error", str(exc))
            return

        existing_paths = [p for p in rows if p and Path(p).exists()]
        if not existing_paths:
            QMessageBox.information(self, "Retry Queue Empty", "There are no existing local files waiting in retry_queue.")
            return

        self.list_sources.clear()
        self.add_source_paths(existing_paths, save=False)
        self.rb_smart_bulk.setChecked(True)
        self.switch_page(0)
        self.start_upload(dry_run=False)

    def load_watch_dirs(self):
        t = THEMES[self.theme_name]
        self.table_dirs.setRowCount(0)
        dirs = []
        if WATCH_DIRS_FILE.exists():
            for line in WATCH_DIRS_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    dirs.append(line)
        else:
            dirs = [str(Path.home() / "Pictures"), str(Path.home() / "Downloads")]

        for d in dirs:
            r = self.table_dirs.rowCount()
            self.table_dirs.insertRow(r)
            self.table_dirs.setItem(r, 0, QTableWidgetItem(d))
            expanded = Path(os.path.expandvars(os.path.expanduser(d)))
            exists = expanded.exists()
            status_item = QTableWidgetItem("Accessible" if exists else "Missing")
            status_item.setForeground(QColor(t["success_text"] if exists else t["danger_text"]))
            self.table_dirs.setItem(r, 1, status_item)

    def add_watch_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, "Select Directory to Monitor", str(Path.home()))
        if chosen:
            r = self.table_dirs.rowCount()
            self.table_dirs.insertRow(r)
            self.table_dirs.setItem(r, 0, QTableWidgetItem(chosen))
            st = QTableWidgetItem("Accessible")
            st.setForeground(QColor(THEMES[self.theme_name]["success_text"]))
            self.table_dirs.setItem(r, 1, st)
            self.save_watch_dirs()

    def remove_watch_dir(self):
        row = self.table_dirs.currentRow()
        if row >= 0:
            self.table_dirs.removeRow(row)
            self.save_watch_dirs()

    def save_watch_dirs(self):
        lines = []
        for r in range(self.table_dirs.rowCount()):
            item = self.table_dirs.item(r, 0)
            if item and item.text().strip():
                lines.append(item.text().strip())
        WATCH_DIRS_FILE.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        self.status_bar.showMessage("Saved watch_dirs.txt", 3000)
        if self._watcher_active:
            self._watch_dirs_dirty = True
            self.banner_watch_restart.setVisible(True)

    # =========================================================================
    # Database Ledger (gphotos.db)
    # =========================================================================

    def refresh_database_ledger(self):
        if not DB_FILE.exists():
            return
        try:
            conn = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)
            c = conn.cursor()

            total_uploads, total_size = c.execute(
                "SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM uploads;"
            ).fetchone()
            pending_retries = c.execute("SELECT COUNT(*) FROM retry_queue;").fetchone()[0]

            rows = c.execute(
                "SELECT file_name, file_size, content_hash, uploaded_at, path "
                "FROM uploads ORDER BY uploaded_at DESC LIMIT 500;"
            ).fetchall()
            retry_rows = c.execute(
                "SELECT path, attempts, last_attempt FROM retry_queue ORDER BY last_attempt DESC LIMIT 500;"
            ).fetchall()
            conn.close()

            self.tile_db_uploads.set_value(f"{total_uploads:,}")
            self.tile_db_size.set_value(fmt_bytes(int(total_size or 0)))
            self.tile_db_retries.set_value(f"{pending_retries:,}")
            self.lbl_retry_summary.setText(f"Retry queue: {pending_retries} pending file(s)")
            self.btn_run_retry_now.setEnabled(pending_retries > 0)

            self.table_ledger.setRowCount(0)
            for fname, fsize, chash, up_at, fpath in rows:
                r = self.table_ledger.rowCount()
                self.table_ledger.insertRow(r)
                self.table_ledger.setItem(r, 0, QTableWidgetItem(str(fname or os.path.basename(fpath or ""))))
                self.table_ledger.setItem(r, 1, QTableWidgetItem(fmt_bytes(int(fsize)) if fsize else "--"))
                self.table_ledger.setItem(r, 2, QTableWidgetItem(str(chash or "")[:20]))
                self.table_ledger.setItem(r, 3, QTableWidgetItem(str(up_at or "")))
                self.table_ledger.setItem(r, 4, QTableWidgetItem(str(fpath or "")))

            self.table_retries.setRowCount(0)
            for rpath, attempts, last_att in retry_rows:
                r = self.table_retries.rowCount()
                self.table_retries.insertRow(r)
                self.table_retries.setItem(r, 0, QTableWidgetItem(str(rpath or "")))
                self.table_retries.setItem(r, 1, QTableWidgetItem(str(attempts or 0)))
                self.table_retries.setItem(r, 2, QTableWidgetItem(str(last_att or "--")))

            self.filter_ledger(self.txt_db_filter.text())
        except Exception as e:
            self.append_log(f"[ERROR] Could not query gphotos.db: {e}")

    def filter_ledger(self, text: str):
        needle = text.lower().strip()
        for r in range(self.table_ledger.rowCount()):
            fname = self.table_ledger.item(r, 0).text().lower()
            fpath = self.table_ledger.item(r, 4).text().lower()
            self.table_ledger.setRowHidden(r, bool(needle) and needle not in fname and needle not in fpath)
        for r in range(self.table_retries.rowCount()):
            rpath = self.table_retries.item(r, 0).text().lower()
            self.table_retries.setRowHidden(r, bool(needle) and needle not in rpath)

    # =========================================================================
    # Upload Execution & Live Progress
    # =========================================================================

    def _collect_source_paths(self) -> list:
        paths = []
        for i in range(self.list_sources.count()):
            p = self.list_sources.item(i).text().strip()
            if p:
                paths.append(p)
        typed = self.txt_add_path.text().strip()
        if typed and not paths:
            paths.append(str(Path(typed).expanduser()))
        return paths

    def start_upload(self, dry_run: bool = False):
        if self.upload_worker and self.upload_worker.isRunning():
            return

        source_paths = self._collect_source_paths()
        if not source_paths:
            QMessageBox.warning(self, "No Sources Selected", "Please add at least one folder or file to upload.")
            return

        missing = [p for p in source_paths if not Path(p).exists()]
        if missing:
            QMessageBox.warning(
                self, "Invalid Path(s)", "The following path(s) do not exist:\n\n" + "\n".join(missing[:10])
            )
            return

        account = self.cb_account.currentText().strip()
        if not account and not dry_run:
            QMessageBox.warning(self, "No Account Selected", "Please add or select a Google account first.")
            return

        if self.chk_delete.isChecked() and not dry_run:
            ans = QMessageBox.warning(
                self,
                "Confirm Local File Deletion",
                "You have enabled --delete.\n\nLocal files will be PERMANENTLY DELETED after successful upload.\n\nContinue?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return

        self.save_preferences()
        self.clear_activity_table()
        self._last_run_was_dry = dry_run
        self._last_done_summary = {}

        self.prog_bar.setRange(0, 0)
        self.lbl_progress_count.setText("Scanning...")
        self.lbl_progress_bytes.setText("0 B / 0 B")
        self.lbl_phase_banner.setText("Scanning source path(s)...")
        self._set_phase_banner_style("running")
        self.tile_uploaded.set_value("0")
        self.tile_skipped.set_value("0")
        self.tile_failed.set_value("0")
        self.tile_speed.set_value("--")

        self.btn_start_upload.setEnabled(False)
        self.btn_dry_run.setEnabled(False)
        self.btn_cancel_upload.setEnabled(True)
        self.status_bar.showMessage("Dry run scan in progress..." if dry_run else "Upload in progress...")

        album = "AUTO" if self.chk_auto_album.isChecked() else self.txt_album.text().strip()
        exclude = self.txt_exclude.text().strip()
        proxy = self.txt_proxy.text().strip()
        log_level = self.cb_log_level.currentText()

        if self.rb_smart_bulk.isChecked():
            cmd = [
                sys.executable, "-u", str(BULK_UPLOAD_SCRIPT),
                "--gui-events",
                "--config", str(CONFIG_FILE),
                "--large-threads", str(self.spin_large_threads.value()),
                "--small-threads", str(self.spin_small_threads.value()),
                "--retry-threads", str(self.spin_retry_threads.value()),
                "--size-mb", str(self.spin_size_mb.value()),
                "--large-batch", str(self.spin_large_batch.value()),
                "--small-batch", str(self.spin_small_batch.value()),
                "--max-retries", str(self.spin_max_retries.value()),
                "--cooldown", str(self.spin_cooldown.value()),
                "--log-level", log_level,
            ]
            if account:
                cmd.extend(["--account", account])
            if not self.chk_recursive.isChecked():
                cmd.append("--no-recursive")
            if album:
                cmd.extend(["--album", album])
            if exclude:
                cmd.extend(["--exclude", exclude])
            if proxy:
                cmd.extend(["--proxy", proxy])
            if self.chk_force.isChecked():
                cmd.append("--force")
            if self.chk_delete.isChecked():
                cmd.append("--delete")
            if self.chk_date_from_name.isChecked():
                cmd.append("--date-from-filename")
            if self.chk_saver.isChecked():
                cmd.append("--saver")
            if self.chk_use_quota.isChecked():
                cmd.append("--use-quota")
            if self.chk_disable_filter.isChecked():
                cmd.append("--disable-filter")
            if self.chk_pair_live.isChecked():
                cmd.append("--pair-live-photos")
            if self.chk_upload_incomplete_live.isChecked():
                cmd.append("--upload-incomplete-live-photos")
            if self.chk_update_existing_live.isChecked():
                cmd.append("--update-existing-photos-to-live")
            if self.chk_ignore_apple_meta.isChecked():
                cmd.append("--ignore-apple-metadata")
            if dry_run:
                cmd.append("--dry-run")
            cmd.extend(source_paths)

            self.append_log(f"Executing Smart Bulk: {' '.join(cmd)}")
            self.upload_worker = BulkUploadWorker(cmd, str(SCRIPT_DIR), parent=self)
        else:
            cmd = [str(GOTOHP_BIN)]
            if CONFIG_FILE.exists():
                cmd.extend(["--config", str(CONFIG_FILE)])
            cmd.extend(["upload", "--no-tui"])
            if account:
                cmd.extend(["--account", account])
            cmd.extend(["-t", str(self.spin_direct_threads.value())])
            eff_log_level = log_level if log_level in ("debug", "info") else "info"
            cmd.extend(["--log-level", eff_log_level])
            if album:
                cmd.extend(["--album", album])
            if exclude:
                cmd.extend(["--exclude", exclude])
            if proxy:
                cmd.extend(["--proxy", proxy])
            if self.chk_recursive.isChecked():
                cmd.append("-r")
            if self.chk_force.isChecked():
                cmd.append("-f")
            if self.chk_delete.isChecked():
                cmd.append("-d")
            if self.chk_date_from_name.isChecked():
                cmd.append("--date-from-filename")
            if self.chk_saver.isChecked():
                cmd.append("--saver")
            if self.chk_use_quota.isChecked():
                cmd.append("--use-quota")
            if self.chk_disable_filter.isChecked():
                cmd.append("--disable-filter")
            if self.chk_pair_live.isChecked():
                cmd.append("--pair-live-photos")
            if self.chk_upload_incomplete_live.isChecked():
                cmd.append("--upload-incomplete-live-photos")
            if self.chk_update_existing_live.isChecked():
                cmd.append("--update-existing-photos-to-live")
            if self.chk_ignore_apple_meta.isChecked():
                cmd.append("--ignore-apple-metadata")
            cmd.extend(source_paths)

            scan_opts = {
                "recursive": self.chk_recursive.isChecked(),
                "exclude": exclude,
                "disable_filter": self.chk_disable_filter.isChecked(),
                "threads": self.spin_direct_threads.value(),
            }
            self.append_log(f"Executing Direct CLI: {' '.join(cmd)}")
            self.upload_worker = DirectUploadWorker(
                cmd, source_paths, scan_opts, str(SCRIPT_DIR), dry_run=dry_run, parent=self
            )

        self.upload_worker.event_received.connect(self.on_upload_event)
        self.upload_worker.raw_log.connect(self.on_worker_log)
        self.upload_worker.finished_code.connect(self.on_upload_finished)
        self.upload_worker.start()

    def cancel_upload(self):
        if self.upload_worker and self.upload_worker.isRunning():
            self.append_log("[WARN] User requested cancellation. Stopping upload engine...")
            self.lbl_phase_banner.setText("Stopping upload process...")
            self._set_phase_banner_style("cooldown")
            self.btn_cancel_upload.setEnabled(False)
            self.upload_worker.stop()

    def on_worker_log(self, level: str, text: str):
        if level == "cli" and not self.chk_show_raw_cli.isChecked():
            return
        self.append_log(text)

    def on_upload_event(self, ev: dict):
        ev_type = ev.get("type", "")

        if ev_type == "plan":
            total = int(ev.get("total", 0))
            total_bytes = int(ev.get("total_bytes", 0))
            large_c = int(ev.get("large_count", 0))
            small_c = int(ev.get("small_count", 0))
            log_file = ev.get("log_file", "")
            is_dry = bool(ev.get("dry_run", False))

            if log_file:
                self.current_log_file = log_file
                self.lbl_log_file.setText(f"Log file: {log_file}")
                self.btn_copy_log_path.setEnabled(True)

            if total > 0:
                self.prog_bar.setRange(0, total)
                self.prog_bar.setValue(0)
            else:
                self.prog_bar.setRange(0, 1)
                self.prog_bar.setValue(1)

            self.lbl_progress_count.setText(f"0 / {total:,} files (0%)")
            self.lbl_progress_bytes.setText(f"0 B / {fmt_bytes(total_bytes)}")

            if is_dry:
                self.lbl_phase_banner.setText(
                    f"Dry Run Scan: {total:,} files ({fmt_bytes(total_bytes)}) — Large: {large_c:,}, Small: {small_c:,}"
                )
                self._set_phase_banner_style("success")
                self.append_log(
                    f"[DRY RUN] Total: {total} files ({fmt_bytes(total_bytes)}) | Large: {large_c} | Small: {small_c}"
                )
            elif total == 0:
                self.lbl_phase_banner.setText("No matching media files found in the selected source path(s).")
                self._set_phase_banner_style("idle")
            else:
                self.lbl_phase_banner.setText(
                    f"Plan ready: {total:,} files ({fmt_bytes(total_bytes)}) — Starting upload..."
                )
                self._set_phase_banner_style("running")

        elif ev_type == "phase":
            phase = ev.get("phase", "")
            p_tot = ev.get("phase_total", 0)
            thr = ev.get("threads", 1)
            batches = ev.get("batches", 1)
            self.lbl_phase_banner.setText(f"Phase: {phase} — {p_tot:,} files, {thr} thread(s), {batches} batch(es)")
            self._set_phase_banner_style("running")

        elif ev_type == "batch_start":
            phase = ev.get("phase", "")
            thr = ev.get("threads", 1)
            self.lbl_phase_banner.setText(f"Running: {phase} ({thr} threads)")
            self._set_phase_banner_style("running")
            for f_item in ev.get("files", []):
                self._upsert_activity_row(
                    f_item.get("path", ""),
                    int(f_item.get("size", 0)),
                    "uploading",
                    f"Active ({phase})",
                )

        elif ev_type == "file":
            self._upsert_activity_row(
                ev.get("path", ""),
                int(ev.get("size", 0)),
                ev.get("status", "success"),
                ev.get("error", ""),
            )
            self._update_progress_widgets(ev)

        elif ev_type == "progress":
            self._update_progress_widgets(ev)

        elif ev_type == "cooldown":
            rnd = ev.get("round", 1)
            max_r = ev.get("max_rounds", 1)
            fc = ev.get("failed_count", 0)
            sec = ev.get("seconds_left", 0)
            self.lbl_phase_banner.setText(
                f"Cooldown before Retry {rnd}/{max_r}: {fc} failed file(s) — resuming in {sec}s"
            )
            self._set_phase_banner_style("cooldown")
            self.status_bar.showMessage(f"Retry {rnd}/{max_r} cooldown: {sec}s remaining...")

        elif ev_type == "done":
            self._last_done_summary = ev
            total = int(ev.get("total", 0))
            succ = int(ev.get("succeeded", 0))
            skip = int(ev.get("skipped", 0))
            fail = int(ev.get("failed", 0))
            elapsed = float(ev.get("elapsed_sec", 0.0))
            cancelled = bool(ev.get("cancelled", False))
            is_dry = bool(ev.get("dry_run", False))

            if is_dry:
                return

            done = succ + skip
            pct = int((done / total) * 100) if total > 0 else 100
            if total > 0:
                self.prog_bar.setRange(0, total)
                self.prog_bar.setValue(min(done, total))
            self.lbl_progress_count.setText(f"{done:,} / {total:,} files ({pct}%)")
            self.tile_uploaded.set_value(f"{succ:,}")
            self.tile_skipped.set_value(f"{skip:,}")
            self.tile_failed.set_value(f"{fail:,}")

            if cancelled:
                self.lbl_phase_banner.setText(
                    f"Cancelled after {elapsed:.1f}s — Done: {done:,}/{total:,}, Failed: {fail:,}"
                )
                self._set_phase_banner_style("cooldown")
            elif fail > 0:
                self.lbl_phase_banner.setText(
                    f"Finished with {fail:,} failure(s) in {elapsed:.1f}s — Uploaded: {succ:,}, Skipped: {skip:,}"
                )
                self._set_phase_banner_style("error")
            else:
                self.lbl_phase_banner.setText(
                    f"Completed in {elapsed:.1f}s — Uploaded: {succ:,}, Skipped: {skip:,}, Failed: 0"
                )
                self._set_phase_banner_style("success")

    def _update_progress_widgets(self, ev: dict):
        done = int(ev.get("done", 0))
        succ = int(ev.get("succeeded", 0))
        skip = int(ev.get("skipped", 0))
        fail = int(ev.get("failed", 0))
        total = int(ev.get("total", 0))
        done_b = int(ev.get("done_bytes", 0))
        total_b = int(ev.get("total_bytes", 0))
        speed = float(ev.get("speed_mbps", 0.0))
        eta = int(ev.get("eta_sec", 0))
        phase = ev.get("phase", "")

        pct = int((done / total) * 100) if total > 0 else 0
        if total > 0:
            self.prog_bar.setRange(0, total)
            self.prog_bar.setValue(min(done, total))

        self.lbl_progress_count.setText(f"{done:,} / {total:,} files ({pct}%)")
        if total_b > 0:
            self.lbl_progress_bytes.setText(f"{fmt_bytes(done_b)} / {fmt_bytes(total_b)}")

        self.tile_uploaded.set_value(f"{succ:,}")
        self.tile_skipped.set_value(f"{skip:,}")
        self.tile_failed.set_value(f"{fail:,}")

        speed_str = f"{speed:.1f} MB/s" if speed > 0 else "--"
        eta_str = fmt_eta(eta) if eta > 0 else "--"
        self.tile_speed.set_value(f"{speed_str} · {eta_str}" if speed > 0 else "--")
        self.status_bar.showMessage(f"{phase} — {done:,}/{total:,} ({pct}%) | {speed_str} | ETA {eta_str}")

    def _upsert_activity_row(self, fpath: str, size_bytes: int, status: str, detail: str = ""):
        if not fpath:
            return
        t = THEMES[self.theme_name]
        fname = os.path.basename(fpath) or fpath

        status_meta = {
            "uploading": ("Uploading", t["info_text"]),
            "success": ("Uploaded", t["success_text"]),
            "skipped": ("Skipped", t["text_muted"]),
            "error": ("Failed", t["danger_text"]),
        }
        badge_text, color_hex = status_meta.get(status, (status, t["text_primary"]))

        if fpath in self._activity_rows:
            row = self._activity_rows[fpath]
        else:
            if self.table_activity.rowCount() >= MAX_ACTIVITY_ROWS:
                for idx in range(self.table_activity.rowCount()):
                    item0 = self.table_activity.item(idx, 0)
                    old_path = item0.data(Qt.UserRole) if item0 else ""
                    if self._activity_status.get(old_path) != "error":
                        self.table_activity.removeRow(idx)
                        self._activity_rows.pop(old_path, None)
                        self._activity_status.pop(old_path, None)
                        self._activity_rows = {
                            self.table_activity.item(r, 0).data(Qt.UserRole): r
                            for r in range(self.table_activity.rowCount())
                            if self.table_activity.item(r, 0) is not None
                        }
                        break

            row = self.table_activity.rowCount()
            self.table_activity.insertRow(row)
            self._activity_rows[fpath] = row
            item_name = QTableWidgetItem(fname)
            item_name.setToolTip(fpath)
            item_name.setData(Qt.UserRole, fpath)
            self.table_activity.setItem(row, 0, item_name)
            self.table_activity.setItem(row, 1, QTableWidgetItem(fmt_bytes(size_bytes) if size_bytes > 0 else "--"))

        self._activity_status[fpath] = status
        if size_bytes > 0:
            self.table_activity.setItem(row, 1, QTableWidgetItem(fmt_bytes(size_bytes)))

        item_status = QTableWidgetItem(badge_text)
        item_status.setForeground(QColor(color_hex))
        self.table_activity.setItem(row, 2, item_status)

        item_det = QTableWidgetItem(detail or ("OK" if status in ("success", "skipped") else ""))
        if detail:
            item_det.setToolTip(detail)
        if status == "error":
            item_det.setForeground(QColor(t["danger_text"]))
        self.table_activity.setItem(row, 3, item_det)

        self._apply_row_visibility(row, status)

    def _apply_row_visibility(self, row: int, status: str):
        flt = self.cb_activity_filter.currentText()
        show = (
            flt == "All"
            or (flt == "Failed Only" and status == "error")
            or (flt == "Uploading" and status == "uploading")
            or (flt == "Uploaded" and status == "success")
            or (flt == "Skipped" and status == "skipped")
        )
        self.table_activity.setRowHidden(row, not show)

    def apply_activity_filter(self, _text: str = ""):
        for r in range(self.table_activity.rowCount()):
            item0 = self.table_activity.item(r, 0)
            fpath = item0.data(Qt.UserRole) if item0 else ""
            st = self._activity_status.get(fpath, "")
            self._apply_row_visibility(r, st)

    def clear_activity_table(self):
        self.table_activity.setRowCount(0)
        self._activity_rows.clear()
        self._activity_status.clear()

    def on_upload_finished(self, exit_code: int):
        self.btn_start_upload.setEnabled(True)
        self.btn_dry_run.setEnabled(True)
        self.btn_cancel_upload.setEnabled(False)
        if self.prog_bar.maximum() == 0:
            self.prog_bar.setRange(0, 100)
            self.prog_bar.setValue(100 if exit_code == 0 else 0)

        if exit_code == 0:
            self.status_bar.showMessage("Completed successfully.", 5000)
            self.append_log("[SUCCESS] Run completed.")
        elif exit_code == 130:
            self.status_bar.showMessage("Upload cancelled.", 5000)
            self.append_log("[INFO] Upload cancelled by user.")
        else:
            self.status_bar.showMessage(f"Finished with exit code {exit_code}.", 5000)
            self.append_log(f"[INFO] Process exited with code {exit_code}.")

        if self.chk_desktop_notify.isChecked() and not self._last_run_was_dry and exit_code != 130:
            s = self._last_done_summary
            succ = int(s.get("succeeded", 0))
            skip = int(s.get("skipped", 0))
            fail = int(s.get("failed", 0))
            if fail > 0 or exit_code != 0:
                send_desktop_notification(
                    "GoogleUnlimited — Upload Finished with Errors",
                    f"Uploaded: {succ:,} · Skipped: {skip:,} · Failed: {fail:,}",
                    urgency="normal",
                )
            else:
                send_desktop_notification(
                    "GoogleUnlimited — Upload Complete",
                    f"Uploaded: {succ:,} · Skipped: {skip:,} · Failed: 0",
                    urgency="low",
                )

        self.refresh_database_ledger()

    def copy_log_path(self):
        if self.current_log_file:
            QApplication.clipboard().setText(self.current_log_file)
            self.status_bar.showMessage(f"Copied log path: {self.current_log_file}", 3000)

    def append_log(self, text: str):
        self.txt_raw_log.appendPlainText(text)
        if self.chk_auto_scroll.isChecked():
            sb = self.txt_raw_log.verticalScrollBar()
            sb.setValue(sb.maximum())

    def closeEvent(self, event):
        self.save_preferences()
        if self.upload_worker and self.upload_worker.isRunning():
            ans = QMessageBox.question(
                self,
                "Upload In Progress",
                "An upload is currently running. Stop it and exit?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                event.ignore()
                return
            self.upload_worker.stop()
            self.upload_worker.wait(3000)
        super().closeEvent(event)


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("GoogleUnlimited")
    app.setDesktopFileName("google-unlimited")
    app.setWindowIcon(load_app_icon())
    window = EngineControllerApp()
    window.showMaximized()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
