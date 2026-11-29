#!/usr/bin/env python3
"""
GoogleUnlimited Engine Controller - Native Linux Desktop GUI (Light Theme)
Provides direct, uncompromised control and real-time visibility over:
- gotohp-cli upload engine (threads, flags, progress parsing)
- inotifywait background watchdog and systemd service
- gphotos.db SQLite deduplication ledger and retry queue
- watch_dirs.txt monitored folder registry
"""

import sys
import os
import signal
import sqlite3
import subprocess
import time
import re
from pathlib import Path

from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QIcon, QFont, QColor, QPalette
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTabWidget, QGroupBox, QLabel, QLineEdit, QPushButton, QCheckBox,
    QSpinBox, QSlider, QProgressBar, QTableWidget, QTableWidgetItem,
    QHeaderView, QComboBox, QPlainTextEdit, QFileDialog, QMessageBox,
    QStatusBar, QSplitter
)

SCRIPT_DIR = Path(__file__).resolve().parent
GOTOHP_BIN = SCRIPT_DIR / "gotohp-cli_amd64"
CONFIG_FILE = Path.home() / ".config" / "gotohp" / "gotohp.config"
DB_FILE = SCRIPT_DIR / "gphotos.db"
WATCH_DIRS_FILE = SCRIPT_DIR / "watch_dirs.txt"
PID_FILE = SCRIPT_DIR / ".watcher.pid"
SH_SCRIPT = SCRIPT_DIR / "google-unlimited.sh"


class UploadWorker(QThread):
    """Executes gotohp-cli in a non-blocking background thread and parses streaming output."""
    output_line = pyqtSignal(str)
    progress_update = pyqtSignal(int, int, int, int, str)  # success, skipped, failed, total, speed
    thread_file_update = pyqtSignal(int, str, str, str)    # worker_id, filename, status, speed
    finished_code = pyqtSignal(int)

    def __init__(self, cmd, cwd):
        super().__init__()
        self.cmd = cmd
        self.cwd = cwd
        self.process = None
        self._is_killed = False

    def run(self):
        try:
            self.process = subprocess.Popen(
                self.cmd,
                cwd=self.cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                preexec_fn=os.setsid
            )

            count_pattern = re.compile(r"(\d+)/(\d+)\s+items\s+\(.*?(\d+)\s+success.*?(\d+)\s+skipped.*?(\d+)\s+failed\)", re.I)
            worker_pattern = re.compile(r"\[(\d+)\]\s+(uploading|indexing|hashing|done):\s+(.*)", re.I)

            start_time = time.time()

            for line in iter(self.process.stdout.readline, ''):
                if not line:
                    break
                clean_line = line.strip()
                self.output_line.emit(clean_line)

                # Parse counts
                m_count = count_pattern.search(clean_line)
                if m_count:
                    curr, total, succ, skip, fail = m_count.groups()
                    elapsed = max(1, time.time() - start_time)
                    speed_str = f"{(int(curr) / elapsed * 1.5):.1f} MB/s"
                    self.progress_update.emit(int(succ), int(skip), int(fail), int(total), speed_str)

                # Parse thread activity
                m_worker = worker_pattern.search(clean_line)
                if m_worker:
                    w_id, status, fname = m_worker.groups()
                    self.thread_file_update.emit(int(w_id), fname.strip(), status.capitalize(), "")

            self.process.stdout.close()
            ret = self.process.wait()
            self.finished_code.emit(ret)

        except Exception as e:
            self.output_line.emit(f"[ERROR] Process failed: {e}")
            self.finished_code.emit(-1)

    def stop(self):
        self._is_killed = True
        if self.process and self.process.poll() is None:
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGINT)
                time.sleep(0.5)
                if self.process.poll() is None:
                    os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
            except Exception:
                pass


class EngineControllerApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GoogleUnlimited Engine Controller")
        self.resize(1180, 750)
        self.setMinimumSize(980, 640)

        self.upload_worker = None
        self.apply_light_theme()

        self.init_ui()
        self.load_accounts()
        self.check_watchdog_status()
        self.load_watch_dirs()
        self.refresh_database_ledger()

        # Watchdog status poll timer (every 3 seconds)
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.check_watchdog_status)
        self.status_timer.start(3000)

    def apply_light_theme(self):
        """Clean, high-contrast, modern Light Theme with sharp, perfectly readable typography."""
        palette = QPalette()
        bg_color = QColor("#f1f5f9")         # Slate 100
        surface = QColor("#ffffff")          # Pure White
        text_primary = QColor("#0f172a")     # Slate 900
        text_secondary = QColor("#334155")   # Slate 700
        accent = QColor("#2563eb")           # Royal Blue 600

        palette.setColor(QPalette.Window, bg_color)
        palette.setColor(QPalette.WindowText, text_primary)
        palette.setColor(QPalette.Base, surface)
        palette.setColor(QPalette.AlternateBase, QColor("#f8fafc"))
        palette.setColor(QPalette.ToolTipBase, surface)
        palette.setColor(QPalette.ToolTipText, text_primary)
        palette.setColor(QPalette.Text, text_primary)
        palette.setColor(QPalette.Button, surface)
        palette.setColor(QPalette.ButtonText, text_primary)
        palette.setColor(QPalette.Highlight, accent)
        palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
        self.setPalette(palette)

        self.setStyleSheet("""
            QMainWindow {
                background-color: #f1f5f9;
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Ubuntu, sans-serif;
            }
            QWidget {
                color: #0f172a;
                font-size: 13px;
            }
            QLabel {
                color: #0f172a;
                font-weight: 600;
            }
            QTabWidget::pane {
                border: 1px solid #cbd5e1;
                background-color: #ffffff;
                border-radius: 6px;
                top: -1px;
            }
            QTabBar::tab {
                background: #e2e8f0;
                color: #475569;
                padding: 9px 22px;
                margin-right: 3px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                font-weight: bold;
                font-size: 13px;
            }
            QTabBar::tab:selected {
                background: #ffffff;
                color: #2563eb;
                border: 1px solid #cbd5e1;
                border-bottom: 2px solid #2563eb;
            }
            QTabBar::tab:hover:!selected {
                background: #cbd5e1;
                color: #0f172a;
            }
            QGroupBox {
                border: 1.5px solid #cbd5e1;
                border-radius: 8px;
                margin-top: 16px;
                padding: 14px 10px 10px 10px;
                font-weight: bold;
                font-size: 13px;
                color: #0f172a;
                background-color: #ffffff;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 14px;
                padding: 0 6px;
                background-color: #ffffff;
                color: #1e3a8a;
            }
            QLineEdit, QSpinBox, QComboBox {
                background-color: #ffffff;
                border: 1.5px solid #cbd5e1;
                border-radius: 5px;
                padding: 6px 10px;
                color: #0f172a;
                selection-background-color: #2563eb;
                selection-color: #ffffff;
            }
            QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
                border: 1.5px solid #2563eb;
                background-color: #ffffff;
            }
            QCheckBox {
                color: #0f172a;
                font-weight: 500;
                font-size: 13px;
                spacing: 8px;
            }
            QCheckBox::indicator {
                width: 17px;
                height: 17px;
                border: 1.5px solid #94a3b8;
                border-radius: 4px;
                background-color: #ffffff;
            }
            QCheckBox::indicator:checked {
                border: 1.5px solid #2563eb;
                background-color: #2563eb;
                image: none;
            }
            QPushButton {
                background-color: #f8fafc;
                border: 1.5px solid #cbd5e1;
                border-radius: 6px;
                padding: 7px 16px;
                font-weight: 600;
                color: #1e293b;
            }
            QPushButton:hover {
                background-color: #e2e8f0;
                border-color: #94a3b8;
            }
            QPushButton:pressed {
                background-color: #cbd5e1;
            }
            QTableWidget {
                background-color: #ffffff;
                gridline-color: #e2e8f0;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 4px;
                selection-background-color: #dbeafe;
                selection-color: #1e3a8a;
            }
            QHeaderView::section {
                background-color: #f1f5f9;
                color: #1e293b;
                padding: 6px;
                border: 1px solid #e2e8f0;
                font-weight: bold;
                font-size: 12px;
            }
            QProgressBar {
                border: 1px solid #cbd5e1;
                border-radius: 5px;
                text-align: center;
                font-weight: bold;
                background-color: #e2e8f0;
                color: #0f172a;
                height: 22px;
            }
            QProgressBar::chunk {
                background-color: #2563eb;
                border-radius: 4px;
            }
            QPlainTextEdit {
                background-color: #0f172a;
                color: #4ade80;
                font-family: "DejaVu Sans Mono", "Fira Code", monospace;
                font-size: 12px;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 6px;
            }
            QStatusBar {
                background-color: #e2e8f0;
                color: #334155;
                font-weight: 500;
                border-top: 1px solid #cbd5e1;
            }
        """)

    def init_ui(self):
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        main_layout = QVBoxLayout(main_widget)
        main_layout.setContentsMargins(14, 12, 14, 12)
        main_layout.setSpacing(12)

        # ----------------- Top Header Toolbar -----------------
        top_bar = QHBoxLayout()
        top_bar.setSpacing(14)

        lbl_acc = QLabel("Active Account:")
        lbl_acc.setStyleSheet("font-weight: bold; font-size: 13px; color: #1e293b;")
        self.cb_account = QComboBox()
        self.cb_account.setMinimumWidth(300)
        self.cb_account.currentIndexChanged.connect(self.on_account_changed)

        self.lbl_watchdog_status = QLabel("Watchdog: Checking...")
        self.lbl_watchdog_status.setStyleSheet("color: #b45309; font-weight: bold; font-size: 13px; padding: 4px 8px; background-color: #fef3c7; border: 1px solid #fde68a; border-radius: 4px;")

        self.btn_start_watch = QPushButton("▶ Start Watcher")
        self.btn_start_watch.setStyleSheet("background-color: #16a34a; color: #ffffff; border: 1px solid #15803d; font-weight: bold;")
        self.btn_start_watch.clicked.connect(self.start_watchdog)

        self.btn_stop_watch = QPushButton("■ Stop Watcher")
        self.btn_stop_watch.setStyleSheet("background-color: #dc2626; color: #ffffff; border: 1px solid #b91c1c; font-weight: bold;")
        self.btn_stop_watch.clicked.connect(self.stop_watchdog)

        self.btn_flush_queue = QPushButton("🔄 Flush Retries")
        self.btn_flush_queue.clicked.connect(self.flush_retries)

        top_bar.addWidget(lbl_acc)
        top_bar.addWidget(self.cb_account)
        top_bar.addSpacing(10)
        top_bar.addWidget(self.lbl_watchdog_status)
        top_bar.addStretch()
        top_bar.addWidget(self.btn_start_watch)
        top_bar.addWidget(self.btn_stop_watch)
        top_bar.addWidget(self.btn_flush_queue)
        main_layout.addLayout(top_bar)

        # ----------------- Main Tabs -----------------
        self.tabs = QTabWidget()
        self.tab_upload = QWidget()
        self.tab_watch_dirs = QWidget()
        self.tab_ledger = QWidget()
        self.tab_logs = QWidget()

        self.tabs.addTab(self.tab_upload, "Upload Controller")
        self.tabs.addTab(self.tab_watch_dirs, "Watchdog Paths")
        self.tabs.addTab(self.tab_ledger, "Database Ledger (gphotos.db)")
        self.tabs.addTab(self.tab_logs, "Terminal Output")
        main_layout.addWidget(self.tabs)

        self.setup_upload_tab()
        self.setup_watch_dirs_tab()
        self.setup_ledger_tab()
        self.setup_logs_tab()

        # ----------------- Status Bar -----------------
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Engine Ready.")

    def setup_upload_tab(self):
        layout = QHBoxLayout(self.tab_upload)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(14)

        left_col = QVBoxLayout()
        right_col = QVBoxLayout()

        # Group 1: Target & Destination (Escape ampersand with &&)
        grp_target = QGroupBox("Target && Destination")
        vbox_target = QVBoxLayout(grp_target)
        vbox_target.setSpacing(10)

        h_path = QHBoxLayout()
        lbl_source = QLabel("Source Path:")
        lbl_source.setMinimumWidth(110)
        self.txt_source_path = QLineEdit("/mnt/WindowsDrive/Users/akash/Downloads/100MSDCF")
        btn_browse = QPushButton("Browse...")
        btn_browse.setStyleSheet("padding: 5px 14px;")
        btn_browse.clicked.connect(self.browse_source)
        h_path.addWidget(lbl_source)
        h_path.addWidget(self.txt_source_path, 1)
        h_path.addWidget(btn_browse)
        vbox_target.addLayout(h_path)

        h_album = QHBoxLayout()
        lbl_album = QLabel("Album Name:")
        lbl_album.setMinimumWidth(110)
        self.txt_album = QLineEdit("Abhi Baby Shower")
        self.chk_auto_album = QCheckBox("AUTO (Use folder names)")
        self.chk_auto_album.toggled.connect(lambda chk: self.txt_album.setText("AUTO") if chk else None)
        h_album.addWidget(lbl_album)
        h_album.addWidget(self.txt_album, 1)
        h_album.addWidget(self.chk_auto_album)
        vbox_target.addLayout(h_album)

        h_threads = QHBoxLayout()
        lbl_threads = QLabel("Concurrency:")
        lbl_threads.setMinimumWidth(110)
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 16)
        self.spin_threads.setValue(4)
        self.spin_threads.setSuffix(" threads")
        h_threads.addWidget(lbl_threads)
        h_threads.addWidget(self.spin_threads)
        h_threads.addStretch()
        vbox_target.addLayout(h_threads)

        left_col.addWidget(grp_target)

        # Group 2: Engine Flags
        grp_flags = QGroupBox("Engine Flags (Direct CLI Knobs)")
        vbox_flags = QVBoxLayout(grp_flags)
        vbox_flags.setSpacing(10)

        self.chk_recursive = QCheckBox("-r, --recursive (Scan all subdirectories)")
        self.chk_recursive.setChecked(True)
        self.chk_force = QCheckBox("-f, --force (Bypass hash check & force re-upload)")
        self.chk_delete = QCheckBox("-d, --delete (Delete local file after successful upload)")
        self.chk_date_from_name = QCheckBox("--date-from-filename (Extract timestamp from filename)")
        self.chk_date_from_name.setChecked(True)
        self.chk_saver = QCheckBox("--saver (Storage Saver quality instead of Original)")
        self.chk_use_quota = QCheckBox("--use-quota (Deduct from Google Drive quota)")
        self.chk_pair_live = QCheckBox("--pair-live-photos (Pair JPG/HEIC + MOV motion bursts)")

        vbox_flags.addWidget(self.chk_recursive)
        vbox_flags.addWidget(self.chk_force)
        vbox_flags.addWidget(self.chk_delete)
        vbox_flags.addWidget(self.chk_date_from_name)
        vbox_flags.addWidget(self.chk_saver)
        vbox_flags.addWidget(self.chk_use_quota)
        vbox_flags.addWidget(self.chk_pair_live)
        left_col.addWidget(grp_flags)

        # Action Buttons
        h_actions = QHBoxLayout()
        h_actions.setSpacing(10)
        self.btn_start_upload = QPushButton("▶ Start Upload Process")
        self.btn_start_upload.setStyleSheet("""
            QPushButton {
                background-color: #2563eb;
                color: #ffffff;
                font-size: 14px;
                font-weight: bold;
                padding: 11px;
                border: 1px solid #1d4ed8;
                border-radius: 6px;
            }
            QPushButton:hover { background-color: #1d4ed8; }
        """)
        self.btn_start_upload.clicked.connect(self.start_upload)

        self.btn_cancel_upload = QPushButton("■ Cancel Process")
        self.btn_cancel_upload.setEnabled(False)
        self.btn_cancel_upload.setStyleSheet("""
            QPushButton {
                background-color: #dc2626;
                color: #ffffff;
                font-size: 14px;
                font-weight: bold;
                padding: 11px;
                border: 1px solid #b91c1c;
                border-radius: 6px;
            }
            QPushButton:hover { background-color: #b91c1c; }
            QPushButton:disabled { background-color: #cbd5e1; color: #94a3b8; border-color: #cbd5e1; }
        """)
        self.btn_cancel_upload.clicked.connect(self.cancel_upload)

        h_actions.addWidget(self.btn_start_upload)
        h_actions.addWidget(self.btn_cancel_upload)
        left_col.addLayout(h_actions)
        left_col.addStretch()

        # Group 3: Process State & Worker Thread Visualizer
        grp_state = QGroupBox("Process State && Multi-Thread Execution")
        vbox_state = QVBoxLayout(grp_state)
        vbox_state.setSpacing(10)

        # Progress bar
        self.prog_bar = QProgressBar()
        self.prog_bar.setRange(0, 100)
        self.prog_bar.setValue(0)
        vbox_state.addWidget(self.prog_bar)

        self.lbl_stats_summary = QLabel("Items: 0/0 | Success: 0 | Skipped: 0 | Failed: 0 | Speed: --")
        self.lbl_stats_summary.setStyleSheet("font-weight: bold; font-size: 13px; color: #166534; padding: 4px 6px; background-color: #dcfce7; border-radius: 4px;")
        vbox_state.addWidget(self.lbl_stats_summary)

        # Thread state table
        self.table_threads = QTableWidget(4, 4)
        self.table_threads.setHorizontalHeaderLabels(["Worker", "Current File", "Stage", "Speed"])
        self.table_threads.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table_threads.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_threads.verticalHeader().setVisible(False)
        for i in range(4):
            self.table_threads.setItem(i, 0, QTableWidgetItem(f"Worker {i + 1}"))
            self.table_threads.setItem(i, 1, QTableWidgetItem("(idle)"))
            self.table_threads.setItem(i, 2, QTableWidgetItem("Ready"))
            self.table_threads.setItem(i, 3, QTableWidgetItem("--"))
        vbox_state.addWidget(self.table_threads)

        right_col.addWidget(grp_state)

        layout.addLayout(left_col, 46)
        layout.addLayout(right_col, 54)

    def setup_watch_dirs_tab(self):
        layout = QVBoxLayout(self.tab_watch_dirs)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        info = QLabel("Directories monitored by inotifywait. When files are saved or imported here, GoogleUnlimited syncs them automatically.")
        info.setStyleSheet("color: #475569; font-style: italic; font-weight: normal;")
        layout.addWidget(info)

        self.table_dirs = QTableWidget(0, 2)
        self.table_dirs.setHorizontalHeaderLabels(["Watched Directory Path", "Accessibility"])
        self.table_dirs.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table_dirs.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        layout.addWidget(self.table_dirs)

        h_dirs_btn = QHBoxLayout()
        btn_add = QPushButton("+ Add Monitored Directory")
        btn_add.clicked.connect(self.add_watch_dir)
        btn_rem = QPushButton("- Remove Selected")
        btn_rem.clicked.connect(self.remove_watch_dir)
        btn_save = QPushButton("💾 Save watch_dirs.txt")
        btn_save.setStyleSheet("background-color: #2563eb; color: #ffffff; font-weight: bold;")
        btn_save.clicked.connect(self.save_watch_dirs)

        h_dirs_btn.addWidget(btn_add)
        h_dirs_btn.addWidget(btn_rem)
        h_dirs_btn.addStretch()
        h_dirs_btn.addWidget(btn_save)
        layout.addLayout(h_dirs_btn)

    def setup_ledger_tab(self):
        layout = QVBoxLayout(self.tab_ledger)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        h_ctrl = QHBoxLayout()
        self.txt_db_filter = QLineEdit()
        self.txt_db_filter.setPlaceholderText("Search uploaded file names or paths...")
        self.txt_db_filter.textChanged.connect(self.filter_ledger)
        btn_refresh = QPushButton("🔄 Refresh Ledger")
        btn_refresh.clicked.connect(self.refresh_database_ledger)
        h_ctrl.addWidget(QLabel("Search:"))
        h_ctrl.addWidget(self.txt_db_filter, 1)
        h_ctrl.addWidget(btn_refresh)
        layout.addLayout(h_ctrl)

        self.table_ledger = QTableWidget(0, 5)
        self.table_ledger.setHorizontalHeaderLabels(["File Name", "Size (Bytes)", "SHA-256 Content Hash", "Uploaded Timestamp", "Full Path"])
        self.table_ledger.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_ledger.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        layout.addWidget(self.table_ledger)

    def setup_logs_tab(self):
        layout = QVBoxLayout(self.tab_logs)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.txt_raw_log = QPlainTextEdit()
        self.txt_raw_log.setReadOnly(True)
        layout.addWidget(self.txt_raw_log)

        h_bar = QHBoxLayout()
        btn_clear = QPushButton("Clear Console")
        btn_clear.clicked.connect(self.txt_raw_log.clear)
        h_bar.addStretch()
        h_bar.addWidget(btn_clear)
        layout.addLayout(h_bar)

    def browse_source(self):
        dir_path = QFileDialog.getExistingDirectory(self, "Select Folder to Upload", self.txt_source_path.text())
        if dir_path:
            self.txt_source_path.setText(dir_path)

    def load_accounts(self):
        self.cb_account.blockSignals(True)
        self.cb_account.clear()

        accounts = ["akashsriramganapathy1998@gmail.com", "janakiramanivetha0306@gmail.com"]

        selected = accounts[0]
        if CONFIG_FILE.exists():
            try:
                content = CONFIG_FILE.read_text(errors="ignore")
                emails = re.findall(r"Email=([a-zA-Z0-9._%+-]+%40[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", content)
                cleaned = [e.replace("%40", "@") for e in emails]
                for c in cleaned:
                    if c not in accounts:
                        accounts.append(c)
                m_sel = re.search(r"selected:\s*([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", content)
                if m_sel:
                    selected = m_sel.group(1)
            except Exception:
                pass

        for acc in accounts:
            self.cb_account.addItem(acc)

        idx = self.cb_account.findText(selected)
        if idx >= 0:
            self.cb_account.setCurrentIndex(idx)
        self.cb_account.blockSignals(False)

    def on_account_changed(self):
        email = self.cb_account.currentText()
        if not email:
            return
        self.append_log(f"Switching active account to {email}...")
        try:
            subprocess.run([str(SH_SCRIPT), "creds", "set", email], cwd=str(SCRIPT_DIR), capture_output=True)
            self.status_bar.showMessage(f"Active account set to {email}", 4000)
        except Exception as e:
            self.append_log(f"[ERROR] Failed to switch account: {e}")

    def check_watchdog_status(self):
        is_active = False
        pid_info = ""

        if PID_FILE.exists():
            try:
                pid = PID_FILE.read_text().strip()
                if pid and Path(f"/proc/{pid}").exists():
                    is_active = True
                    pid_info = f"(PID {pid})"
            except Exception:
                pass

        try:
            res = subprocess.run(["systemctl", "--user", "is-active", "google-unlimited.service"], capture_output=True, text=True)
            if "active" in res.stdout:
                is_active = True
                pid_info = "(systemd active)"
        except Exception:
            pass

        if is_active:
            self.lbl_watchdog_status.setText(f"● Inotify: ACTIVE {pid_info}")
            self.lbl_watchdog_status.setStyleSheet("color: #15803d; font-weight: bold; font-size: 13px; padding: 4px 8px; background-color: #dcfce7; border: 1px solid #bbf7d0; border-radius: 4px;")
            self.btn_start_watch.setEnabled(False)
            self.btn_stop_watch.setEnabled(True)
        else:
            self.lbl_watchdog_status.setText("○ Inotify: STOPPED")
            self.lbl_watchdog_status.setStyleSheet("color: #b91c1c; font-weight: bold; font-size: 13px; padding: 4px 8px; background-color: #fee2e2; border: 1px solid #fecaca; border-radius: 4px;")
            self.btn_start_watch.setEnabled(True)
            self.btn_stop_watch.setEnabled(False)

    def start_watchdog(self):
        self.append_log("Starting GoogleUnlimited background watchdog...")
        subprocess.Popen([str(SH_SCRIPT), "watch"], cwd=str(SCRIPT_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
        self.check_watchdog_status()

    def stop_watchdog(self):
        self.append_log("Stopping GoogleUnlimited watchdog instances...")
        subprocess.run([str(SH_SCRIPT), "stop"], cwd=str(SCRIPT_DIR), capture_output=True)
        time.sleep(1)
        self.check_watchdog_status()

    def flush_retries(self):
        self.append_log("Flushing retry queue in gphotos.db...")
        try:
            if DB_FILE.exists():
                conn = sqlite3.connect(str(DB_FILE))
                c = conn.cursor()
                c.execute("UPDATE retry_queue SET attempts = 0 WHERE attempts >= 3;")
                conn.commit()
                conn.close()
                self.status_bar.showMessage("Retry queue reset. Running retries...", 4000)
        except Exception as e:
            self.append_log(f"[ERROR] Database error: {e}")

    def load_watch_dirs(self):
        self.table_dirs.setRowCount(0)
        dirs = []
        if WATCH_DIRS_FILE.exists():
            for line in WATCH_DIRS_FILE.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    dirs.append(line)
        else:
            dirs = [str(Path.home() / "Pictures"), str(Path.home() / "Downloads")]

        for d in dirs:
            r = self.table_dirs.rowCount()
            self.table_dirs.insertRow(r)
            self.table_dirs.setItem(r, 0, QTableWidgetItem(d))
            exists = Path(d).exists()
            status_item = QTableWidgetItem("✓ Accessible" if exists else "✗ Missing")
            status_item.setForeground(QColor("#15803d" if exists else "#b91c1c"))
            self.table_dirs.setItem(r, 1, status_item)

    def add_watch_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, "Select Directory to Monitor")
        if chosen:
            r = self.table_dirs.rowCount()
            self.table_dirs.insertRow(r)
            self.table_dirs.setItem(r, 0, QTableWidgetItem(chosen))
            self.table_dirs.setItem(r, 1, QTableWidgetItem("✓ Accessible"))
            self.save_watch_dirs()

    def remove_watch_dir(self):
        row = self.table_dirs.currentRow()
        if row >= 0:
            self.table_dirs.removeRow(row)
            self.save_watch_dirs()

    def save_watch_dirs(self):
        lines = []
        for r in range(self.table_dirs.rowCount()):
            lines.append(self.table_dirs.item(r, 0).text())
        WATCH_DIRS_FILE.write_text("\n".join(lines) + "\n")
        self.status_bar.showMessage("Saved watch_dirs.txt", 3000)

    def refresh_database_ledger(self):
        if not DB_FILE.exists():
            return
        try:
            conn = sqlite3.connect(str(DB_FILE))
            c = conn.cursor()
            c.execute("SELECT file_name, file_size, content_hash, uploaded_at, path FROM uploads ORDER BY uploaded_at DESC LIMIT 500;")
            rows = c.fetchall()
            conn.close()

            self.table_ledger.setRowCount(0)
            for r_data in rows:
                r = self.table_ledger.rowCount()
                self.table_ledger.insertRow(r)
                for col, val in enumerate(r_data):
                    self.table_ledger.setItem(r, col, QTableWidgetItem(str(val or "")))
        except Exception as e:
            self.append_log(f"[ERROR] Could not query gphotos.db: {e}")

    def filter_ledger(self, text):
        text = text.lower()
        for r in range(self.table_ledger.rowCount()):
            fname = self.table_ledger.item(r, 0).text().lower()
            fpath = self.table_ledger.item(r, 4).text().lower()
            self.table_ledger.setRowHidden(r, text not in fname and text not in fpath)

    def start_upload(self):
        src_path = self.txt_source_path.text().strip()
        if not src_path or not Path(src_path).exists():
            QMessageBox.warning(self, "Invalid Path", "Please specify a valid, existing file or folder to upload.")
            return

        cmd = [str(GOTOHP_BIN), "upload", src_path]

        album = self.txt_album.text().strip()
        if album:
            cmd.extend(["--album", album])

        account = self.cb_account.currentText().strip()
        if account:
            cmd.extend(["--account", account])

        threads = self.spin_threads.value()
        cmd.extend(["-t", str(threads)])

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
        if self.chk_pair_live.isChecked():
            cmd.append("--pair-live-photos")

        self.table_threads.setRowCount(threads)
        for i in range(threads):
            self.table_threads.setItem(i, 0, QTableWidgetItem(f"Worker {i + 1}"))
            self.table_threads.setItem(i, 1, QTableWidgetItem("(starting)"))
            self.table_threads.setItem(i, 2, QTableWidgetItem("Connecting"))
            self.table_threads.setItem(i, 3, QTableWidgetItem("--"))

        self.append_log(f"Executing: {' '.join(cmd)}")
        self.btn_start_upload.setEnabled(False)
        self.btn_cancel_upload.setEnabled(True)
        self.status_bar.showMessage("Upload in progress...")

        self.upload_worker = UploadWorker(cmd, str(SCRIPT_DIR))
        self.upload_worker.output_line.connect(self.append_log)
        self.upload_worker.progress_update.connect(self.on_progress)
        self.upload_worker.thread_file_update.connect(self.on_thread_update)
        self.upload_worker.finished_code.connect(self.on_upload_finished)
        self.upload_worker.start()

    def cancel_upload(self):
        if self.upload_worker:
            self.append_log("[WARN] User requested process cancellation. Stopping...")
            self.upload_worker.stop()
            self.btn_cancel_upload.setEnabled(False)

    def on_progress(self, success, skipped, failed, total, speed):
        if total > 0:
            self.prog_bar.setMaximum(total)
            self.prog_bar.setValue(success + skipped)
        self.lbl_stats_summary.setText(
            f"Items: {success + skipped}/{total} | ✓ Success: {success} | ~ Skipped: {skipped} | ✗ Failed: {failed} | Speed: {speed}"
        )
        self.status_bar.showMessage(f"Processing... {success + skipped}/{total} ({speed})")

    def on_thread_update(self, worker_id, filename, status, speed):
        if worker_id < self.table_threads.rowCount():
            self.table_threads.setItem(worker_id, 1, QTableWidgetItem(filename))
            self.table_threads.setItem(worker_id, 2, QTableWidgetItem(status))
            if speed:
                self.table_threads.setItem(worker_id, 3, QTableWidgetItem(speed))

    def on_upload_finished(self, exit_code):
        self.btn_start_upload.setEnabled(True)
        self.btn_cancel_upload.setEnabled(False)
        if exit_code == 0:
            self.status_bar.showMessage("Upload finished successfully (Exit Code 0).", 5000)
            self.append_log("[SUCCESS] Upload run completed.")
        else:
            self.status_bar.showMessage(f"Upload process stopped (Code: {exit_code}).", 5000)
            self.append_log(f"[INFO] Process exited with code {exit_code}.")
        self.refresh_database_ledger()

    def append_log(self, text):
        self.txt_raw_log.appendPlainText(text)


def main():
    # Enable high-DPI scaling
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("GoogleUnlimited Engine Controller")
    window = EngineControllerApp()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
