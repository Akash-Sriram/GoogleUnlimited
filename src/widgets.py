"""Reusable UI widgets and Add Account dialog."""

from PyQt5.QtCore import Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from PyQt5.QtCore import QUrl

from .config import EMBEDDED_SETUP_URL, THEMES, make_svg_icon
from .workers import FirefoxCookieWorker, ManualCredsWorker

# =============================================================================
# Reusable Clean UI Widgets & Add Account Dialog
# =============================================================================

class CardFrame(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setFrameShape(QFrame.NoFrame)


class MetricTile(QFrame):
    def __init__(self, label: str, value: str = "0", parent=None):
        super().__init__(parent)
        self.setObjectName("MetricTile")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(2)
        self.lbl_title = QLabel(label)
        self.lbl_title.setObjectName("MetricLabel")
        self.lbl_value = QLabel(value)
        self.lbl_value.setObjectName("MetricValue")
        v.addWidget(self.lbl_title)
        v.addWidget(self.lbl_value)

    def set_value(self, value: str):
        self.lbl_value.setText(value)


class PathListWidget(QListWidget):
    """Multi-path list supporting drag-and-drop of folders and files."""
    paths_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setMinimumHeight(82)
        self.setMaximumHeight(120)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if paths:
                self.paths_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class AddAccountDialog(QDialog):
    """Native Add Account dialog with Isolated Firefox auto cookie grabber + Manual Paste fallback."""
    account_added = pyqtSignal(str)

    def __init__(self, default_proxy: str = "", theme_name: str = "light", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Google Account")
        self.setMinimumWidth(600)
        self.resize(640, 440)
        self.setModal(True)
        self.theme_name = theme_name

        self.ff_worker = None
        self.manual_worker = None
        self._build_ui(default_proxy)

    def _build_ui(self, default_proxy: str):
        t = THEMES[self.theme_name]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("Connect a Google Account")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        sub = QLabel(
            "Tokens are piped securely via gotohp-cli stdin (never placed in command arguments or logs)."
        )
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        layout.addWidget(sub)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # ---- Tab 1: Isolated Firefox Auto Cookie Grab ----
        tab_ff = QWidget()
        v_ff = QVBoxLayout(tab_ff)
        v_ff.setContentsMargins(16, 16, 16, 16)
        v_ff.setSpacing(12)

        steps_lbl = QLabel(
            "<b>Automatic sign-in steps</b><br>"
            "1. Click <b>Launch Isolated Firefox</b> to open a clean temporary profile at Google Embedded Setup.<br>"
            "2. Sign in and click <b>I agree</b> (it is normal if the final page keeps loading).<br>"
            "3. The <code>oauth_token</code> session cookie is captured automatically, exchanged via <code>gotohp-cli</code>, and the temporary profile is deleted."
        )
        steps_lbl.setWordWrap(True)
        steps_lbl.setObjectName("InfoBox")
        v_ff.addWidget(steps_lbl)

        h_ff_proxy = QHBoxLayout()
        lbl_ff_proxy = QLabel("Sign-in Proxy:")
        lbl_ff_proxy.setMinimumWidth(115)
        self.txt_ff_proxy = QLineEdit(default_proxy)
        self.txt_ff_proxy.setPlaceholderText("Optional, e.g. http://127.0.0.1:8080")
        h_ff_proxy.addWidget(lbl_ff_proxy)
        h_ff_proxy.addWidget(self.txt_ff_proxy, 1)
        v_ff.addLayout(h_ff_proxy)

        self.lbl_ff_status = QLabel("Ready to launch isolated Firefox.")
        self.lbl_ff_status.setWordWrap(True)
        self._set_status_style(self.lbl_ff_status, "info")
        v_ff.addWidget(self.lbl_ff_status)

        h_ff_btns = QHBoxLayout()
        self.btn_launch_ff = QPushButton("Launch Isolated Firefox")
        self.btn_launch_ff.setObjectName("PrimaryButton")
        self.btn_launch_ff.setIcon(make_svg_icon("globe", "#ffffff", 16))
        self.btn_launch_ff.setCursor(Qt.PointingHandCursor)
        self.btn_launch_ff.clicked.connect(self.start_firefox_grab)

        self.btn_stop_ff = QPushButton("Cancel Sign-In")
        self.btn_stop_ff.setEnabled(False)
        self.btn_stop_ff.setCursor(Qt.PointingHandCursor)
        self.btn_stop_ff.clicked.connect(self.stop_firefox_grab)

        h_ff_btns.addWidget(self.btn_launch_ff)
        h_ff_btns.addWidget(self.btn_stop_ff)
        h_ff_btns.addStretch()
        v_ff.addLayout(h_ff_btns)
        v_ff.addStretch()

        self.tabs.addTab(tab_ff, "Firefox Auto Cookie Grab")

        # ---- Tab 2: Manual Paste Fallback ----
        tab_man = QWidget()
        v_man = QVBoxLayout(tab_man)
        v_man.setContentsMargins(16, 16, 16, 16)
        v_man.setSpacing(12)

        man_info = QLabel(
            "Paste either an <code>oauth_token</code> cookie from "
            "<code>https://accounts.google.com/EmbeddedSetup</code> or a raw credential string "
            "(<code>androidId=...&amp;Email=...&amp;Token=...</code>)."
        )
        man_info.setWordWrap(True)
        man_info.setObjectName("Subtitle")
        v_man.addWidget(man_info)

        h_open = QHBoxLayout()
        btn_open_url = QPushButton("Open EmbeddedSetup in Browser")
        btn_open_url.setIcon(make_svg_icon("globe", t["icon_color"], 15))
        btn_open_url.setCursor(Qt.PointingHandCursor)
        btn_open_url.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(EMBEDDED_SETUP_URL)))
        h_open.addWidget(btn_open_url)
        h_open.addStretch()
        v_man.addLayout(h_open)

        h_tok = QHBoxLayout()
        lbl_tok = QLabel("Token / String:")
        lbl_tok.setMinimumWidth(115)
        self.txt_manual_token = QLineEdit()
        self.txt_manual_token.setEchoMode(QLineEdit.Password)
        self.txt_manual_token.setPlaceholderText("oauth2_4/... or androidId=...&Email=...&Token=...")
        self.chk_show_token = QCheckBox("Show")
        self.chk_show_token.toggled.connect(
            lambda checked: self.txt_manual_token.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        )
        h_tok.addWidget(lbl_tok)
        h_tok.addWidget(self.txt_manual_token, 1)
        h_tok.addWidget(self.chk_show_token)
        v_man.addLayout(h_tok)

        h_man_proxy = QHBoxLayout()
        lbl_man_proxy = QLabel("Proxy (optional):")
        lbl_man_proxy.setMinimumWidth(115)
        self.txt_manual_proxy = QLineEdit(default_proxy)
        self.txt_manual_proxy.setPlaceholderText("e.g. http://127.0.0.1:8080")
        h_man_proxy.addWidget(lbl_man_proxy)
        h_man_proxy.addWidget(self.txt_manual_proxy, 1)
        v_man.addLayout(h_man_proxy)

        self.lbl_man_status = QLabel("Paste your token and click Connect Account.")
        self.lbl_man_status.setWordWrap(True)
        self._set_status_style(self.lbl_man_status, "info")
        v_man.addWidget(self.lbl_man_status)

        h_man_btns = QHBoxLayout()
        self.btn_connect_manual = QPushButton("Connect Account")
        self.btn_connect_manual.setObjectName("PrimaryButton")
        self.btn_connect_manual.setIcon(make_svg_icon("check", "#ffffff", 16))
        self.btn_connect_manual.setCursor(Qt.PointingHandCursor)
        self.btn_connect_manual.clicked.connect(self.start_manual_connect)
        h_man_btns.addWidget(self.btn_connect_manual)
        h_man_btns.addStretch()
        v_man.addLayout(h_man_btns)
        v_man.addStretch()

        self.tabs.addTab(tab_man, "Manual Token / Auth String")

        h_bottom = QHBoxLayout()
        h_bottom.addStretch()
        self.btn_close = QPushButton("Close")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.reject)
        h_bottom.addWidget(self.btn_close)
        layout.addLayout(h_bottom)

    def _set_status_style(self, label: QLabel, state: str):
        t = THEMES[self.theme_name]
        mapping = {
            "info": (t["subtle_bg"], t["text_secondary"], t["card_border"]),
            "waiting": (t["warn_soft"], t["warn_text"], t["warn_text"]),
            "exchanging": (t["info_soft"], t["info_text"], t["info_text"]),
            "success": (t["success_soft"], t["success_text"], t["success_text"]),
            "error": (t["danger_soft"], t["danger_text"], t["danger_text"]),
        }
        bg, fg, _ = mapping.get(state, mapping["info"])
        label.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {t['card_border']}; "
            "border-radius: 6px; padding: 8px 10px; font-weight: 600;"
        )

    def start_firefox_grab(self):
        if self.ff_worker and self.ff_worker.isRunning():
            return
        self.btn_launch_ff.setEnabled(False)
        self.btn_stop_ff.setEnabled(True)
        self.ff_worker = FirefoxCookieWorker(proxy=self.txt_ff_proxy.text(), parent=self)
        self.ff_worker.status_changed.connect(self._on_ff_status)
        self.ff_worker.finished_result.connect(self._on_ff_finished)
        self.ff_worker.start()

    def stop_firefox_grab(self):
        if self.ff_worker and self.ff_worker.isRunning():
            self.btn_stop_ff.setEnabled(False)
            self.ff_worker.request_stop()

    def _on_ff_status(self, message: str, state: str):
        self.lbl_ff_status.setText(message)
        self._set_status_style(self.lbl_ff_status, state)

    def _on_ff_finished(self, ok: bool, msg: str):
        self.btn_launch_ff.setEnabled(True)
        self.btn_stop_ff.setEnabled(False)
        if ok:
            self.account_added.emit(msg)
            QMessageBox.information(self, "Account Connected", msg)
            self.accept()

    def start_manual_connect(self):
        secret = self.txt_manual_token.text().strip()
        if not secret:
            QMessageBox.warning(self, "Missing Token", "Please paste an oauth_token or raw credential string.")
            return
        self.btn_connect_manual.setEnabled(False)
        self.lbl_man_status.setText("Exchanging credentials with Google via gotohp-cli...")
        self._set_status_style(self.lbl_man_status, "exchanging")

        self.manual_worker = ManualCredsWorker(secret, proxy=self.txt_manual_proxy.text(), parent=self)
        self.manual_worker.finished_result.connect(self._on_manual_finished)
        self.manual_worker.start()

    def _on_manual_finished(self, ok: bool, msg: str):
        self.btn_connect_manual.setEnabled(True)
        self.lbl_man_status.setText(msg)
        self._set_status_style(self.lbl_man_status, "success" if ok else "error")
        if ok:
            self.txt_manual_token.clear()
            self.account_added.emit(msg)
            QMessageBox.information(self, "Account Connected", msg)
            self.accept()

    def closeEvent(self, event):
        if self.ff_worker and self.ff_worker.isRunning():
            self.ff_worker.request_stop()
            self.ff_worker.wait(5000)
        super().closeEvent(event)

    def reject(self):
        if self.ff_worker and self.ff_worker.isRunning():
            self.ff_worker.request_stop()
            self.ff_worker.wait(5000)
        super().reject()


