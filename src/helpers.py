"""Parsing, formatting, desktop notifications, and credential helpers."""

import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
from pathlib import Path

from .config import APP_ICON_SVG, CONFIG_FILE, EMBEDDED_SETUP_URL, GOTOHP_BIN, SCRIPT_DIR, _SLOG_KV_RE

# =============================================================================
# Parsing, Formatting & Firefox Cookie Helpers
# =============================================================================

def parse_slog_line(line: str) -> dict:
    """Parse Go slog text handler key=value pairs."""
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


def fmt_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 ** 2:
        return f"{num_bytes / 1024:.1f} KiB"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / (1024 ** 2):.1f} MiB"
    return f"{num_bytes / (1024 ** 3):.2f} GiB"


def fmt_eta(seconds: float) -> str:
    s = max(0, int(seconds))
    if s == 0:
        return "--"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m"
    if m > 0:
        return f"{m}m {sec}s"
    return f"{sec}s"


def send_desktop_notification(title: str, body: str, urgency: str = "normal"):
    """Fire non-blocking Linux desktop notification via notify-send if installed."""
    notify_bin = shutil.which("notify-send")
    if not notify_bin:
        return
    cmd = [notify_bin, "-a", "GoogleUnlimited", "-u", urgency]
    if APP_ICON_SVG.exists():
        cmd.extend(["-i", str(APP_ICON_SVG)])
    cmd.extend([title, body])
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def find_firefox_binary() -> str | None:
    for candidate in ("firefox", "firefox-esr", "/usr/bin/firefox", "/usr/bin/firefox-esr", "/snap/bin/firefox"):
        found = shutil.which(candidate) if not candidate.startswith("/") else (candidate if Path(candidate).exists() else None)
        if found:
            return found
    return None


def decompress_mozlz4(data: bytes) -> bytes:
    """Decompress Mozilla's mozLz40\\0 format (pure Python, zero external deps)."""
    if len(data) < 12 or data[:8] != b"mozLz40\x00":
        raise ValueError("Not a valid mozLz40 payload")
    uncomp_size = struct.unpack("<I", data[8:12])[0]
    src = data[12:]
    out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while i < n:
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        out.extend(src[i : i + lit_len])
        i += lit_len
        if i >= n:
            break
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset <= 0 or offset > len(out):
            raise ValueError("Invalid LZ4 match offset")
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while i < n:
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        start = len(out) - offset
        for j in range(match_len):
            out.append(out[start + j])
    if len(out) != uncomp_size:
        raise ValueError(f"LZ4 size mismatch: {len(out)} != {uncomp_size}")
    return bytes(out)


def read_oauth_token_from_sessionstore(profile_dir: Path) -> str | None:
    """Read session/HttpOnly oauth_token cookie from Firefox sessionstore recovery files."""
    candidates = (
        profile_dir / "sessionstore-backups" / "recovery.jsonlz4",
        profile_dir / "sessionstore-backups" / "recovery.baklz4",
        profile_dir / "sessionstore.jsonlz4",
    )
    for fp in candidates:
        if not fp.exists():
            continue
        try:
            raw = fp.read_bytes()
            if not raw:
                continue
            obj = json.loads(decompress_mozlz4(raw).decode("utf-8"))
        except Exception:
            continue

        cookie_lists = []
        if isinstance(obj.get("cookies"), list):
            cookie_lists.append(obj["cookies"])
        for win in obj.get("windows", []) or []:
            if isinstance(win, dict) and isinstance(win.get("cookies"), list):
                cookie_lists.append(win["cookies"])

        for cookies in cookie_lists:
            for c in cookies:
                if not isinstance(c, dict):
                    continue
                if c.get("name") != "oauth_token":
                    continue
                host = (c.get("host") or "").lower()
                val = (c.get("value") or "").strip()
                if val and ("google.com" in host or "google." in host):
                    return val
    return None


def read_oauth_token_from_firefox_profile(profile_dir: Path) -> str | None:
    """Read oauth_token from Firefox sessionstore (session HttpOnly cookies) and cookies.sqlite."""
    tok = read_oauth_token_from_sessionstore(profile_dir)
    if tok:
        return tok

    cookies_db = profile_dir / "cookies.sqlite"
    if not cookies_db.exists():
        return None

    snap_dir = tempfile.mkdtemp(prefix="gotohp_cksnap_")
    try:
        dst_db = os.path.join(snap_dir, "cookies.sqlite")
        shutil.copy2(cookies_db, dst_db)
        for ext in ("-wal", "-shm"):
            sidecar = Path(str(cookies_db) + ext)
            if sidecar.exists():
                try:
                    shutil.copy2(sidecar, dst_db + ext)
                except OSError:
                    pass

        conn = sqlite3.connect(dst_db, timeout=1.0)
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT value FROM moz_cookies
                WHERE name = 'oauth_token'
                  AND (host LIKE '%google.com' OR host LIKE '%google.%')
                  AND value IS NOT NULL
                  AND value != ''
                ORDER BY lastAccessed DESC
                LIMIT 1
                """
            )
            row = cur.fetchone()
            return row[0].strip() if row and row[0] else None
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None
    finally:
        shutil.rmtree(snap_dir, ignore_errors=True)


def run_gotohp_creds_add(secret_value: str, proxy: str = "") -> tuple[bool, str]:
    """Pipe oauth_token or raw auth string over stdin to `gotohp-cli creds add -`."""
    if not GOTOHP_BIN.exists():
        return False, f"gotohp-cli binary not found: {GOTOHP_BIN}"

    cmd = [str(GOTOHP_BIN), "--config", str(CONFIG_FILE), "creds", "add", "-"]
    if proxy.strip():
        cmd.extend(["--proxy", proxy.strip()])

    try:
        res = subprocess.run(
            cmd,
            cwd=str(SCRIPT_DIR),
            input=secret_value.strip() + "\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False, "Timed out while exchanging credentials with Google (60s)."
    except Exception as exc:
        return False, f"Failed to execute gotohp-cli: {exc}"

    combined = "\n".join(part.strip() for part in (res.stdout, res.stderr) if part and part.strip()).strip()
    if res.returncode == 0:
        return True, combined or "Account added and set as active."
    return False, combined or f"gotohp-cli creds add failed (exit code {res.returncode})."


