# GoogleUnlimited (Linux GUI)

Native Linux desktop controller (PyQt5) and batch/watchdog uploader powered by `gotohp-cli_amd64`.

## Structure

```text
GoogleUnlimited/
├── gui.py                  # Desktop GUI launcher
├── bulk_upload.py          # Smart batch uploader & 1:1 verifier CLI
├── google-unlimited.sh     # Linux inotifywait / systemd watchdog script
├── bin/
│   └── gotohp-cli_amd64    # Core upload CLI binary
├── src/
│   ├── config.py           # Paths, constants, SVG icons, Mint/Adwaita themes
│   ├── helpers.py          # Slog parser, notifications, Firefox cookie grabber
│   ├── workers.py          # Auth & upload QThread workers
│   ├── widgets.py          # Reusable UI components & Add Account dialog
│   └── main_window.py      # EngineControllerApp main window
├── assets/
│   └── google-unlimited.svg
├── gotohp.config           # Account credentials (gitignored)
└── gphotos.db              # SQLite upload ledger (gitignored)
```

## Quick Start

### Launch Desktop GUI
```bash
python3 gui.py
```

Features:
- **Upload**: Smart Bulk (`bulk_upload.py`) or Direct CLI (`gotohp-cli_amd64`) with live progress, ETA, and activity table.
- **Accounts**: Isolated Firefox auto-cookie capture or manual token/config entry.
- **Watchdog**: Background folder monitoring via `google-unlimited.sh` (`inotifywait` + `systemd` user service).
- **Ledger**: Browse `gphotos.db` upload history and retry queue.
- **Logs**: Live filtered output.

### Batch Upload CLI
```bash
python3 bulk_upload.py --dry-run
python3 bulk_upload.py /path/to/photos /path/to/videos
```

## Fork & Source

This repository is a Linux-only, GUI-focused fork of [shishir0x/GoogleUnlimited](https://github.com/shishir0x/GoogleUnlimited).
