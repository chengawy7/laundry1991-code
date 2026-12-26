"""Hugging Face Spaces 24/7 container entrypoint for 1991 Laundry AI Agent & Dashboard.

Responsibilities:
1. Restore persistent SQLite DB, uploads, and ERP session state from a PRIVATE Hugging Face Dataset.
2. Hydrate `data/telegram_config.json` from encrypted HF Space Secrets (env vars).
3. Import cross-platform `erp_storage_state.json` into Linux Chromium's `data/browser_profile/`.
4. Run a background auto-backup thread syncing changed data files back to the PRIVATE Dataset.
5. Supervise both `app.py` (port 7860 with Basic Auth) and `telegram_bot.py` 24/7 with auto-restart.
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.db import DATA_DIR, ensure_dirs, init_db
from backend.playwright_sync import DEFAULT_STORAGE_STATE, import_storage_state, is_playwright_installed

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HF_TOKEN = os.environ.get("HF_TOKEN", "").strip()
HF_DATA_REPO = os.environ.get("HF_DATA_REPO", "").strip()
BACKUP_INTERVAL_SEC = max(60, int(os.environ.get("BACKUP_INTERVAL_SEC", "180")))

TRACKED_DATA_FILES = (
    "laundry_hub.db",
    "erp_storage_state.json",
    "erp_sync_status.json",
    "telegram_inbox_state.json",
    "pending_wa_drafts.json",
    "pending_campaigns.json",
    "telegram_config.json",
)

_STOP_EVENT = threading.Event()
_LAST_HASHES: dict[str, str] = {}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def restore_from_private_dataset() -> None:
    if not (HF_TOKEN and HF_DATA_REPO):
        print("[HF] HF_TOKEN / HF_DATA_REPO not set — skipping remote restore.")
        return
    try:
        from huggingface_hub import snapshot_download

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        print(f"[HF] Restoring persistent data from private dataset {HF_DATA_REPO}...")
        snapshot_download(
            repo_id=HF_DATA_REPO,
            repo_type="dataset",
            token=HF_TOKEN,
            local_dir=str(DATA_DIR),
            ignore_patterns=[".git*", "*.md"],
        )
        print("[HF] Restore complete.")
    except Exception as exc:
        print(f"[HF] Restore notice (may be first run): {exc}")


def hydrate_config_from_env() -> None:
    cfg_path = DATA_DIR / "telegram_config.json"
    cfg: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except (OSError, ValueError):
            cfg = {}

    env_map = {
        "TELEGRAM_BOT_TOKEN": "bot_token",
        "TELEGRAM_CHAT_ID": "chat_id",
        "TELEGRAM_BOT_USERNAME": "bot_username",
        "GEMINI_API_KEY": "gemini_api_key",
        "DASHBOARD_PASSWORD": "dashboard_password",
    }
    for env_k, cfg_k in env_map.items():
        val = os.environ.get(env_k, "").strip()
        if val:
            cfg[cfg_k] = val

    allowed_env = os.environ.get("TELEGRAM_ALLOWED_IDS", "").strip()
    if allowed_env:
        existing_allowed = [str(x).strip() for x in (cfg.get("allowed_chat_ids") or []) if str(x).strip()]
        for part in allowed_env.split(","):
            pid = part.strip()
            if pid and pid not in existing_allowed:
                existing_allowed.append(pid)
        cfg["allowed_chat_ids"] = existing_allowed

    cfg.setdefault("check_interval_minutes", 30)
    cfg.setdefault("inbox_check_minutes", 5)
    cfg["enabled_auto_playwright_sync"] = True

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def backup_changed_files_once() -> None:
    if not (HF_TOKEN and HF_DATA_REPO):
        return
    try:
        from huggingface_hub import HfApi

        api = HfApi(token=HF_TOKEN)
        candidates: list[tuple[Path, str]] = []
        for fname in TRACKED_DATA_FILES:
            p = DATA_DIR / fname
            if p.exists() and p.is_file():
                candidates.append((p, fname))

        uploads_dir = DATA_DIR / "uploads"
        if uploads_dir.exists():
            for up in uploads_dir.rglob("*"):
                if up.is_file():
                    rel = up.relative_to(DATA_DIR).as_posix()
                    candidates.append((up, rel))

        uploaded = 0
        for local_p, remote_p in candidates:
            digest = _file_sha256(local_p)
            if _LAST_HASHES.get(remote_p) == digest:
                continue
            api.upload_file(
                path_or_fileobj=str(local_p),
                path_in_repo=remote_p,
                repo_id=HF_DATA_REPO,
                repo_type="dataset",
                commit_message=f"Auto-backup {remote_p}",
            )
            _LAST_HASHES[remote_p] = digest
            uploaded += 1
        if uploaded:
            print(f"[HF] Backed up {uploaded} updated file(s) to private dataset.")
    except Exception as exc:
        print(f"[HF] Auto-backup warning: {exc}")


def _backup_worker() -> None:
    # Seed initial hashes so we only upload on real changes
    for fname in TRACKED_DATA_FILES:
        p = DATA_DIR / fname
        if p.exists() and p.is_file():
            try:
                _LAST_HASHES[fname] = _file_sha256(p)
            except OSError:
                pass
    uploads_dir = DATA_DIR / "uploads"
    if uploads_dir.exists():
        for up in uploads_dir.rglob("*"):
            if up.is_file():
                try:
                    _LAST_HASHES[up.relative_to(DATA_DIR).as_posix()] = _file_sha256(up)
                except OSError:
                    pass

    while not _STOP_EVENT.wait(BACKUP_INTERVAL_SEC):
        backup_changed_files_once()


def main() -> None:
    ensure_dirs()
    restore_from_private_dataset()
    hydrate_config_from_env()
    init_db()

    if DEFAULT_STORAGE_STATE.exists():
        if is_playwright_installed():
            print("[Cloud] Importing cross-platform Dilmun ERP session into Linux Chromium...")
            try:
                imp = import_storage_state(DEFAULT_STORAGE_STATE, headless=True)
                print(
                    f"[Cloud] Session import: ok={imp.get('ok')} "
                    f"wa={imp.get('whatsapp_connected')} dms={imp.get('dms_connected')} "
                    f"cookies={imp.get('cookies_imported', 0)}"
                )
            except Exception as exc:
                print(f"[Cloud] Session import warning: {exc}")
        else:
            print("[Cloud] Pure-HTTP Dilmun ERP session ready (0 MB browser mode).")

    backup_thread = threading.Thread(target=_backup_worker, daemon=True)
    backup_thread.start()

    port = str(os.environ.get("PORT") or "7860").strip()
    web_cmd = [sys.executable, str(ROOT / "app.py"), "--host", "0.0.0.0", "--port", port, "--no-browser"]
    bot_cmd = [sys.executable, str(ROOT / "telegram_bot.py")]

    procs: dict[str, subprocess.Popen[Any]] = {
        "web": subprocess.Popen(web_cmd, cwd=str(ROOT)),
        "bot": subprocess.Popen(bot_cmd, cwd=str(ROOT)),
    }

    def _shutdown(signum: int, _frame: Any) -> None:
        print(f"[HF] Signal {signum} received — shutting down & flushing backup...")
        _STOP_EVENT.set()
        for proc in procs.values():
            if proc.poll() is None:
                proc.terminate()
        backup_changed_files_once()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print("[HF] 1991 Laundry Cloud Supervisor active (Web :7860 + Telegram AI Agent).")
    while not _STOP_EVENT.is_set():
        for name, cmd in (("web", web_cmd), ("bot", bot_cmd)):
            if procs[name].poll() is not None:
                print(f"[HF] Process '{name}' exited with code {procs[name].returncode}; restarting in 3s...")
                time.sleep(3)
                procs[name] = subprocess.Popen(cmd, cwd=str(ROOT))
        time.sleep(5)


if __name__ == "__main__":
    main()
