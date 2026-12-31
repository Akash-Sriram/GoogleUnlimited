#!/usr/bin/env python3
"""
GoogleUnlimited - Live-Logged Bulk Uploader
- Wraps gotohp-cli --no-tui with stdout JSON suppressed from screen (parsed internally).
- Streams live progress & gotohp-cli logs to both terminal and a full log file.
- Supports all gotohp-cli upload flags while keeping safe defaults:
    * Cloud SHA-1 dedup ON (no --force by default)
    * Embedded metadata as-is (no --date-from-filename by default)
    * Pixel Original quality & zero quota (no --saver / --use-quota by default)
    * No album overhead by default (optional --album)
    * Splits large files (>= 15 MB) at -t 3 and small files (< 15 MB) at -t 4
    * Auto-cools down (65s) and retries ONLY failed files at -t 2
    * Optional --gui-events mode emitting structured JSON lines for gui.py
"""

import argparse
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
GOTOHP_BIN = SCRIPT_DIR / "bin" / "gotohp-cli_amd64"
CONFIG_FILE = SCRIPT_DIR / "gotohp.config"
DEFAULT_PATHS = [
    "/home/akashsriram/PhoneBackup/Photos",
    "/home/akashsriram/PhoneBackup/Videos",
]
GUI_EVENT_PREFIX = "@@GUI_EVENT@@ "

MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp",
    ".tiff", ".tif", ".svg", ".ico", ".jfif", ".avif",
    ".dng", ".raw", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2",
    ".pef", ".srw", ".raf",
    ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".3gp", ".3g2", ".wmv",
    ".webm", ".mpg", ".mpeg", ".mts", ".m2ts", ".ts", ".flv", ".vob",
}

_SLOG_KV_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_.-]*)=(?:"((?:\\.|[^"\\])*)"|(\S+))')

_STOP_EVENT = threading.Event()
_ACTIVE_PROC_LOCK = threading.Lock()
_ACTIVE_PROC = None


def _handle_stop_signal(signum, _frame):
    _STOP_EVENT.set()
    with _ACTIVE_PROC_LOCK:
        proc = _ACTIVE_PROC
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass


def parse_slog_line(line: str) -> dict:
    """Parse Go slog text handler key=value fields (quoted or unquoted)."""
    fields = {}
    for m in _SLOG_KV_RE.finditer(line):
        key = m.group(1)
        if m.group(2) is not None:
            val = m.group(2)
            try:
                val = bytes(val, "utf-8").decode("unicode_escape")
            except Exception:
                val = val.replace('\\"', '"').replace("\\\\", "\\")
        else:
            val = m.group(3) or ""
        fields[key] = val
    return fields


class Logger:
    def __init__(self, log_path: str, verbose: bool = False, gui_events: bool = False):
        self.log_path = log_path
        self.verbose = verbose
        self.gui_events = gui_events
        self._is_tty = sys.stdout.isatty() and not gui_events
        self._inline_len = 0
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        self._fp = open(log_path, "a", encoding="utf-8", buffering=1)
        self._lock = threading.Lock()

    def _clear_inline_locked(self) -> None:
        if self._inline_len > 0:
            sys.stdout.write("\r" + (" " * self._inline_len) + "\r")
            sys.stdout.flush()
            self._inline_len = 0

    def emit_gui_event(self, payload: dict) -> None:
        if not self.gui_events:
            return
        with self._lock:
            sys.stdout.write(GUI_EVENT_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def write(self, msg: str, stream=sys.stdout, to_console: bool = True, level: str = "info") -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        with self._lock:
            if to_console and not self.gui_events:
                self._clear_inline_locked()
                print(line, file=stream, flush=True)
            elif self.gui_events and to_console:
                sys.stdout.write(
                    GUI_EVENT_PREFIX
                    + json.dumps({"type": "log", "level": level, "text": line}, ensure_ascii=False)
                    + "\n"
                )
                sys.stdout.flush()
            self._fp.write(line + "\n")
            self._fp.flush()

    def write_raw_cli(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}]   [cli] {msg}"
        with self._lock:
            if self.gui_events:
                sys.stdout.write(
                    GUI_EVENT_PREFIX
                    + json.dumps({"type": "log", "level": "cli", "text": line}, ensure_ascii=False)
                    + "\n"
                )
                sys.stdout.flush()
            elif self.verbose:
                self._clear_inline_locked()
                print(line, flush=True)
            self._fp.write(line + "\n")
            self._fp.flush()

    def update_status(self, status_line: str, force_newline: bool = False) -> None:
        if self.gui_events:
            return
        with self._lock:
            if self._is_tty and not self.verbose:
                pad = max(0, self._inline_len - len(status_line))
                sys.stdout.write("\r" + status_line + (" " * pad))
                sys.stdout.flush()
                self._inline_len = len(status_line)
                if force_newline:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    self._inline_len = 0
            elif force_newline:
                self._clear_inline_locked()
                print(status_line, flush=True)

    def close(self) -> None:
        with self._lock:
            if self._inline_len > 0:
                sys.stdout.write("\n")
                sys.stdout.flush()
                self._inline_len = 0
            self._fp.close()


def _dir_matches_exclude(dirname: str, exclude_pattern: str | None) -> bool:
    if not exclude_pattern:
        return False
    return fnmatch.fnmatch(dirname, exclude_pattern) or dirname == exclude_pattern


def collect_media_files(
    paths,
    threshold_bytes: int,
    recursive: bool = True,
    exclude_pattern: str | None = None,
    disable_filter: bool = False,
    pair_live_photos: bool = False,
):
    """Collect candidate files split into large/small buckets.

    When pair_live_photos is True, files sharing (parent_dir, stem.lower()) are kept
    together in the same bucket (placed in large if any member >= threshold_bytes)
    so gotohp-cli can pair them in a single batch.
    """
    raw_items = []
    seen = set()

    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if not p.exists():
            print(f"[WARN] Path does not exist, skipping: {p}", file=sys.stderr)
            continue
        if p.is_file():
            candidates = [p]
        else:
            candidates = []
            if recursive:
                for dirpath, dirnames, filenames in os.walk(p):
                    if exclude_pattern:
                        dirnames[:] = [d for d in sorted(dirnames) if not _dir_matches_exclude(d, exclude_pattern)]
                    else:
                        dirnames.sort()
                    for fn in sorted(filenames):
                        candidates.append(Path(dirpath) / fn)
            else:
                try:
                    for entry in sorted(p.iterdir()):
                        if entry.is_file():
                            candidates.append(entry)
                except OSError:
                    continue

        for fp in candidates:
            if fp.is_symlink() or not fp.is_file() or fp.name.startswith("."):
                continue
            if not disable_filter and fp.suffix.lower() not in MEDIA_EXTS:
                continue
            key = str(fp)
            if key in seen:
                continue
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            if sz <= 0:
                continue
            seen.add(key)
            raw_items.append((key, sz))

    large_files = []
    small_files = []
    large_bytes = 0
    small_bytes = 0

    if pair_live_photos:
        groups = {}
        order = []
        for fpath, sz in raw_items:
            p = Path(fpath)
            gkey = (str(p.parent), p.stem.lower())
            if gkey not in groups:
                groups[gkey] = []
                order.append(gkey)
            groups[gkey].append((fpath, sz))
        for gkey in order:
            members = groups[gkey]
            if any(sz >= threshold_bytes for _, sz in members):
                large_files.extend(members)
                large_bytes += sum(sz for _, sz in members)
            else:
                small_files.extend(members)
                small_bytes += sum(sz for _, sz in members)
    else:
        for fpath, sz in raw_items:
            if sz >= threshold_bytes:
                large_files.append((fpath, sz))
                large_bytes += sz
            else:
                small_files.append((fpath, sz))
                small_bytes += sz

    return large_files, small_files, large_bytes, small_bytes


def chunk_items(items, batch_size: int, keep_pairs: bool = False):
    """Split items into batches without breaking (parent, stem) Live Photo pairs."""
    if not items:
        return []
    if not keep_pairs:
        return [items[i : i + batch_size] for i in range(0, len(items), batch_size)]

    batches = []
    current = []
    i = 0
    n = len(items)
    while i < n:
        p = Path(items[i][0])
        gkey = (str(p.parent), p.stem.lower())
        group = [items[i]]
        i += 1
        while i < n:
            p2 = Path(items[i][0])
            if (str(p2.parent), p2.stem.lower()) == gkey:
                group.append(items[i])
                i += 1
            else:
                break
        if current and len(current) + len(group) > batch_size:
            batches.append(current)
            current = []
        current.extend(group)
    if current:
        batches.append(current)
    return batches


def format_status_line(done: int, total: int, failed: int, suffix: str = "") -> str:
    pending = max(0, total - done - failed)
    pct = (done / total * 100.0) if total > 0 else 100.0
    base = f"Done: {done} / {total} ({pct:5.1f}%) | Pending: {pending} | Failed: {failed}"
    return f"{base} | {suffix}" if suffix else base


def build_gotohp_cmd(files, opts: dict, threads: int) -> list:
    cmd = [
        str(GOTOHP_BIN),
        "--config", str(opts["config"]),
        "upload",
        "--account", opts["account"],
        "-t", str(threads),
        "--log-level", opts["log_level"],
        "--no-tui",
    ]
    if opts.get("album"):
        cmd.extend(["--album", opts["album"]])
    if opts.get("proxy"):
        cmd.extend(["--proxy", opts["proxy"]])
    if opts.get("exclude"):
        cmd.extend(["--exclude", opts["exclude"]])
    if opts.get("force"):
        cmd.append("--force")
    if opts.get("delete"):
        cmd.append("--delete")
    if opts.get("date_from_filename"):
        cmd.append("--date-from-filename")
    if opts.get("saver"):
        cmd.append("--saver")
    if opts.get("use_quota"):
        cmd.append("--use-quota")
    if opts.get("disable_filter"):
        cmd.append("--disable-filter")
    if opts.get("pair_live_photos"):
        cmd.append("--pair-live-photos")
    if opts.get("upload_incomplete_live_photos"):
        cmd.append("--upload-incomplete-live-photos")
    if opts.get("update_existing_photos_to_live"):
        cmd.append("--update-existing-photos-to-live")
    if opts.get("ignore_apple_metadata"):
        cmd.append("--ignore-apple-metadata")
    cmd.extend(files)
    return cmd


def run_batch(files, opts: dict, threads: int, logger: Logger, on_cli_event=None):
    global _ACTIVE_PROC
    cmd = build_gotohp_cmd(files, opts, threads)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    with _ACTIVE_PROC_LOCK:
        _ACTIVE_PROC = proc

    stderr_lines = []

    def pump_stderr():
        assert proc.stderr is not None
        for line in proc.stderr:
            clean = line.rstrip("\r\n")
            if clean:
                stderr_lines.append(clean)
                logger.write_raw_cli(clean)
                if on_cli_event is not None:
                    on_cli_event(clean)

    t_err = threading.Thread(target=pump_stderr, daemon=True)
    t_err.start()

    assert proc.stdout is not None
    raw_stdout = proc.stdout.read()
    proc.wait()
    t_err.join(timeout=2)

    with _ACTIVE_PROC_LOCK:
        if _ACTIVE_PROC is proc:
            _ACTIVE_PROC = None

    raw = (raw_stdout or "").strip()
    if not raw:
        err = "\n".join(stderr_lines).strip() or f"exit code {proc.returncode}"
        return {
            "total": len(files),
            "succeeded": 0,
            "skipped": 0,
            "failed": len(files),
            "results": [{"path": f, "success": False, "error": err} for f in files],
        }

    idx = raw.find("{")
    if idx > 0:
        raw = raw[idx:]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        err = f"Invalid JSON output (rc={proc.returncode})"
        return {
            "total": len(files),
            "succeeded": 0,
            "skipped": 0,
            "failed": len(files),
            "results": [{"path": f, "success": False, "error": err} for f in files],
        }


def fmt_eta(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m"
    if m > 0:
        return f"{m}m {sec}s"
    return f"{sec}s"


def _compute_speed_eta(tracker: dict, extra_bytes: int = 0, extra_done: int = 0):
    elapsed = max(0.1, time.time() - tracker["start_time"])
    done_bytes = tracker["done_bytes"] + extra_bytes
    total_bytes = tracker["total_bytes"]
    done_files = tracker["done"] + extra_done
    total_files = tracker["total"]
    speed_mbps = (done_bytes / (1024 ** 2)) / elapsed
    if done_bytes > 0 and total_bytes > done_bytes:
        eta_sec = (elapsed / done_bytes) * (total_bytes - done_bytes)
    elif done_files > 0 and total_files > done_files:
        eta_sec = (elapsed / done_files) * (total_files - done_files)
    else:
        eta_sec = 0.0
    return speed_mbps, eta_sec


def run_phase(label, items, opts: dict, threads: int, batch_size: int, logger: Logger, tracker: dict, is_retry: bool = False):
    if not items:
        return 0, 0, []

    batches = chunk_items(items, batch_size, keep_pairs=opts.get("pair_live_photos", False))
    total = len(items)
    total_bytes = sum(sz for _, sz in items)
    total_ok = 0
    total_skip = 0
    failed_items = []
    done_bytes = 0
    num_batches = len(batches)

    logger.write(
        f"=== {label}: {total} files ({total_bytes / (1024**3):.2f} GiB) | "
        f"threads={threads} | {num_batches} batch(es) ===",
        to_console=logger.verbose or logger.gui_events,
    )
    logger.emit_gui_event({
        "type": "phase",
        "phase": label,
        "phase_total": total,
        "phase_bytes": total_bytes,
        "threads": threads,
        "batches": num_batches,
    })
    phase_start = time.time()
    phase_done_files = 0

    for b_idx, chunk in enumerate(batches):
        if _STOP_EVENT.is_set():
            break

        batch_paths = [p for p, _ in chunk]
        size_map = dict(chunk)
        batch_bytes = sum(sz for _, sz in chunk)
        live_lock = threading.Lock()
        live_succ = 0
        live_skip = 0
        live_fail = 0
        live_bytes = 0
        seen_paths = set()
        batch_tag = f"{label} ({b_idx + 1}/{num_batches})"

        logger.emit_gui_event({
            "type": "batch_start",
            "phase": batch_tag,
            "batch": b_idx + 1,
            "batches": num_batches,
            "threads": threads,
            "files": [{"path": p, "size": sz} for p, sz in chunk],
        })

        def on_cli_event(clean: str):
            nonlocal live_succ, live_skip, live_fail, live_bytes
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
                return

            with live_lock:
                sz = size_map.get(fpath, 0)
                if fpath:
                    seen_paths.add(fpath)
                if status == "success":
                    live_succ += 1
                    live_bytes += sz
                elif status == "skipped":
                    live_skip += 1
                    live_bytes += sz
                elif status == "error":
                    live_fail += 1

                cur_succ = tracker["succeeded"] + live_succ
                cur_skip = tracker["skipped"] + live_skip
                cur_done = cur_succ + cur_skip
                cur_fail = max(0, tracker["failed"] - (live_succ + live_skip)) if is_retry else (tracker["failed"] + live_fail)
                speed_mbps, eta_sec = _compute_speed_eta(tracker, extra_bytes=live_bytes, extra_done=(live_succ + live_skip))

                logger.update_status(format_status_line(cur_done, tracker["total"], cur_fail, batch_tag))
                logger.emit_gui_event({
                    "type": "file",
                    "path": fpath,
                    "size": sz,
                    "status": status,
                    "error": err_msg,
                    "done": cur_done,
                    "succeeded": cur_succ,
                    "skipped": cur_skip,
                    "failed": cur_fail,
                    "total": tracker["total"],
                    "done_bytes": tracker["done_bytes"] + live_bytes,
                    "total_bytes": tracker["total_bytes"],
                    "speed_mbps": round(speed_mbps, 2),
                    "eta_sec": int(eta_sec),
                    "phase": batch_tag,
                })

        logger.update_status(format_status_line(tracker["done"], tracker["total"], tracker["failed"], batch_tag))

        t0 = time.time()
        report = run_batch(batch_paths, opts, threads, logger, on_cli_event=on_cli_event)
        dt = max(0.01, time.time() - t0)

        b_ok = int(report.get("succeeded", 0))
        b_skip = int(report.get("skipped", 0))
        b_fail = []
        auth_fatal = False

        for r in report.get("results", []):
            r_path = r.get("path") or ""
            err = r.get("error") or ""
            is_fail = bool(err or (not r.get("success") and not r.get("skipped")))
            if is_fail:
                short_err = err.splitlines()[0][:200] if err else "unknown error"
                b_fail.append({"path": r_path, "size": size_map.get(r_path, 0), "error": short_err})
                if "BadAuthentication" in err or "status 403" in err:
                    auth_fatal = True
                if r_path and r_path not in seen_paths:
                    logger.emit_gui_event({
                        "type": "file",
                        "path": r_path,
                        "size": size_map.get(r_path, 0),
                        "status": "error",
                        "error": short_err,
                        "done": tracker["done"] + b_ok + b_skip,
                        "succeeded": tracker["succeeded"] + b_ok,
                        "skipped": tracker["skipped"] + b_skip,
                        "failed": max(0, tracker["failed"] - (b_ok + b_skip)) if is_retry else (tracker["failed"] + len(b_fail)),
                        "total": tracker["total"],
                        "done_bytes": tracker["done_bytes"] + batch_bytes,
                        "total_bytes": tracker["total_bytes"],
                        "speed_mbps": 0.0,
                        "eta_sec": 0,
                        "phase": batch_tag,
                    })
            elif r_path and r_path not in seen_paths:
                r_status = "skipped" if r.get("skipped") else "success"
                logger.emit_gui_event({
                    "type": "file",
                    "path": r_path,
                    "size": size_map.get(r_path, 0),
                    "status": r_status,
                    "error": "",
                    "done": tracker["done"] + b_ok + b_skip,
                    "succeeded": tracker["succeeded"] + b_ok,
                    "skipped": tracker["skipped"] + b_skip,
                    "failed": max(0, tracker["failed"] - (b_ok + b_skip)) if is_retry else (tracker["failed"] + len(b_fail)),
                    "total": tracker["total"],
                    "done_bytes": tracker["done_bytes"] + batch_bytes,
                    "total_bytes": tracker["total_bytes"],
                    "speed_mbps": 0.0,
                    "eta_sec": 0,
                    "phase": batch_tag,
                })

        fail_bytes = sum(item.get("size", 0) for item in b_fail)
        ok_bytes = max(0, batch_bytes - fail_bytes)

        total_ok += b_ok
        total_skip += b_skip
        failed_items.extend(b_fail)
        done_bytes += ok_bytes
        phase_done_files += len(chunk)

        tracker["succeeded"] += b_ok
        tracker["skipped"] += b_skip
        tracker["done"] = tracker["succeeded"] + tracker["skipped"]
        tracker["done_bytes"] += ok_bytes
        if is_retry:
            tracker["failed"] = max(0, tracker["failed"] - (b_ok + b_skip))
        else:
            tracker["failed"] += len(b_fail)

        elapsed = max(0.1, time.time() - phase_start)
        pct = (phase_done_files / total) * 100.0
        rate_mb = (done_bytes / (1024 ** 2)) / elapsed
        overall_speed, overall_eta = _compute_speed_eta(tracker)

        logger.write(
            f"[Batch {b_idx + 1}/{num_batches}] {phase_done_files}/{total} ({pct:5.1f}%) | "
            f"+ok={b_ok} +skip={b_skip} +fail={len(b_fail)} | "
            f"batch={dt:.1f}s avg={rate_mb:.2f} MB/s ETA={fmt_eta(overall_eta)}",
            to_console=logger.verbose or logger.gui_events,
        )
        status_msg = format_status_line(
            tracker["done"],
            tracker["total"],
            tracker["failed"],
            f"{batch_tag} | {overall_speed:.1f} MB/s | ETA {fmt_eta(overall_eta)}",
        )
        logger.write(f"[STATUS] {status_msg}", to_console=False)
        logger.update_status(status_msg, force_newline=not logger._is_tty)

        logger.emit_gui_event({
            "type": "progress",
            "done": tracker["done"],
            "succeeded": tracker["succeeded"],
            "skipped": tracker["skipped"],
            "failed": tracker["failed"],
            "total": tracker["total"],
            "done_bytes": tracker["done_bytes"],
            "total_bytes": tracker["total_bytes"],
            "speed_mbps": round(overall_speed, 2),
            "eta_sec": int(overall_eta),
            "phase": batch_tag,
        })

        for item in b_fail:
            logger.write(
                f"  [FAIL] {item['path']} -> {item['error']}",
                stream=sys.stderr,
                to_console=logger.verbose or logger.gui_events,
                level="error",
            )

        if auth_fatal:
            logger.write(
                "[ABORT] Authentication error (403 BadAuthentication). "
                "Refresh account credentials before continuing.",
                stream=sys.stderr,
                level="error",
            )
            logger.close()
            sys.exit(2)

    return total_ok, total_skip, failed_items


def main():
    signal.signal(signal.SIGINT, _handle_stop_signal)
    signal.signal(signal.SIGTERM, _handle_stop_signal)

    default_log = f"/tmp/bulk_upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    parser = argparse.ArgumentParser(
        description="High-throughput Google Photos uploader with live log feed, cloud dedup, and auto 429 retry."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=DEFAULT_PATHS,
        help="File(s) or folder(s) to upload (default: PhoneBackup Photos & Videos)",
    )
    parser.add_argument("--config", default=str(CONFIG_FILE), help="Path to gotohp.config")
    parser.add_argument("--account", default="kanaga.gopikannnan@gmail.com", help="Google account email")
    parser.add_argument("--large-threads", type=int, default=3, help="Threads for large files/videos (default: 3)")
    parser.add_argument("--small-threads", type=int, default=4, help="Threads for small files/photos (default: 4)")
    parser.add_argument("--retry-threads", type=int, default=2, help="Threads for retry rounds (default: 2)")
    parser.add_argument("--size-mb", type=float, default=15.0, help="Size threshold in MB for large vs small (default: 15)")
    parser.add_argument("--large-batch", type=int, default=15, help="Files per live checkpoint batch for large files (default: 15)")
    parser.add_argument("--small-batch", type=int, default=50, help="Files per live checkpoint batch for small files (default: 50)")
    parser.add_argument("--log-level", default="debug", choices=["debug", "info", "warn", "error"], help="gotohp-cli log level for live feed (default: debug)")
    parser.add_argument("--max-retries", type=int, default=5, help="Max cooldown retry rounds for failed files (default: 5)")
    parser.add_argument("--cooldown", type=int, default=65, help="Seconds to wait before retrying failures (default: 65)")
    parser.add_argument("--log", default=default_log, help=f"Full log file path (default: {default_log})")
    parser.add_argument("--from-file", default=None, help="Read file/folder paths (one per line) from a text file")
    parser.add_argument("--verbose", action="store_true", help="Print full per-file gotohp-cli logs to terminal instead of compact single-line status")
    parser.add_argument("--dry-run", action="store_true", help="Only scan and show split plan without uploading")
    parser.add_argument("--gui-events", action="store_true", help="Emit structured JSON events on stdout for gui.py")

    # Forwarded gotohp-cli upload flags
    parser.add_argument("-r", "--recursive", dest="recursive", action="store_true", default=True, help="Scan subdirectories recursively (default: on)")
    parser.add_argument("--no-recursive", dest="recursive", action="store_false", help="Only scan top-level directory")
    parser.add_argument("-a", "--album", default=None, help="Add uploads to album ('AUTO' uses folder names)")
    parser.add_argument("-f", "--force", action="store_true", help="Upload even if file already exists in library")
    parser.add_argument("-d", "--delete", action="store_true", help="Delete local file after successful upload")
    parser.add_argument("--date-from-filename", action="store_true", help="Set media date from filename")
    parser.add_argument("--saver", action="store_true", help="Upload in Storage Saver quality")
    parser.add_argument("--use-quota", action="store_true", help="Count uploads against Google Drive quota")
    parser.add_argument("--proxy", default=None, help="Proxy URL for all requests")
    parser.add_argument("-e", "--exclude", default=None, help="Exclude directories matching pattern (e.g. @eaDir)")
    parser.add_argument("--disable-filter", action="store_true", help="Disable media file type filtering")
    parser.add_argument("--pair-live-photos", action="store_true", help="Pair Apple Live Photo files")
    parser.add_argument("--upload-incomplete-live-photos", action="store_true", help="Upload unmatched Live Photo member as single file")
    parser.add_argument("--update-existing-photos-to-live", action="store_true", help="Attach matching MOV files to existing photos")
    parser.add_argument("--ignore-apple-metadata", action="store_true", help="Match Live Photo pairs by filename stem")

    args = parser.parse_args()

    cfg_path = Path(args.config)
    if not GOTOHP_BIN.exists():
        print(f"[ERROR] Binary not found: {GOTOHP_BIN}", file=sys.stderr)
        sys.exit(1)
    if not cfg_path.exists():
        print(f"[ERROR] Config not found: {cfg_path}", file=sys.stderr)
        sys.exit(1)

    if args.from_file:
        with open(args.from_file, "r", encoding="utf-8") as fp:
            input_paths = [ln.strip() for ln in fp if ln.strip()]
    else:
        input_paths = args.paths

    threshold_bytes = int(args.size_mb * 1024 * 1024)
    large_files, small_files, large_bytes, small_bytes = collect_media_files(
        input_paths,
        threshold_bytes,
        recursive=args.recursive,
        exclude_pattern=args.exclude,
        disable_filter=args.disable_filter,
        pair_live_photos=args.pair_live_photos,
    )
    total_files = len(large_files) + len(small_files)
    total_bytes = large_bytes + small_bytes
    total_gb = total_bytes / (1024 ** 3)

    opts = {
        "config": str(cfg_path),
        "account": args.account,
        "log_level": args.log_level,
        "album": args.album,
        "proxy": args.proxy,
        "exclude": args.exclude,
        "force": args.force,
        "delete": args.delete,
        "date_from_filename": args.date_from_filename,
        "saver": args.saver,
        "use_quota": args.use_quota,
        "disable_filter": args.disable_filter,
        "pair_live_photos": args.pair_live_photos,
        "upload_incomplete_live_photos": args.upload_incomplete_live_photos,
        "update_existing_photos_to_live": args.update_existing_photos_to_live,
        "ignore_apple_metadata": args.ignore_apple_metadata,
    }

    flags_summary = (
        f"Dedup: {'OFF (--force)' if args.force else 'ON'} | "
        f"Album: {args.album or 'none'} | "
        f"Quality: {'Saver' if args.saver else 'Original'} | "
        f"Quota: {'Yes' if args.use_quota else 'Zero'}"
    )
    if args.delete:
        flags_summary += " | DELETE LOCAL: ON"
    if args.date_from_filename:
        flags_summary += " | Date-from-filename: ON"
    if args.pair_live_photos:
        flags_summary += " | Live-Photos: ON"
    if args.proxy:
        flags_summary += f" | Proxy: {args.proxy}"

    if args.dry_run or total_files == 0:
        if args.gui_events:
            print(
                GUI_EVENT_PREFIX
                + json.dumps({
                    "type": "plan",
                    "total": total_files,
                    "total_bytes": total_bytes,
                    "large_count": len(large_files),
                    "large_bytes": large_bytes,
                    "small_count": len(small_files),
                    "small_bytes": small_bytes,
                    "log_file": args.log,
                    "dry_run": args.dry_run,
                }),
                flush=True,
            )
            print(
                GUI_EVENT_PREFIX
                + json.dumps({
                    "type": "done",
                    "total": total_files,
                    "succeeded": 0,
                    "skipped": 0,
                    "failed": 0,
                    "elapsed_sec": 0.0,
                    "log_file": args.log,
                    "dry_run": args.dry_run,
                }),
                flush=True,
            )
        else:
            print(f"Account      : {args.account}")
            print(f"Total media  : {total_files} files ({total_gb:.2f} GiB)")
            print(f"  Large (>={args.size_mb:.0f}MB): {len(large_files)} files ({large_bytes / (1024 ** 3):.2f} GiB) -> -t {args.large_threads} (batch {args.large_batch})")
            print(f"  Small (<{args.size_mb:.0f}MB) : {len(small_files)} files ({small_bytes / (1024 ** 3):.2f} GiB) -> -t {args.small_threads} (batch {args.small_batch})")
            print(f"Log level    : {args.log_level} | JSON stdout: hidden | Auto-retry: ON ({args.max_retries}x, {args.cooldown}s cooldown)")
            print(f"Options      : {flags_summary}")
        return

    logger = Logger(args.log, verbose=args.verbose, gui_events=args.gui_events)
    try:
        logger.emit_gui_event({
            "type": "plan",
            "total": total_files,
            "total_bytes": total_bytes,
            "large_count": len(large_files),
            "large_bytes": large_bytes,
            "small_count": len(small_files),
            "small_bytes": small_bytes,
            "log_file": args.log,
            "dry_run": False,
        })
        logger.write(f"Account      : {args.account}")
        logger.write(f"Log file     : {args.log}")
        logger.write(f"Total media  : {total_files} files ({total_gb:.2f} GiB)")
        logger.write(f"  Large (>={args.size_mb:.0f}MB): {len(large_files)} files ({large_bytes / (1024 ** 3):.2f} GiB) -> -t {args.large_threads}")
        logger.write(f"  Small (<{args.size_mb:.0f}MB) : {len(small_files)} files ({small_bytes / (1024 ** 3):.2f} GiB) -> -t {args.small_threads}")
        logger.write(f"Options      : {flags_summary}")

        t_all = time.time()
        tracker = {
            "total": total_files,
            "total_bytes": total_bytes,
            "done": 0,
            "succeeded": 0,
            "skipped": 0,
            "failed": 0,
            "done_bytes": 0,
            "start_time": t_all,
        }
        ok1, skip1, fail1 = run_phase(
            "Large Files / Videos", large_files, opts, args.large_threads, args.large_batch, logger, tracker
        )
        ok2, skip2, fail2 = (0, 0, [])
        if not _STOP_EVENT.is_set():
            ok2, skip2, fail2 = run_phase(
                "Small Files / Photos", small_files, opts, args.small_threads, args.small_batch, logger, tracker
            )

        grand_ok = ok1 + ok2
        grand_skip = skip1 + skip2
        pending_fail = fail1 + fail2

        for rnd in range(1, args.max_retries + 1):
            if not pending_fail or _STOP_EVENT.is_set():
                break
            retry_items = [(item["path"], item.get("size", 0)) for item in pending_fail if item.get("path")]
            logger.write(
                f"[RETRY {rnd}/{args.max_retries}] {len(retry_items)} failed file(s). "
                f"Cooling down {args.cooldown}s for quota reset...",
                level="warn",
            )
            for rem in range(args.cooldown, 0, -1):
                if _STOP_EVENT.is_set():
                    break
                logger.emit_gui_event({
                    "type": "cooldown",
                    "round": rnd,
                    "max_rounds": args.max_retries,
                    "failed_count": len(retry_items),
                    "seconds_left": rem,
                })
                time.sleep(1)
            if _STOP_EVENT.is_set():
                break
            r_ok, r_skip, pending_fail = run_phase(
                f"Retry Round {rnd}", retry_items, opts, args.retry_threads, 25, logger, tracker, is_retry=True
            )
            grand_ok += r_ok
            grand_skip += r_skip

        elapsed_sec = time.time() - t_all
        elapsed_min = elapsed_sec / 60.0
        cancelled = _STOP_EVENT.is_set()
        logger.write("========================================================")
        logger.write(
            f"{'CANCELLED' if cancelled else 'DONE'} in {elapsed_min:.1f} min | Total: {total_files} | "
            f"Succeeded: {grand_ok} | Skipped: {grand_skip} | Failed: {len(pending_fail)}"
        )
        logger.write(f"Full log saved at: {args.log}")
        logger.write("========================================================")

        logger.emit_gui_event({
            "type": "done",
            "total": total_files,
            "succeeded": grand_ok,
            "skipped": grand_skip,
            "failed": len(pending_fail),
            "elapsed_sec": round(elapsed_sec, 1),
            "log_file": args.log,
            "cancelled": cancelled,
        })

        if cancelled:
            sys.exit(130)
        if pending_fail:
            for item in pending_fail:
                logger.write(f"FINAL_FAIL: {item['path']} -> {item['error']}", stream=sys.stderr, level="error")
            sys.exit(1)
    finally:
        logger.close()


if __name__ == "__main__":
    main()
