"""Synchronization state manager for 1991 Laundry local hub, inbox, and Dilmun ERP snapshots."""
from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from backend.db import (
    DATA_DIR,
    INBOX_DIR,
    UPLOADS_DIR,
    list_cases,
    list_daily_reports,
    upsert_daily_report,
)

DEFAULT_SYNC_FILE = DATA_DIR / "erp_sync_status.json"
DEFAULT_TELEGRAM_CONFIG = DATA_DIR / "telegram_config.json"


def _default_snapshot() -> dict[str, Any]:
    return {
        "whatsapp_portal_url": "https://whatsapp.dilmun-erp.com/dashboard",
        "dms_portal_url": "https://deliverymanagement.dilmun-erp.com/dashboard",
        "snapshot_date": date.today().isoformat(),
        "whatsapp_connected": False,
        "whatsapp_conversations_1d": None,
        "whatsapp_conversations_7d": None,
        "whatsapp_delivery_rate_7d": None,
        "whatsapp_untagged_count": None,
        "latest_tag": "",
        "next_tag": "",
        "latest_campaign": "",
        "next_campaign": "",
        "dms_connected": False,
        "dms_orders_1d": None,
        "last_erp_sync_at": None,
        "last_local_sync_at": None,
        "source": "none",
        "notes": "",
    }


def load_erp_snapshot(sync_file: Path | None = None) -> dict[str, Any]:
    path = sync_file or DEFAULT_SYNC_FILE
    snap = _default_snapshot()
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                snap.update(stored)
        except (OSError, ValueError):
            pass
    return snap


def save_erp_snapshot(updates: dict[str, Any], sync_file: Path | None = None) -> dict[str, Any]:
    path = sync_file or DEFAULT_SYNC_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    snap = load_erp_snapshot(path)
    for k, v in updates.items():
        if v is not None:
            snap[k] = v

    # Compute next numeric tag/campaign helpers automatically
    if str(snap.get("latest_tag") or "").isdigit():
        snap["next_tag"] = str(int(snap["latest_tag"]) + 1)
    if str(snap.get("latest_campaign") or "").isdigit():
        snap["next_campaign"] = str(int(snap["latest_campaign"]) + 1)

    path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    return snap


def check_connector_readiness() -> dict[str, bool]:
    playwright_ok = bool(importlib.util.find_spec("playwright"))
    profile_ok = (DATA_DIR / "browser_profile").exists()
    telegram_ok = False
    if DEFAULT_TELEGRAM_CONFIG.exists():
        try:
            cfg = json.loads(DEFAULT_TELEGRAM_CONFIG.read_text(encoding="utf-8"))
            telegram_ok = bool(cfg.get("bot_token") and cfg.get("chat_id"))
        except (OSError, ValueError):
            telegram_ok = False
    return {
        "playwright_installed": playwright_ok,
        "playwright_profile_ready": profile_ok,
        "telegram_configured": telegram_ok,
    }


def count_pending_inbox(inbox_dir: Path | None = None) -> int:
    target = inbox_dir or INBOX_DIR
    if not target.exists():
        return 0
    return sum(1 for p in target.iterdir() if p.is_file() and p.suffix.lower() == ".txt")


def get_sync_status(
    db_path: Path | None = None,
    inbox_dir: Path | None = None,
    sync_file: Path | None = None,
) -> dict[str, Any]:
    today_iso = date.today().isoformat()
    cases_res = list_cases({}, db_path=db_path)
    daily_today = list_daily_reports(date_from=today_iso, date_to=today_iso, limit=1, db_path=db_path)
    snap = load_erp_snapshot(sync_file)
    readiness = check_connector_readiness()

    return {
        "snapshot": snap,
        "connectors": readiness,
        "inbox_pending_count": count_pending_inbox(inbox_dir),
        "today_iso": today_iso,
        "today_daily_report": daily_today[0] if daily_today else None,
        "damage_kpis": cases_res["global_kpis"],
    }


def sync_daily_report_from_snapshot(
    db_path: Path | None = None,
    sync_file: Path | None = None,
) -> dict[str, Any] | None:
    """Auto-upsert today's Daily Report row from snapshot while preserving manual fields."""
    snap = load_erp_snapshot(sync_file)
    snap_date = str(snap.get("snapshot_date") or "").strip()
    conv = snap.get("whatsapp_conversations_1d")
    orders = snap.get("dms_orders_1d")
    if not snap_date or (conv is None and orders is None):
        return None

    existing_rows = list_daily_reports(
        date_from=snap_date, date_to=snap_date, limit=1, db_path=db_path
    )
    if existing_rows:
        payload = dict(existing_rows[0])
        if orders is not None:
            payload["orders_count"] = int(orders)
        if conv is not None:
            payload["conversations_count"] = int(conv)
        payload["is_sample"] = 0
    else:
        payload = {
            "report_date": snap_date,
            "orders_count": int(orders or 0),
            "conversations_count": int(conv or 0),
            "is_sample": 0,
        }
    return upsert_daily_report(payload, db_path=db_path)


def run_local_sync(
    import_inbox_fn: Any,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    inbox_dir: Path | None = None,
    sync_file: Path | None = None,
    pull_erp: bool = False,
    target_date: str | None = None,
) -> dict[str, Any]:
    imported = import_inbox_fn(
        db_path or (DATA_DIR / "laundry_hub.db"),
        uploads_dir or UPLOADS_DIR,
        inbox_dir or INBOX_DIR,
    )
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sel_date = (target_date or date.today().isoformat()).strip()[:10]
    save_erp_snapshot({"last_local_sync_at": now_str, "snapshot_date": sel_date}, sync_file=sync_file)

    erp_pull_note = ""
    if pull_erp:
        readiness = check_connector_readiness()
        if readiness["playwright_installed"] and readiness["playwright_profile_ready"]:
            try:
                from backend.playwright_sync import pull_dilmun_snapshot

                fresh = pull_dilmun_snapshot(headless=True, target_date=sel_date)
                wa_ok = bool(fresh.get("whatsapp_connected"))
                dms_ok = bool(fresh.get("dms_connected"))
                if wa_ok and dms_ok:
                    erp_pull_note = f"Live sync ({sel_date}) from WhatsApp & DMS completed ✓"
                elif wa_ok and not dms_ok:
                    erp_pull_note = f"WhatsApp synced ({sel_date}) ✓ · DMS session expired (click Login Browser)."
                elif dms_ok and not wa_ok:
                    erp_pull_note = f"DMS synced ({sel_date}) ✓ · WhatsApp session expired (click Login Browser)."
                else:
                    erp_pull_note = "Sessions expired (redirected to login). Click Login Browser & check Remember Me."
            except Exception as exc:
                erp_pull_note = f"Live ERP pull skipped: {exc}"
        elif readiness["playwright_installed"]:
            erp_pull_note = "Browser profile not logged in yet. Click Login Browser once."

    auto_daily = sync_daily_report_from_snapshot(db_path=db_path, sync_file=sync_file)
    status = get_sync_status(db_path=db_path, inbox_dir=inbox_dir, sync_file=sync_file)
    status["imported_inbox_count"] = len(imported)
    status["synced_at"] = now_str
    status["target_date"] = sel_date
    status["erp_pull_note"] = erp_pull_note
    status["daily_auto_updated"] = bool(auto_daily)
    status["synced_daily_report"] = auto_daily
    return status
