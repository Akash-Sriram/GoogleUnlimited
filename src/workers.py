"""Background QThread workers for account auth and uploads."""

import fnmatch
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PyQt5.QtCore import QThread, pyqtSignal

from .config import (
    BULK_UPLOAD_SCRIPT,
    CONFIG_FILE,
    EMBEDDED_SETUP_URL,
    GOTOHP_BIN,
    GUI_EVENT_PREFIX,
    MEDIA_EXTS,
)
from .helpers import (
    find_firefox_binary,
    fmt_bytes,
    parse_slog_line,
    read_oauth_token_from_firefox_profile,
    run_gotohp_creds_add,
)

# =============================================================================
# Background Workers (Auth & Upload)
# =============================================================================

class FirefoxCookieWorker(QThread):
    """Launches an isolated Firefox profile, auto-captures oauth_token, and exchanges it via gotohp-cli."""
    status_changed = pyqtSignal(str, str)
    finished_result = pyqtSignal(bool, str)

    def __init__(self, proxy: str = "", parent=None):
        super().__init__(parent)
        self.proxy = proxy.strip()
        self._stop_event = threading.Event()
        self._proc = None

    def request_stop(self):
        self._stop_event.set()
        self._terminate_browser()

    def _terminate_browser(self):
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass

    def run(self):
        firefox_bin = find_firefox_binary()
        if not firefox_bin:
            msg = "Firefox binary not found. Use the Manual Paste tab instead."
            self.status_changed.emit(msg, "error")
            self.finished_result.emit(False, msg)
            return

        profile_dir = Path(tempfile.mkdtemp(prefix="gotohp_ff_"))
        try:
            os.chmod(profile_dir, 0o700)
            user_js = profile_dir / "user.js"
            user_js.write_text(
                "\n".join([
                    'user_pref("browser.shell.checkDefaultBrowser", false);',
                    'user_pref("browser.startup.homepage_override.mstone", "ignore");',
                    'user_pref("trailhead.firstrun.didSeeAboutWelcome", true);',
                    'user_pref("browser.aboutwelcome.enabled", false);',
                    'user_pref("datareporting.policy.firstRunURL", "");',
                    'user_pref("browser.tabs.warnOnClose", false);',
                    'user_pref("browser.sessionstore.resume_from_crash", true);',
                    'user_pref("browser.sessionstore.privacy_level", 0);',
                    'user_pref("browser.sessionstore.interval", 1000);',
                    'user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);',
                    'user_pref("browser.startup.page", 0);',
                ]) + "\n",
                encoding="utf-8",
            )

            self.status_changed.emit("Launching isolated Firefox window for Google Sign-In...", "info")
            cmd = [
                firefox_bin,
                "--no-remote",
                "-profile", str(profile_dir),
                "--new-window", EMBEDDED_SETUP_URL,
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                preexec_fn=os.setsid,
            )

            start_ts = time.time()
            token = None

            while not self._stop_event.is_set():
                token = read_oauth_token_from_firefox_profile(profile_dir)
                if token:
                    break

                elapsed = int(time.time() - start_ts)
                if self._proc.poll() is not None:
                    time.sleep(0.4)
                    token = read_oauth_token_from_firefox_profile(profile_dir)
                    break

                self.status_changed.emit(
                    f"Waiting for Google sign-in & oauth_token cookie ({elapsed}s) — click 'I agree' after signing in",
                    "waiting",
                )
                self._stop_event.wait(0.8)

            self._terminate_browser()
            if self._proc is not None:
                try:
                    self._proc.wait(timeout=4)
                except Exception:
                    try:
                        os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
                    except Exception:
                        pass

            if self._stop_event.is_set():
                self.status_changed.emit("Sign-in cancelled and temporary profile cleaned up.", "info")
                self.finished_result.emit(False, "Cancelled by user.")
                return

            if not token:
                msg = (
                    "Firefox closed before an oauth_token cookie was detected. "
                    "Click 'I agree' on the final screen, or use the Manual Paste tab."
                )
                self.status_changed.emit(msg, "error")
                self.finished_result.emit(False, msg)
                return

            self.status_changed.emit(
                f"Captured oauth_token ({len(token)} chars). Exchanging securely with gotohp-cli...",
                "exchanging",
            )
            ok, out_msg = run_gotohp_creds_add(token, proxy=self.proxy)
            if ok:
                self.status_changed.emit(out_msg, "success")
                self.finished_result.emit(True, out_msg)
            else:
                self.status_changed.emit(out_msg, "error")
                self.finished_result.emit(False, out_msg)
        except Exception as exc:
            msg = f"Unexpected error during Firefox sign-in: {exc}"
            self.status_changed.emit(msg, "error")
            self.finished_result.emit(False, msg)
        finally:
            self._terminate_browser()
            shutil.rmtree(profile_dir, ignore_errors=True)


class ManualCredsWorker(QThread):
    finished_result = pyqtSignal(bool, str)

    def __init__(self, secret_value: str, proxy: str = "", parent=None):
        super().__init__(parent)
        self.secret_value = secret_value
        self.proxy = proxy

    def run(self):
        ok, msg = run_gotohp_creds_add(self.secret_value, proxy=self.proxy)
        self.finished_result.emit(ok, msg)


class BulkUploadWorker(QThread):
    """Runs bulk_upload.py with --gui-events and forwards structured JSON events."""
    event_received = pyqtSignal(dict)
    raw_log = pyqtSignal(str, str)
    finished_code = pyqtSignal(int)

    def __init__(self, cmd: list, cwd: str, parent=None):
        super().__init__(parent)
        self.cmd = cmd
        self.cwd = cwd
        self.process = None

    def run(self):
        try:
            self.process = subprocess.Popen(
                self.cmd,
                cwd=self.cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                preexec_fn=os.setsid,
            )

            assert self.process.stdout is not None
            for line in iter(self.process.stdout.readline, ""):
                if not line:
                    break
                clean = line.rstrip("\r\n")
                if not clean:
                    continue
                if clean.startswith(GUI_EVENT_PREFIX):
                    raw_json = clean[len(GUI_EVENT_PREFIX):]
                    try:
                        ev = json.loads(raw_json)
                        if ev.get("type") == "log":
                            self.raw_log.emit(ev.get("level", "info"), ev.get("text", ""))
                        else:
                            self.event_received.emit(ev)
                    except json.JSONDecodeError:
                        self.raw_log.emit("info", clean)
                else:
                    self.raw_log.emit("info", clean)

            self.process.stdout.close()
            ret = self.process.wait()
            self.finished_code.emit(ret)
        except Exception as exc:
            self.raw_log.emit("error", f"[ERROR] Bulk upload process failed: {exc}")
            self.finished_code.emit(-1)

    def stop(self):
        if self.process and self.process.poll() is None:
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGINT)
                for _ in range(10):
                    if self.process.poll() is not None:
                        return
                    time.sleep(0.1)
                os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
            except Exception:
                pass


class DirectUploadWorker(QThread):
    """Runs gotohp-cli_amd64 upload --no-tui directly with pre-scan + live slog & JSON parsing."""
    event_received = pyqtSignal(dict)
    raw_log = pyqtSignal(str, str)
    finished_code = pyqtSignal(int)

    def __init__(self, cmd: list, source_paths: list, scan_opts: dict, cwd: str, dry_run: bool = False, parent=None):
        super().__init__(parent)
        self.cmd = cmd
        self.source_paths = source_paths
        self.scan_opts = scan_opts
        self.cwd = cwd
        self.dry_run = dry_run
        self.process = None
        self._stop_requested = False

    def _prescan_files(self) -> tuple[dict, int]:
        recursive = self.scan_opts.get("recursive", True)
        exclude = self.scan_opts.get("exclude") or ""
        disable_filter = self.scan_opts.get("disable_filter", False)

        size_map = {}
        total_bytes = 0

        for raw in self.source_paths:
            p = Path(raw).expanduser().resolve()
            if not p.exists():
                continue
            candidates = []
            if p.is_file():
                candidates = [p]
            elif recursive:
                for dirpath, dirnames, filenames in os.walk(p):
                    if exclude:
                        dirnames[:] = [d for d in sorted(dirnames) if not (fnmatch.fnmatch(d, exclude) or d == exclude)]
                    else:
                        dirnames.sort()
                    for fn in sorted(filenames):
                        candidates.append(Path(dirpath) / fn)
            else:
                try:
                    candidates = [e for e in sorted(p.iterdir()) if e.is_file()]
                except OSError:
                    candidates = []

            for fp in candidates:
                if fp.is_symlink() or not fp.is_file():
                    continue
                if not disable_filter and fp.suffix.lower() not in MEDIA_EXTS:
                    continue
                try:
                    sz = fp.stat().st_size
                except OSError:
                    continue
                if sz <= 0:
                    continue
                key = str(fp)
                if key not in size_map:
                    size_map[key] = sz
                    total_bytes += sz
        return size_map, total_bytes

    def run(self):
        try:
            self.raw_log.emit("info", "Scanning source path(s) for media files...")
            size_map, total_bytes = self._prescan_files()
            total_files = len(size_map)

            self.event_received.emit({
                "type": "plan",
                "total": total_files,
                "total_bytes": total_bytes,
                "large_count": 0,
                "small_count": total_files,
                "log_file": "",
                "dry_run": self.dry_run,
            })

            if self.dry_run or total_files == 0:
                self.raw_log.emit("info", f"Scan complete: {total_files} file(s), {fmt_bytes(total_bytes)} total.")
                self.event_received.emit({
                    "type": "done",
                    "total": total_files,
                    "succeeded": 0,
                    "skipped": 0,
                    "failed": 0,
                    "elapsed_sec": 0.0,
                    "dry_run": self.dry_run,
                })
                self.finished_code.emit(0)
                return

            self.event_received.emit({
                "type": "phase",
                "phase": "Direct CLI Upload",
                "phase_total": total_files,
                "threads": self.scan_opts.get("threads", 3),
                "batches": 1,
            })

            self.process = subprocess.Popen(
                self.cmd,
                cwd=self.cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                preexec_fn=os.setsid,
            )

            start_ts = time.time()
            live_succ = 0
            live_skip = 0
            live_fail = 0
            done_bytes = 0
            seen_paths = set()
            lock = threading.Lock()

            def pump_stderr():
                nonlocal live_succ, live_skip, live_fail, done_bytes
                assert self.process.stderr is not None
                for line in self.process.stderr:
                    clean = line.rstrip("\r\n")
                    if not clean:
                        continue
                    self.raw_log.emit("cli", f"[cli] {clean}")

                    fields = parse_slog_line(clean)
                    msg = fields.get("msg", "")
                    fpath = fields.get("path") or fields.get("file") or ""
                    status = None
                    err_msg = ""

                    if msg == "upload success":
                        status = "success"
                    elif msg == "upload skipped":
                        status = "skipped"
                    elif msg == "upload error" or (fields.get("level") == "ERROR" and "upload error" in clean):
                        status = "error"
                        err_msg = (fields.get("error") or fields.get("err") or "upload error").splitlines()[0][:200]
                    else:
                        continue

                    with lock:
                        sz = size_map.get(fpath, 0)
                        if fpath:
                            seen_paths.add(fpath)
                        if status == "success":
                            live_succ += 1
                            done_bytes += sz
                        elif status == "skipped":
                            live_skip += 1
                            done_bytes += sz
                        elif status == "error":
                            live_fail += 1

                        done = live_succ + live_skip
                        elapsed = max(0.1, time.time() - start_ts)
                        speed_mbps = (done_bytes / (1024 ** 2)) / elapsed
                        if done_bytes > 0 and total_bytes > done_bytes:
                            eta_sec = (elapsed / done_bytes) * (total_bytes - done_bytes)
                        elif done > 0 and total_files > done:
                            eta_sec = (elapsed / done) * (total_files - done)
                        else:
                            eta_sec = 0

                        self.event_received.emit({
                            "type": "file",
                            "path": fpath,
                            "size": sz,
                            "status": status,
                            "error": err_msg,
                            "done": done,
                            "succeeded": live_succ,
                            "skipped": live_skip,
                            "failed": live_fail,
                            "total": max(total_files, done + live_fail),
                            "done_bytes": done_bytes,
                            "total_bytes": total_bytes,
                            "speed_mbps": round(speed_mbps, 2),
                            "eta_sec": int(eta_sec),
                            "phase": "Direct CLI Upload",
                        })

            t_err = threading.Thread(target=pump_stderr, daemon=True)
            t_err.start()

            assert self.process.stdout is not None
            raw_stdout = self.process.stdout.read()
            ret = self.process.wait()
            t_err.join(timeout=2)

            report = None
            raw = (raw_stdout or "").strip()
            idx = raw.find("{")
            if idx >= 0:
                try:
                    report = json.loads(raw[idx:])
                except json.JSONDecodeError:
                    report = None

            elapsed_sec = time.time() - start_ts
            if report:
                r_total = int(report.get("total", total_files))
                r_succ = int(report.get("succeeded", live_succ))
                r_skip = int(report.get("skipped", live_skip))
                r_fail = int(report.get("failed", live_fail))
                for item in report.get("results", []):
                    r_path = item.get("path") or ""
                    err = item.get("error") or ""
                    if r_path and r_path not in seen_paths:
                        st = "error" if (err or (not item.get("success") and not item.get("skipped"))) else (
                            "skipped" if item.get("skipped") else "success"
                        )
                        self.event_received.emit({
                            "type": "file",
                            "path": r_path,
                            "size": size_map.get(r_path, 0),
                            "status": st,
                            "error": err.splitlines()[0][:200] if err else "",
                            "done": r_succ + r_skip,
                            "succeeded": r_succ,
                            "skipped": r_skip,
                            "failed": r_fail,
                            "total": r_total,
                            "done_bytes": total_bytes if r_fail == 0 else done_bytes,
                            "total_bytes": total_bytes,
                            "speed_mbps": round((done_bytes / (1024 ** 2)) / max(0.1, elapsed_sec), 2),
                            "eta_sec": 0,
                            "phase": "Direct CLI Upload",
                        })

                self.event_received.emit({
                    "type": "done",
                    "total": r_total,
                    "succeeded": r_succ,
                    "skipped": r_skip,
                    "failed": r_fail,
                    "elapsed_sec": round(elapsed_sec, 1),
                    "cancelled": self._stop_requested,
                })
                self.raw_log.emit(
                    "info",
                    f"Direct CLI summary: total={r_total}, succeeded={r_succ}, skipped={r_skip}, failed={r_fail} ({elapsed_sec:.1f}s)",
                )
            else:
                self.event_received.emit({
                    "type": "done",
                    "total": total_files,
                    "succeeded": live_succ,
                    "skipped": live_skip,
                    "failed": live_fail,
                    "elapsed_sec": round(elapsed_sec, 1),
                    "cancelled": self._stop_requested,
                })

            self.finished_code.emit(ret)
        except Exception as exc:
            self.raw_log.emit("error", f"[ERROR] Direct CLI process failed: {exc}")
            self.finished_code.emit(-1)

    def stop(self):
        self._stop_requested = True
        if self.process and self.process.poll() is None:
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGINT)
                for _ in range(10):
                    if self.process.poll() is not None:
                        return
                    time.sleep(0.1)
                os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
            except Exception:
                pass


