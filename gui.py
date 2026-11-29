#!/usr/bin/env python3
"""
GoogleUnlimited Engine Controller - Native Linux Desktop GUI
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
        self.resize(1100, 720)
        self.setMinimumSize(950, 620)

        self.upload_worker = None
        self.apply_dark_theme()

        self.init_ui()
        self.load_accounts()
        self.check_watchdog_status()
        self.load_watch_dirs()
        self.refresh_database_ledger()

        # Watchdog status poll timer (every 3 seconds)
        self.status_timer = QTimer(self)
        self.status_timer.timeout.connect(self.check_watchdog_status)
        self.status_timer.start(3000)

    def apply_dark_theme(self):
        palette = QPalette()
        dark_bg = QColor(30, 32, 38)
        dark_surface = QColor(40, 44, 52)
        accent = QColor(38, 166, 154)
        text_color = QColor(220, 223, 228)

        palette.setColor(QPalette.Window, dark_bg)
        palette.setColor(QPalette.WindowText, text_color)
        palette.setColor(QPalette.Base, dark_surface)
        palette.setColor(QPalette.AlternateBase, dark_bg)
        palette.setColor(QPalette.ToolTipBase, dark_surface)
        palette.setColor(QPalette.ToolTipText, text_color)
        palette.setColor(QPalette.Text, text_color)
        palette.setColor(QPalette.Button, dark_surface)
        palette.setColor(QPalette.ButtonText, text_color)
        palette.setColor(QPalette.Highlight, accent)
        palette.setColor(QPalette.HighlightedText, Qt.black)
        self.setPalette(palette)

        self.setStyleSheet("""
            QMainWindow { background-color: #1e2026; }
            QTabWidget::pane { border: 1px solid #3a3f4b; background-color: #21252b; border-radius: 4px; }
            QTabBar::tab { background: #282c34; color: #abb2bf; padding: 8px 18px; margin-right: 2px; border-top-left-radius: 4px; border-top-right-radius: 4px; font-weight: bold; }
            QTabBar::tab:selected { background: #21252b; color: #26a69a; border-bottom: 2px solid #26a69a; }
            QGroupBox { border: 1px solid #3a3f4b; border-radius: 6px; margin-top: 14px; padding-top: 10px; font-weight: bold; color: #abb2bf; }
            QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 0 4px; }
            QLineEdit, QSpinBox, QComboBox { background-color: #282c34; border: 1px solid #3e4451; border-radius: 4px; padding: 5px; color: #dcdfe4; }
            QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border: 1px solid #26a69a; }
            QPushButton { background-color: #3a3f4b; border: 1px solid #4b5263; border-radius: 4px; padding: 6px 14px; font-weight: bold; color: #dcdfe4; }
            QPushButton:hover { background-color: #4b5263; }
            QPushButton:pressed { background-color: #26a69a; color: #1e2026; }
            QTableWidget { background-color: #21252b; gridline-color: #333842; color: #dcdfe4; border: 1px solid #3a3f4b; }
            QHeaderView::section { background-color: #282c34; color: #98c379; padding: 4px; border: 1px solid #3a3f4b; font-weight: bold; }
            QProgressBar { border: 1px solid #3a3f4b; border-radius: 4px; text-align: center; font-weight: bold; background-color: #282c34; color: #ffffff; }
            QProgressBar::chunk { background-color: #26a69a; border-radius: 3px; }
            QPlainTextEdit { background-color: #181a1f; color: #98c379; font-family: monospace; border: 1px solid #3a3f4b; }
        """)

    def init_ui(self):
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        main_layout = QVBoxLayout(main_widget)
        main_layout.setContentsMargins(12, 10, 12, 10)
        main_layout.setSpacing(10)

        # ----------------- Top Header Toolbar -----------------
        top_bar = QHBoxLayout()
        top_bar.setSpacing(12)

        lbl_acc = QLabel("Account:")
        lbl_acc.setStyleSheet("font-weight: bold; color: #abb2bf;")
        self.cb_account = QComboBox()
        self.cb_account.setMinimumWidth(280)
        self.cb_account.currentIndexChanged.connect(self.on_account_changed)

        self.lbl_watchdog_status = QLabel("Watchdog: Checking...")
        self.lbl_watchdog_status.setStyleSheet("color: #e5c07b; font-weight: bold;")

        self.btn_start_watch = QPushButton("▶ Start Watcher")
        self.btn_start_watch.setStyleSheet("background-color: #2d5a3f; color: #98c379; border: 1px solid #38704e;")
        self.btn_start_watch.clicked.connect(self.start_watchdog)

        self.btn_stop_watch = QPushButton("■ Stop Watcher")
        self.btn_stop_watch.setStyleSheet("background-color: #5a2d2d; color: #e06c75; border: 1px solid #703838;")
        self.btn_stop_watch.clicked.connect(self.stop_watchdog)

        self.btn_flush_queue = QPushButton("🔄 Flush Retries")
        self.btn_flush_queue.clicked.connect(self.flush_retries)

        top_bar.addWidget(lbl_acc)
        top_bar.addWidget(self.cb_account)
        top_bar.addSpacing(15)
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
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(12)

        left_col = QVBoxLayout()
        right_col = QVBoxLayout()

        # Group 1: Target & Destination
        grp_target = QGroupBox("Target & Destination")
        vbox_target = QVBoxLayout(grp_target)

        h_path = QHBoxLayout()
        self.txt_source_path = QLineEdit("/mnt/WindowsDrive/Users/akash/Downloads/100MSDCF")
        btn_browse = QPushButton("Browse...")
        btn_browse.clicked.connect(self.browse_source)
        h_path.addWidget(QLabel("Source Path:"))
        h_path.addWidget(self.txt_source_path, 1)
        h_path.addWidget(btn_browse)
        vbox_target.addLayout(h_path)

        h_album = QHBoxLayout()
        self.txt_album = QLineEdit("Abhi Baby Shower")
        self.chk_auto_album = QCheckBox("AUTO (Use folder names)")
        self.chk_auto_album.toggled.connect(lambda chk: self.txt_album.setText("AUTO") if chk else None)
        h_album.addWidget(QLabel("Album Name:"))
        h_album.addWidget(self.txt_album, 1)
        h_album.addWidget(self.chk_auto_album)
        vbox_target.addLayout(h_album)

        h_threads = QHBoxLayout()
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 16)
        self.spin_threads.setValue(4)
        h_threads.addWidget(QLabel("Thread Concurrency:"))
        h_threads.addWidget(self.spin_threads)
        h_threads.addStretch()
        vbox_target.addLayout(h_threads)

        left_col.addWidget(grp_target)

        # Group 2: Engine Flags
        grp_flags = QGroupBox("Engine Flags (Direct CLI Knobs)")
        vbox_flags = QVBoxLayout(grp_flags)
        vbox_flags.setSpacing(8)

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
        self.btn_start_upload = QPushButton("▶ Start Upload Process")
        self.btn_start_upload.setStyleSheet("background-color: #26a69a; color: #121417; font-size: 13px; font-weight: bold; padding: 10px;")
        self.btn_start_upload.clicked.connect(self.start_upload)

        self.btn_cancel_upload = QPushButton("■ Cancel Process")
        self.btn_cancel_upload.setEnabled(False)
        self.btn_cancel_upload.setStyleSheet("background-color: #5a2d2d; color: #e06c75; font-size: 13px; padding: 10px;")
        self.btn_cancel_upload.clicked.connect(self.cancel_upload)

        h_actions.addWidget(self.btn_start_upload)
        h_actions.addWidget(self.btn_cancel_upload)
        left_col.addLayout(h_actions)
        left_col.addStretch()

        # Group 3: Process State & Worker Thread Visualizer
        grp_state = QGroupBox("Process State & Multi-Thread Execution")
        vbox_state = QVBoxLayout(grp_state)

        # Progress bar
        self.prog_bar = QProgressBar()
        self.prog_bar.setRange(0, 100)
        self.prog_bar.setValue(0)
        vbox_state.addWidget(self.prog_bar)

        self.lbl_stats_summary = QLabel("Items: 0/0 | Success: 0 | Skipped: 0 | Failed: 0 | Speed: --")
        self.lbl_stats_summary.setStyleSheet("font-weight: bold; color: #98c379;")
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

        layout.addLayout(left_col, 45)
        layout.addLayout(right_col, 55)

    def setup_watch_dirs_tab(self):
        layout = QVBoxLayout(self.tab_watch_dirs)
        layout.setContentsMargins(12, 12, 12, 12)

        info = QLabel("Directories monitored by inotifywait. When files are saved or imported here, GoogleUnlimited syncs them automatically.")
        info.setStyleSheet("color: #abb2bf; font-style: italic;")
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
        btn_save.clicked.connect(self.save_watch_dirs)

        h_dirs_btn.addWidget(btn_add)
        h_dirs_btn.addWidget(btn_rem)
        h_dirs_btn.addStretch()
        h_dirs_btn.addWidget(btn_save)
        layout.addLayout(h_dirs_btn)

    def setup_ledger_tab(self):
        layout = QVBoxLayout(self.tab_ledger)
        layout.setContentsMargins(12, 12, 12, 12)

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
        layout.setContentsMargins(10, 10, 10, 10)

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
            self.lbl_watchdog_status.setStyleSheet("color: #98c379; font-weight: bold;")
            self.btn_start_watch.setEnabled(False)
            self.btn_stop_watch.setEnabled(True)
        else:
            self.lbl_watchdog_status.setText("○ Inotify: STOPPED")
            self.lbl_watchdog_status.setStyleSheet("color: #e06c75; font-weight: bold;")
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
            status_item.setForeground(QColor("#98c379" if exists else "#e06c75"))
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
    app = QApplication(sys.argv)
    app.setApplicationName("GoogleUnlimited Engine Controller")
    window = EngineControllerApp()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
