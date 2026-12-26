"""1991 Laundry — 24/7 Telegram Employee & Approval Bot.

Runs locally using `requests` against the official Telegram Bot API (zero extra heavy SDKs).
Never stores passwords or logs the bot token. Config lives locally in `data/telegram_config.json`.

Features:
- Periodic proactive check (default every 30 min) for:
  * Damage & Loss overdue / critical / angry follow-up alerts
  * Daily Report reminder & ready-to-copy WhatsApp draft
  * Dilmun ERP snapshot readiness (Untagged >= 300 -> Tag 111+, Campaign 120+ reminder)
  * Optional live Playwright read-only sync if installed & logged in
- Inline Telegram Approval Buttons (Approve / Skip / Snooze) — NEVER sends WhatsApp
  messages, assigns tags, or launches campaigns without explicit owner confirmation.
- Send any complaint text (or photo + caption) on Telegram to log directly into Damage & Loss!
"""
from __future__ import annotations

import base64
import getpass
import json
import os
import platform
import re
import socket
import sys
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from app import import_inbox_folder
from backend.db import (
    DATA_DIR,
    DEFAULT_DB_PATH,
    INBOX_DIR,
    UPLOADS_DIR,
    create_case,
    delete_case,
    init_db,
    list_cases,
    list_daily_reports,
    upsert_daily_report,
)
from backend.erp_sync import get_sync_status, load_erp_snapshot, run_local_sync
from backend.parser import parse_daily_report_text, parse_random_complaint
from backend.playwright_sync import (
    DEFAULT_STORAGE_STATE,
    create_scheduled_campaign,
    import_storage_state,
    inspect_campaigns_and_tags,
    is_erp_connector_ready,
    is_playwright_installed,
    preview_campaign_setup,
    pull_daily_report_signals,
    pull_dilmun_snapshot,
    pull_inbox_actionable_chats,
    pull_unread_inbox_preview,
    send_whatsapp_inbox_reply,
)

# Per-user short-term conversation memory for true multi-turn AI Agent behavior
CHAT_HISTORY: dict[str, list[dict[str, str]]] = {}
MAX_HISTORY_TURNS = 14

INBOX_STATE_PATH = DATA_DIR / "telegram_inbox_state.json"
PENDING_WA_DRAFTS_PATH = DATA_DIR / "pending_wa_drafts.json"
PENDING_CAMPAIGNS_PATH = DATA_DIR / "pending_campaigns.json"


def _load_json_store(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default)
    except (OSError, ValueError):
        return dict(default)


def _save_json_store(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _save_wa_draft(
    tg_chat_id: str | int,
    conv_id: int | None,
    phone: str,
    customer_name: str,
    bahraini_message: str,
) -> dict[str, Any]:
    store = _load_json_store(PENDING_WA_DRAFTS_PATH, {"drafts": {}, "active_by_chat": {}})
    draft_id = uuid.uuid4().hex[:8]
    draft = {
        "draft_id": draft_id,
        "tg_chat_id": str(tg_chat_id),
        "conv_id": conv_id,
        "phone": str(phone or "").strip(),
        "customer_name": str(customer_name or "عميل").strip(),
        "message": str(bahraini_message or "").strip(),
        "status": "pending",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    store.setdefault("drafts", {})[draft_id] = draft
    store.setdefault("active_by_chat", {})[str(tg_chat_id)] = draft_id
    # Keep last 40 drafts to avoid unbounded growth
    if len(store["drafts"]) > 40:
        for old_k in list(store["drafts"].keys())[:-40]:
            store["drafts"].pop(old_k, None)
    _save_json_store(PENDING_WA_DRAFTS_PATH, store)
    return draft


def _get_active_wa_draft(tg_chat_id: str | int) -> dict[str, Any] | None:
    store = _load_json_store(PENDING_WA_DRAFTS_PATH, {"drafts": {}, "active_by_chat": {}})
    did = store.get("active_by_chat", {}).get(str(tg_chat_id))
    if not did:
        return None
    d = store.get("drafts", {}).get(did)
    if d and d.get("status") == "pending":
        return d
    return None


def _save_campaign_draft(
    tg_chat_id: str | int,
    campaign_name: str,
    tag_name: str,
    sender: str,
    template_name: str,
    schedule_date: str,
    schedule_time: str,
    matched_recipients: int,
) -> dict[str, Any]:
    store = _load_json_store(PENDING_CAMPAIGNS_PATH, {"campaigns": {}})
    cid = uuid.uuid4().hex[:8]
    item = {
        "camp_draft_id": cid,
        "tg_chat_id": str(tg_chat_id),
        "campaign_name": str(campaign_name).strip(),
        "tag_name": str(tag_name).strip(),
        "sender": str(sender).strip(),
        "template_name": str(template_name).strip(),
        "schedule_date": str(schedule_date).strip(),
        "schedule_time": str(schedule_time).strip() or "07:30",
        "matched_recipients": int(matched_recipients or 0),
        "status": "pending",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    store.setdefault("campaigns", {})[cid] = item
    _save_json_store(PENDING_CAMPAIGNS_PATH, store)
    return item

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CONFIG_PATH = DATA_DIR / "telegram_config.json"


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def interactive_setup() -> None:
    print("========================================================")
    print("  1991 Laundry — Telegram Bot Local Setup")
    print("========================================================")
    print("1) Open Telegram -> @BotFather -> /newbot")
    print("2) Copy the HTTP API token and paste it below (saved locally only).")
    print("")
    token = getpass.getpass("Paste Bot Token (input hidden): ").strip()
    if not token or ":" not in token:
        print("Invalid bot token format. Setup cancelled.")
        sys.exit(1)

    interval_raw = input("Check interval in minutes [default 30]: ").strip()
    try:
        interval = max(5, int(interval_raw)) if interval_raw else 30
    except ValueError:
        interval = 30

    # Verify token via getMe without printing the token
    resp = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=15)
    info = resp.json()
    if not info.get("ok"):
        print("Telegram rejected the token. Please double-check it in @BotFather.")
        sys.exit(1)

    bot_username = info["result"].get("username", "")
    save_config(
        {
            "bot_token": token,
            "chat_id": "",
            "bot_username": bot_username,
            "check_interval_minutes": interval,
            "enabled_auto_playwright_sync": False,
        }
    )
    print(f"\n[OK] Connected to @{bot_username}!")
    print("Now run start_telegram_bot.bat and send /start to your bot on Telegram.")
    print("The very first /start message will lock the bot to your personal account.")


class TelegramAPI:
    def __init__(self, token: str) -> None:
        self.base = f"https://api.telegram.org/bot{token}"
        self.file_base = f"https://api.telegram.org/file/bot{token}"

    def call(self, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> dict[str, Any]:
        resp = requests.post(f"{self.base}/{method}", json=payload or {}, timeout=timeout)
        return resp.json()

    def send_message(
        self,
        chat_id: str | int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return self.call("sendMessage", payload)

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def edit_message(self, chat_id: str | int, message_id: int, text: str) -> None:
        self.call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})

    def delete_message(self, chat_id: str | int, message_id: int) -> None:
        self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def download_photo(self, file_id: str, dest_dir: Path) -> str:
        info = self.call("getFile", {"file_id": file_id})
        file_path = info.get("result", {}).get("file_path")
        if not file_path:
            return ""
        ext = Path(file_path).suffix or ".jpg"
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = f"tg_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}{ext}"
        dest = dest_dir / fname
        r = requests.get(f"{self.file_base}/{file_path}", timeout=30)
        r.raise_for_status()
        dest.write_bytes(r.content)
        return f"uploads/{fname}"

    def download_file_bytes(self, file_id: str) -> tuple[bytes, str]:
        info = self.call("getFile", {"file_id": file_id})
        file_path = info.get("result", {}).get("file_path")
        if not file_path:
            raise RuntimeError("Could not resolve Telegram file path.")
        r = requests.get(f"{self.file_base}/{file_path}", timeout=45)
        r.raise_for_status()
        return r.content, file_path


def get_gemini_api_key(cfg: dict[str, Any] | None = None) -> str:
    data = cfg if cfg is not None else load_config()
    return str(data.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()


def transcribe_audio_with_gemini(
    audio_bytes: bytes, mime_type: str, api_key: str
) -> str:
    """Transcribe Telegram voice/audio using Gemini Interactions API (Egyptian Arabic + English)."""
    b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
    prompt = (
        "فرّغ الرسالة الصوتية دي بدقة تامة زي ما اتقالت بالضبط (المتحدث غالباً بيتكلم باللهجة المصرية أو الإنجليزي "
        "أو خليط بينهم). لو ذكر مصطلحات شغل مغسلة زي orders, conversations, re-service, old refix, wipes, "
        "offers, shoes, pending, status, daily report, BHD أو أرقام وتليفونات، اكتبها واضحة بالأرقام الإنجليزية (0-9). "
        "رجّع النص المفرّغ بس من غير أي شرح إضافي."
    )
    resp = requests.post(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Api-Revision": "2026-05-20",
        },
        json={
            "model": "gemini-3.5-flash-lite",
            "input": [
                {"type": "text", "text": prompt},
                {"type": "audio", "data": b64_audio, "mime_type": mime_type},
            ],
        },
        timeout=60,
    )
    data = resp.json()
    if resp.status_code >= 400 or data.get("error"):
        err_msg = (data.get("error") or {}).get("message") or f"HTTP {resp.status_code}"
        raise RuntimeError(f"Gemini transcription failed: {err_msg}")

    texts: list[str] = []
    for step in data.get("steps") or []:
        if step.get("type") == "model_output":
            for part in step.get("content") or []:
                if part.get("type") == "text" and part.get("text"):
                    texts.append(part["text"].strip())
    if not texts and data.get("outputs"):
        for out in reversed(data["outputs"]):
            if out.get("text"):
                texts.append(str(out["text"]).strip())
                break
    return " ".join(texts).strip()


def interactive_voice_setup() -> None:
    print("========================================================")
    print("  1991 Laundry — Voice Support Setup (Gemini API)")
    print("========================================================")
    print("1) Get a free Gemini API key from Google AI Studio:")
    print("   https://aistudio.google.com/apikey")
    print("2) Paste it below (saved locally in data/telegram_config.json only).")
    print("")
    key = getpass.getpass("Paste Gemini API Key (input hidden): ").strip()
    if not key:
        print("No key entered. Cancelled.")
        sys.exit(1)
    cfg = load_config()
    cfg["gemini_api_key"] = key
    save_config(cfg)
    print("\n[OK] Gemini voice transcription enabled for Egyptian Arabic & English!")
    print("Restart start_telegram_bot.bat (or the running bot) and send a voice note.")


def build_status_message() -> str:
    st = get_sync_status()
    k = st["damage_kpis"]
    s = st["snapshot"]
    daily_ok = "Saved ✓" if st["today_daily_report"] else "Not saved yet"

    lines = [
        "1991 Laundry — Status Report",
        "------------------------",
        f"Damage & Loss Open: {k['open_total']} (Overdue >21d: {k['sla_overdue_open']}, Critical: {k['sla_critical_open']})",
        f"Priority Follow-up: Angry {k['angry_open']} | Need Call {k['followup_open']}",
        f"Total Cost: {k['total_cost_formatted']}",
        "",
        f"Today Daily Report ({st['today_iso']}): {daily_ok}",
        f"Inbox Pending Files: {st['inbox_pending_count']}",
        "",
        f"WhatsApp 1d Conversations: {s.get('whatsapp_conversations_1d') if s.get('whatsapp_conversations_1d') is not None else '—'}",
        f"Untagged: {s.get('whatsapp_untagged_count') if s.get('whatsapp_untagged_count') is not None else '—'} | Next Tag: {s.get('next_tag') or '—'}",
        f"Latest Campaign: {s.get('latest_campaign') or '—'} -> Next: {s.get('next_campaign') or '—'}",
        f"DMS Orders Today: {s.get('dms_orders_1d') if s.get('dms_orders_1d') is not None else 'Login needed'}",
        "",
        "Commands: /status /alerts /daily /tasks /sync",
    ]
    return "\n".join(lines)


def build_alerts_message() -> str:
    res = list_cases({"statuses": "open", "sort_by": "sla_urgency"})
    urgent = [c for c in res["cases"] if c["sla_level"] in ("overdue", "critical", "warning") or c["is_angry"]]
    if not urgent:
        return "لا توجد حالات متأخرة أو عملاء متضايقين حالياً."
    lines = ["1991 Laundry — Urgent Follow-up Alerts:"]
    for c in urgent[:10]:
        flags = []
        if c["is_angry"]:
            flags.append("Angry")
        if c["needs_followup"]:
            flags.append("Call")
        flag_txt = f" [{', '.join(flags)}]" if flags else ""
        lines.append(
            f"- {c['case_number']} | {c['customer_name']} ({c['customer_phone'] or '—'}) | {c['sla_label']}{flag_txt}"
        )
    return "\n".join(lines)


def build_daily_message(target_date: str | None = None) -> str:
    sel_date = (target_date or date.today().isoformat()).strip()[:10]
    rows = list_daily_reports(date_from=sel_date, date_to=sel_date, limit=1)
    if rows:
        r = rows[0]
        return (
            f"👔 نسخة المدير ({r['date_dmy']} - {r['weekday_ar']}):\n"
            f"{r['whatsapp_text']}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{r['detailed_text']}"
        )
    snap = load_erp_snapshot()
    conv = snap.get("whatsapp_conversations_1d") if snap.get("snapshot_date") == sel_date else None
    orders = snap.get("dms_orders_1d") if snap.get("snapshot_date") == sel_date else None
    return (
        f"تقرير يوم {sel_date} لسه ما اتحفظش بأرقام كاملة.\n"
        f"آخر أرقام مسحوبة لنفس اليوم: orders={orders if orders is not None else '—'}, conversations={conv if conv is not None else '—'}\n\n"
        "ابعتلي أرقام اليوم أو قولّي «اعمل استخراج كامل ليوم " + sel_date + "» عشان أسحبه من Dilmun ERP."
    )


def _call_gemini_text(prompt: str, api_key: str, timeout: int = 25) -> str:
    resp = requests.post(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "Api-Revision": "2026-05-20",
        },
        json={
            "model": "gemini-3.5-flash-lite",
            "input": [{"type": "text", "text": prompt}],
        },
        timeout=timeout,
    )
    data = resp.json()
    if resp.status_code >= 400 or data.get("error"):
        raise RuntimeError((data.get("error") or {}).get("message") or f"HTTP {resp.status_code}")
    texts: list[str] = []
    for step in data.get("steps") or []:
        if step.get("type") == "model_output":
            for part in step.get("content") or []:
                if part.get("type") == "text" and part.get("text"):
                    texts.append(part["text"].strip())
    if not texts and data.get("outputs"):
        for out in reversed(data["outputs"]):
            if out.get("text"):
                texts.append(str(out["text"]).strip())
                break
    return " ".join(texts).strip()


def _append_history(chat_id: str | int, role: str, text: str) -> None:
    key = str(chat_id)
    hist = CHAT_HISTORY.setdefault(key, [])
    hist.append({"role": role, "text": str(text or "")[:1200]})
    if len(hist) > MAX_HISTORY_TURNS:
        CHAT_HISTORY[key] = hist[-MAX_HISTORY_TURNS:]


def _execute_agent_tool(
    tool: str,
    args: dict[str, Any],
    chat_id: str | int = "",
    photo_rel: str = "",
) -> dict[str, Any]:
    """Execute one real 1991 Laundry tool and return structured JSON result."""
    today_iso = date.today().isoformat()
    if tool == "get_status":
        st = get_sync_status()
        return {
            "today_iso": st["today_iso"],
            "damage_kpis": st["damage_kpis"],
            "today_daily_saved": bool(st["today_daily_report"]),
            "inbox_pending": st["inbox_pending_count"],
            "snapshot": st["snapshot"],
        }

    if tool == "get_daily_report":
        sel_d = str(args.get("date") or today_iso).strip()[:10]
        rows = list_daily_reports(date_from=sel_d, date_to=sel_d, limit=1)
        if rows:
            r = rows[0]
            return {
                "found": True,
                "report_date": r["report_date"],
                "date_dmy": r["date_dmy"],
                "weekday_ar": r["weekday_ar"],
                "manager_whatsapp_text": r["whatsapp_text"],
                "my_detailed_text": r["detailed_text"],
                "complaint_summary": r.get("complaint_summary", ""),
                "details": r.get("details") or {},
            }
        recent = list_daily_reports(limit=5)
        return {
            "found": False,
            "date": sel_d,
            "recent_saved_dates": [r["report_date"] for r in recent],
        }

    if tool == "update_daily_report":
        sel_d = str(args.get("date") or today_iso).strip()[:10]
        existing = list_daily_reports(date_from=sel_d, date_to=sel_d, limit=1)
        payload = dict(existing[0]) if existing else {"report_date": sel_d}
        mapping = {
            "orders": "orders_count",
            "orders_count": "orders_count",
            "conversations": "conversations_count",
            "conversations_count": "conversations_count",
            "reservice": "reservice_count",
            "reservice_count": "reservice_count",
            "refix": "refix_count",
            "refix_count": "refix_count",
            "refix_is_old": "refix_is_old",
            "other_complaints": "other_complaints",
            "complaint_summary": "complaint_summary",
            "wipes": "wipes_inquiries",
            "wipes_inquiries": "wipes_inquiries",
            "offers": "offers_inquiries",
            "offers_inquiries": "offers_inquiries",
            "numbers": "contact_numbers",
            "contact_numbers": "contact_numbers",
        }
        for k, v in (args or {}).items():
            if k in mapping and v is not None:
                payload[mapping[k]] = v
        payload["is_sample"] = 0
        payload["report_date"] = sel_d
        saved = upsert_daily_report(payload)
        return {
            "saved": True,
            "report_date": saved["report_date"],
            "manager_whatsapp_text": saved["whatsapp_text"],
            "my_detailed_text": saved["detailed_text"],
        }

    if tool == "auto_extract_day":
        sel_d = str(args.get("date") or today_iso).strip()[:10]
        tag = str(args.get("campaign_tag") or "").strip() or None
        sig = pull_daily_report_signals(target_date=sel_d, campaign_tag=tag, headless=True)
        if not sig.get("connected"):
            return {"ok": False, "error": sig.get("error") or "Sessions expired. Click Login Browser once."}
        existing = list_daily_reports(date_from=sel_d, date_to=sel_d, limit=1)
        base = dict(existing[0]) if existing else {"report_date": sel_d}
        match = sig.get("match") or {}
        if sig.get("orders_count") is not None:
            base["orders_count"] = sig["orders_count"]
        if sig.get("conversations_count") is not None:
            base["conversations_count"] = sig["conversations_count"]
        base["wipes_inquiries"] = sig.get("wipes_inquiries", 0)
        base["reservice_count"] = sig.get("reservice_count", 0)
        base["refix_count"] = sig.get("refix_count", 0)
        base["other_complaints"] = sig.get("other_complaints", 0)
        base["complaint_summary"] = sig.get("complaint_summary", "")
        base["offers_inquiries"] = match.get("offers_count", 0)
        base["contact_numbers"] = match.get("numbers_text", "")
        base["details"] = {
            "signal_details": sig.get("signal_details") or [],
            "campaign_breakdown": match.get("campaign_breakdown") or [],
        }
        base["is_sample"] = 0
        saved = upsert_daily_report(base)
        return {
            "ok": True,
            "report_date": saved["report_date"],
            "manager_whatsapp_text": saved["whatsapp_text"],
            "my_detailed_text": saved["detailed_text"],
            "signals": {
                "scanned_inbound_chats": sig.get("scanned_inbound_chats", 0),
                "campaign_breakdown": match.get("campaign_breakdown") or [],
                "signal_details": sig.get("signal_details") or [],
                "notes": sig.get("notes") or [],
            },
        }

    if tool == "list_cases":
        st_filter = str(args.get("status") or "open")
        urgent_only = bool(args.get("urgent_only"))
        res = list_cases({"statuses": st_filter, "sort_by": "sla_urgency"})
        rows = res["cases"]
        if urgent_only:
            rows = [c for c in rows if c["sla_level"] in ("overdue", "critical", "warning") or c["is_angry"]]
        compact = [
            {
                "case_number": c["case_number"],
                "customer_name": c["customer_name"],
                "phone": c["customer_phone"],
                "item": c["item_description"],
                "issue": c["issue_label"],
                "status": c["status"],
                "limit_21d": c["sla_label"],
                "angry": bool(c["is_angry"]),
                "cost_bhd": c["cost_bhd_formatted"],
            }
            for c in rows[:10]
        ]
        return {"count": len(rows), "cases": compact}

    if tool == "add_damage_case":
        raw_t = str(args.get("raw_text") or "").strip()
        if not raw_t and not photo_rel:
            return {"ok": False, "error": "Complaint text or photo required."}
        parsed_c = parse_random_complaint(raw_t or "شكوى واردة مع صورة")
        if photo_rel:
            parsed_c["after_image"] = photo_rel
        created = create_case(parsed_c)
        return {
            "ok": True,
            "case_number": created["case_number"],
            "customer_name": created["customer_name"],
            "phone": created["customer_phone"],
            "item": created["item_description"],
            "issue": created["issue_label"],
            "limit_21d": created["sla_label"],
        }

    if tool == "delete_damage_case":
        ref = str(args.get("case_ref") or "last").strip()
        if ref.lower() == "last":
            cases = list_cases({"sort_by": "newest"})["cases"]
            if not cases:
                return {"ok": False, "error": "No cases exist."}
            target = cases[0]
            delete_case(target["id"])
            return {"ok": True, "deleted": target["case_number"], "customer_name": target["customer_name"]}
        ok = delete_case(ref)
        return {"ok": ok, "deleted": ref if ok else None}

    if tool in ("check_unread_inbox", "get_inbox_messages"):
        filt = str(args.get("filter") or "needs_reply").strip()
        sq = str(args.get("search") or "").strip()
        return pull_inbox_actionable_chats(limit=8, filter_mode=filt, search_query=sq, headless=True)

    if tool == "draft_whatsapp_reply":
        conv_raw = args.get("conv_id")
        conv_id = int(conv_raw) if str(conv_raw or "").isdigit() else None
        phone = str(args.get("phone") or "").strip()
        cname = str(args.get("customer_name") or "عميل").strip()
        bh_msg = str(args.get("bahraini_message") or "").strip()
        if not bh_msg or (not conv_id and not phone):
            return {"ok": False, "error": "محتاج conv_id أو phone ونص الرسالة بالبحريني."}
        draft = _save_wa_draft(chat_id, conv_id, phone, cname, bh_msg)
        return {
            "ok": True,
            "draft": draft,
            "_reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": "✅ موافق — ابعت للعميل", "callback_data": f"send_wa_{draft['draft_id']}"},
                        {"text": "❌ إلغاء المسودة", "callback_data": f"cancel_wa_{draft['draft_id']}"},
                    ]
                ]
            },
        }

    if tool == "inspect_campaigns_and_tags":
        return inspect_campaigns_and_tags(headless=True)

    if tool == "draft_campaign":
        cname = str(args.get("campaign_name") or "").strip()
        tname = str(args.get("tag_name") or "").strip()
        sender = str(args.get("sender") or "97336366777").strip()
        tpl = str(args.get("template_name") or "campaign_the_absence_was_long").strip()
        sdate = str(args.get("schedule_date") or (date.today() + timedelta(days=1)).isoformat()).strip()
        stime = str(args.get("schedule_time") or "07:30").strip()
        if not cname or not tname:
            return {"ok": False, "error": "محتاج اسم الحملة (مثلاً 120) والتاج المستهدف (مثلاً 110)."}
        prev = preview_campaign_setup(cname, tname, sender=sender, template_name=tpl, headless=True)
        if not prev.get("ok"):
            return prev
        cdraft = _save_campaign_draft(
            chat_id,
            cname,
            tname,
            sender,
            tpl,
            sdate,
            stime,
            prev.get("matched_recipients", 0),
        )
        return {
            "ok": True,
            "campaign_draft": cdraft,
            "_reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": "✅ موافق — أنشئ وجدول الحملة", "callback_data": f"launch_camp_{cdraft['camp_draft_id']}"},
                        {"text": "❌ إلغاء", "callback_data": f"cancel_camp_{cdraft['camp_draft_id']}"},
                    ]
                ]
            },
        }

    if tool == "get_pending_tasks":
        txt, _ = build_tasks_approval_message()
        return {"tasks_text": txt}

    return {"error": f"Unknown tool: {tool}"}


def run_ai_agent(
    api: TelegramAPI,
    chat_id: str | int,
    user_text: str,
    api_key: str,
    photo_rel: str = "",
) -> tuple[str, dict[str, Any] | None]:
    """True multi-turn AI Agent loop with memory, live tools, and inline approval cards."""
    today_iso = date.today().isoformat()
    yest_iso = (date.today() - timedelta(days=1)).isoformat()
    tomorrow_iso = (date.today() + timedelta(days=1)).isoformat()
    _append_history(chat_id, "user", user_text + (" [attached photo]" if photo_rel else ""))

    active_draft = _get_active_wa_draft(chat_id)
    active_draft_blob = (
        f"مسودة رد واتساب نشطة حالياً بانتظار موافقة/تعديل حازم:\n"
        f"conv_id={active_draft['conv_id']}, customer={active_draft['customer_name']} ({active_draft['phone']})\n"
        f"الرسالة الحالية: {active_draft['message']}\n"
        "(لو حازم طلب تعديل عليها بالمصري أو فويس، عدّلها باللهجة البحرينية واستدعي draft_whatsapp_reply تاني بالنسخة الجديدة!)"
        if active_draft
        else "(لا توجد مسودة رد واتساب معلقة حالياً)"
    )

    system_prompt = (
        f"أنت المساعد الذكي والشخصي لحازم في إدارة خدمة عملاء مغسلة **1991 Laundry** بالبحرين (@1991cleaning).\n"
        f"تاريخ اليوم: {today_iso} | أمس: {yest_iso} | بكرة: {tomorrow_iso}.\n"
        "اتكلم مع حازم بطريقة طبيعية، ودودة، وذكية زي زميل/مساعد شاطر باللهجة **المصرية + المصطلحات الإنجليزي** "
        "(orders, conversations, re-service, refix, old refix, wipes, offers, Damage & Loss, BHD).\n\n"
        "قواعد أمان وشغل صارمة:\n"
        "1) ممنوع تماماً تضيف Case في Damage & Loss إلا لو حازم فعلاً بيبلغ عن شكوى عميل (تلف/فقدان جوتي أو ملابس).\n"
        "2) ممنوع ترسل أي رسالة واتساب لعميل أو تنشئ حملة بدون موافقة حازم عبر أزرار الموافقة — أدواتك بتعمل **مسودة (Draft)** بس!\n"
        "3) لما حازم يطلب التقرير اليومي (`get_daily_report` أو `auto_extract_day`): اعرض له **النسختين بوضوح**:\n"
        "   - **👔 نسخة المدير (جاهزة للنسخ)** (`manager_whatsapp_text` — فيها سبب مختصر للشكاوى والـ refix لو موجود)\n"
        "   - **🔍 نسختك التفصيلية** (`my_detailed_text` — فيها أرقام العملاء ونص كل شكوى وتفاصيل العروض)\n"
        "4) **نظام الرد على عملاء الواتساب باللهجة البحرينية**:\n"
        "   - لما حازم يقولك شوف الرسايل الجديدة أو مين محتاج رد -> استخدم `get_inbox_messages` ولخّص له كل عميل (الاسم، الرقم، رقم الشات #conv_id، قال إيه بالظبط، وملخص هو عايز إيه).\n"
        "   - لما حازم يقولك بالمصري (كتابة أو فويس) ترد بإيه على عميل معين (أو يطلب تعديل المسودة الحالية) -> حوّل كلامه لرسالة **ودودة واحترافية باللهجة البحرينية الأصيلة** المناسبة لـ 1991 Laundry "
        "(مثل: هلا والله أخوي/أختي، ولا يهمك/يهمج، حقك/حقج علينا، الجوتي، بنطرش لك المندوب، فالك طيب 💙) واستدعي `draft_whatsapp_reply` عشان تظهر له المسودة مع أزرار الموافقة/الإلغاء.\n"
        "5) **نظام الحملات (`Campaigns`)**:\n"
        "   - لما حازم يسأل عن الحملات أو الـ untagged -> استخدم `inspect_campaigns_and_tags` واشرح له الوضع الحقيقي.\n"
        "   - لما يطلب تجهيز/إنشاء حملة جديدة -> استخدم `draft_campaign` (بيتحقق من العدد الفعلي الأول بدون إطلاق الحملة ويعرض له بطاقة الموافقة).\n\n"
        f"=== حالة المسودة النشطة ===\n{active_draft_blob}\n\n"
        "الأدوات المتاحة:\n"
        '- `get_status` {} -> ملخص الداشبورد وDilmun ERP.\n'
        '- `get_daily_report` {"date": "YYYY-MM-DD"} -> عرض النسختين (نسخة المدير + نسختك التفصيلية) ليوم معين.\n'
        '- `update_daily_report` {"date": "YYYY-MM-DD", "orders": N, "conversations": N, "reservice": N, "refix": N, "refix_is_old": 0|1, "other_complaints": N, "complaint_summary": "...", "wipes": N, "offers": N, "numbers": "..."} -> تعديل وحفظ يوم.\n'
        '- `auto_extract_day` {"date": "YYYY-MM-DD", "campaign_tag": ""} -> استخراج لايف كامل من الموقعين وحفظ النسختين.\n'
        '- `get_inbox_messages` {"filter": "needs_reply|unread|recent", "search": ""} -> قراءة رسايل عملاء الواتساب الفعلية مع الاسم والرقم ورقم الشات.\n'
        '- `draft_whatsapp_reply` {"conv_id": 12525, "phone": "97335163929", "customer_name": "...", "bahraini_message": "..."} -> تجهيز مسودة رد باللهجة البحرينية وعرضها للموافقة (لا يرسل للعميل قبل ضغط الزر).\n'
        '- `inspect_campaigns_and_tags` {} -> فحص الحملات الأخيرة والتاجات المتاحة وعدد الـ untagged.\n'
        '- `draft_campaign` {"campaign_name": "120", "tag_name": "110", "sender": "97336366777", "template_name": "campaign_the_absence_was_long", "schedule_date": "YYYY-MM-DD", "schedule_time": "07:30"} -> معاينة العدد الفعلي وتجهيز بطاقة موافقة لإنشاء الحملة.\n'
        '- `list_cases` {"status": "open|all|closed", "urgent_only": false|true} -> عرض حالات Damage & Loss.\n'
        '- `add_damage_case` {"raw_text": "..."} -> **فقط** لشكاوى التلف والفقدان الحقيقية.\n'
        '- `delete_damage_case` {"case_ref": "CASE-001|last"} -> حذف حالة.\n'
        '- `get_pending_tasks` {} -> المهام المعلقة للموافقة.\n\n'
        "رجّع JSON **فقط** (بدون markdown أو كلام بره الـ JSON) بواحدة من الصيغتين:\n"
        '1) لتنفيذ أداة: {"action": "tool", "tool": "اسم_الأداة", "args": {...}}\n'
        '2) للرد النهائي على حازم: {"action": "reply", "text": "ردك الطبيعي والذكي"}'
    )

    history = CHAT_HISTORY.get(str(chat_id), [])
    scratch: list[str] = []
    pending_markup: dict[str, Any] | None = None

    for step_idx in range(4):
        hist_blob = "\n".join(f"{m['role']}: {m['text']}" for m in history)
        tools_blob = "\n".join(scratch) if scratch else "(لا توجد أدوات نُفّذت في هذا الطلب بعد)"
        full_prompt = (
            f"{system_prompt}\n\n"
            f"=== المحادثة الأخيرة ===\n{hist_blob}\n\n"
            f"=== نتائج الأدوات في هذه الخطوة ===\n{tools_blob}\n\n"
            "قرر الخطوة التالية وأرجع JSON فقط:"
        )
        raw_out = _call_gemini_text(full_prompt, api_key, timeout=30)
        m = re.search(r"\{.*\}", raw_out, re.DOTALL)
        if not m:
            final_text = raw_out.strip() or "حصل لبس بسيط، ممكن تعيد طلبك؟"
            _append_history(chat_id, "assistant", final_text)
            return final_text, pending_markup

        try:
            decision = json.loads(m.group(0))
        except ValueError:
            final_text = raw_out.strip()
            _append_history(chat_id, "assistant", final_text)
            return final_text, pending_markup

        if decision.get("action") == "tool" and decision.get("tool"):
            tname = str(decision["tool"]).strip()
            targs = decision.get("args") if isinstance(decision.get("args"), dict) else {}
            if tname in ("auto_extract_day", "get_inbox_messages", "check_unread_inbox", "inspect_campaigns_and_tags", "draft_campaign") and step_idx == 0:
                api.send_message(chat_id, "ثواني بسحب البيانات لايف من الموقع...")
            try:
                tool_res = _execute_agent_tool(tname, targs, chat_id=chat_id, photo_rel=photo_rel)
            except Exception as exc:
                tool_res = {"ok": False, "error": str(exc)}
            if isinstance(tool_res, dict) and tool_res.get("_reply_markup"):
                pending_markup = tool_res.pop("_reply_markup")
            scratch.append(
                f"TOOL {tname}({json.dumps(targs, ensure_ascii=False)}) => "
                f"{json.dumps(tool_res, ensure_ascii=False)[:3600]}"
            )
            continue

        reply_txt = str(decision.get("text") or "").strip() or "تمام يا حازم!"
        _append_history(chat_id, "assistant", reply_txt)
        return reply_txt, pending_markup

    fallback = "نفذت الخطوات بس محتاج أوضّح لك النتيجة — قولي لو عايز تفاصيل أكتر أو /status."
    _append_history(chat_id, "assistant", fallback)
    return fallback, pending_markup


def check_and_notify_new_inbox_messages(
    api: TelegramAPI,
    cfg: dict[str, Any],
    seed_only: bool = False,
) -> None:
    """Poll WhatsApp Inbox via Inertia and notify authorized users about NEW inbound customer messages."""
    if not (cfg.get("enabled_auto_playwright_sync") and is_erp_connector_ready()):
        return
    res = pull_inbox_actionable_chats(limit=8, filter_mode="needs_reply", headless=True)
    if not res.get("connected"):
        return
    chats = res.get("chats") or []
    state = _load_json_store(INBOX_STATE_PATH, {"seen_inbound_ids": []})
    seen: set[int] = {int(x) for x in (state.get("seen_inbound_ids") or []) if str(x).isdigit()}

    new_alerts: list[dict[str, Any]] = []
    for ch in chats:
        mid = ch.get("latest_inbound_id")
        if not isinstance(mid, int):
            continue
        if mid not in seen:
            seen.add(mid)
            if not seed_only and (ch.get("unread_count", 0) > 0 or ch.get("want_to_talk") or ch.get("mode") == "AGENT"):
                # Only alert if the latest message in the thread is from the customer
                rec = ch.get("recent_messages") or []
                if rec and rec[-1].get("from") == "customer":
                    new_alerts.append(ch)

    # Persist latest 400 seen message IDs
    state["seen_inbound_ids"] = sorted(seen)[-400:]
    _save_json_store(INBOX_STATE_PATH, state)

    if seed_only or not new_alerts:
        return

    api_key = get_gemini_api_key(cfg)
    lines = ["📩 رسايل جديدة من عملاء الواتساب محتاجة ردك:\n"]
    for ch in new_alerts[:5]:
        lines.append(
            f"👤 {ch['name']} ({ch['phone']}) — Chat #{ch['conv_id']} [{ch['mode']}]\n"
            f"💬 \"{ch['latest_inbound_text'][:220]}\""
        )
    raw_alert = "\n\n".join(lines)
    if api_key:
        try:
            prompt = (
                "أنت مساعد خدمة عملاء 1991 Laundry. لخّص لحازم بالعربي المصري باختصار كل عميل من الرسايل الجديدة دي عايز إيه بالظبط "
                "(مع ذكر اسمه ورقمه ورقم الشات #conv_id زي ما هما)، وفي الآخر قوله يبعتلك الرد بالمصري (فويس أو كتابة) عشان تصيغه بالبحريني قبل الإرسال:\n\n"
                f"{raw_alert}"
            )
            ai_msg = _call_gemini_text(prompt, api_key, timeout=25)
            if ai_msg:
                raw_alert = ai_msg
        except Exception:
            pass
    else:
        raw_alert += "\n\nابعتلي ردك كتابة أو فويس بالمصري وهصيغهولك باللهجة البحرينية قبل الإرسال."

    for target_uid in sorted(get_allowed_chat_ids(cfg)):
        api.send_message(target_uid, raw_alert)


def summarize_unread_inbox(api: TelegramAPI, chat_id: str | int, api_key: str) -> None:
    api.send_message(chat_id, "جاري فحص رسايل الـ Inbox اللي محتاجة رد...")
    info = pull_inbox_actionable_chats(limit=8, filter_mode="needs_reply", headless=True)
    if not info.get("connected"):
        api.send_message(
            chat_id,
            f"⚠️ مش قادر أفتح الواتساب دلوقتي: {info.get('error', 'Session expired')}\n"
            "افتح الداشبورد ← Synchronize ← Login Browser وسجّل دخول في 1991cleaning.com ثم Open Whatsapp (وفعّل Remember Me).",
        )
        return
    chats = info.get("chats") or []
    if not chats:
        api.send_message(chat_id, "✅ مفيش رسايل عملاء معلقة دلوقتي.")
        return

    blocks: list[str] = []
    for ch in chats[:6]:
        blocks.append(
            f"• {ch['name']} ({ch['phone']}) — Chat #{ch['conv_id']} [{ch['mode']}, unread={ch['unread_count']}]\n"
            f"  آخر رسالة: \"{ch['latest_inbound_text'][:220]}\""
        )
    summary = "📬 عملاء محتاجين متابعة / رد في الـ Inbox:\n\n" + "\n\n".join(blocks)
    if api_key:
        try:
            prompt = (
                "لخّص لحازم بالعربي المصري كل عميل من القائمة دي عايز إيه بالظبط مع الاحتفاظ بالاسم والرقم ورقم الشات #conv_id، "
                "وقوله يبعتلك رد بالمصري (كتابة أو فويس) عشان تصيغه باللهجة البحرينية وتعرضه للموافقة قبل الإرسال:\n\n"
                f"{summary[:3200]}"
            )
            ai_sum = _call_gemini_text(prompt, api_key, timeout=25)
            if ai_sum:
                summary = ai_sum
        except Exception:
            pass
    api.send_message(chat_id, summary)


def build_tasks_approval_message() -> tuple[str, dict[str, Any] | None]:
    st = get_sync_status()
    k = st["damage_kpis"]
    s = st["snapshot"]
    tasks: list[str] = []
    buttons: list[list[dict[str, str]]] = []

    if k["sla_overdue_open"] > 0 or k["angry_open"] > 0:
        tasks.append(f"• {k['sla_overdue_open']} overdue case(s) & {k['angry_open']} angry customer(s) need follow-up.")
        buttons.append([{"text": "📋 عرض الحالات العاجلة", "callback_data": "show_alerts"}])

    if not st["today_daily_report"]:
        conv = s.get("whatsapp_conversations_1d")
        orders = s.get("dms_orders_1d")
        tasks.append(
            f"• Daily Report not saved yet (Synced: conv={conv if conv is not None else '—'}, orders={orders if orders is not None else '—'})."
        )
        if conv is not None:
            buttons.append([
                {"text": "✅ Approve: Save Daily Draft", "callback_data": "approve_daily_draft"},
                {"text": "⏭️ Skip", "callback_data": "skip_task"},
            ])

    untagged = s.get("whatsapp_untagged_count")
    if isinstance(untagged, int) and untagged >= 300:
        next_tag = s.get("next_tag") or "111"
        tasks.append(f"• {untagged} untagged numbers ready — create Tag {next_tag} (batch of 300)?")
        buttons.append([
            {"text": f"✅ Approve Tag {next_tag} Plan", "callback_data": f"approve_tag_{next_tag}"},
            {"text": "⏭️ Skip", "callback_data": "skip_task"},
        ])

    next_camp = s.get("next_campaign") or "120"
    if s.get("latest_campaign"):
        tasks.append(
            f"• Next Campaign #{next_camp} (97336366777 · campaign_the_absence_was_long · 07:30 a.m.) awaits target tag & approval."
        )

    if not tasks:
        return "كل المهام اليومية منظمة ومفيش حاجة معلقة الآن.", None

    msg = "1991 Laundry — Pending Tasks for Your Approval:\n\n" + "\n".join(tasks)
    msg += "\n\n(لن يتم إرسال أي رسالة لعميل أو تعديل Tag أو حملة بدون موافقتك.)"
    markup = {"inline_keyboard": buttons} if buttons else None
    return msg, markup


def handle_text_message(api: TelegramAPI, chat_id: str | int, text: str, photo_rel: str = "") -> None:
    raw = (text or "").strip()
    lower = raw.lower()

    if lower in ("/start", "/help"):
        api.send_message(
            chat_id,
            "أهلاً بيك يا حازم! أنا مساعد 1991 Laundry.\n\n"
            "الأوامر السريعة:\n"
            "/status — ملخص الحالة كلها دلوقتي\n"
            "/alerts — الحالات المتأخرة والعملاء المتضايقين\n"
            "/daily — رسالة الواتساب اليومية (أو /daily 2026-12-25)\n"
            "/inbox — فحص المحادثات غير المقروءة\n"
            "/tasks — المهام المستنية موافقتك (Approve)\n"
            "/sync — مزامنة الداشبورد وinbox وDilmun ERP\n"
            "/cloud — فحص مكان تشغيل البوت (سحابة 24/7 ولا لابتوب)\n\n"
            "وتقدر تكلمني عادي بالمصري أو الإنجليزي (كتابة أو فويس) — ومش هضيف أي Case في Damage & Loss إلا لو الرسالة فعلاً شكوى تلف أو فقدان!",
        )
        return

    if lower == "/status":
        api.send_message(chat_id, build_status_message())
        return

    if lower == "/cloud":
        sys_os = platform.system()
        env_label = "Linux Cloud 24/7 ☁️" if sys_os == "Linux" else f"{sys_os} Laptop 💻"
        snap = load_erp_snapshot()
        api.send_message(
            chat_id,
            f"🖥️ 1991 Laundry Bot Runtime:\n"
            f"• Environment: {env_label}\n"
            f"• Host: {socket.gethostname()}\n"
            f"• Server Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"• WhatsApp Connected: {'Yes ✅' if snap.get('whatsapp_connected') else 'No ⚠️'}\n"
            f"• DMS Connected: {'Yes ✅' if snap.get('dms_connected') else 'No ⚠️'}\n"
            f"• Last ERP Sync: {snap.get('last_erp_sync_at') or '—'}",
        )
        return

    if lower == "/alerts":
        api.send_message(chat_id, build_alerts_message())
        return

    if lower.startswith("/daily"):
        parts = raw.split()
        target_d = parts[1].strip() if len(parts) > 1 else None
        api.send_message(chat_id, build_daily_message(target_d))
        return

    if lower == "/inbox":
        summarize_unread_inbox(api, chat_id, get_gemini_api_key(load_config()))
        return

    if lower == "/tasks":
        msg, markup = build_tasks_approval_message()
        api.send_message(chat_id, msg, reply_markup=markup)
        return

    if lower.startswith("/sync"):
        parts = raw.split()
        target_d = parts[1].strip() if len(parts) > 1 else date.today().isoformat()
        api.send_message(chat_id, f"جاري المزامنة ليوم {target_d}...")
        res = run_local_sync(
            import_inbox_folder,
            DEFAULT_DB_PATH,
            UPLOADS_DIR,
            INBOX_DIR,
            pull_erp=bool(is_erp_connector_ready() and load_config().get("enabled_auto_playwright_sync")),
            target_date=target_d,
        )
        note = f"Imported {res['imported_inbox_count']} file(s) from inbox."
        if res.get("erp_pull_note"):
            note += f"\n{res['erp_pull_note']}"
        if res.get("daily_auto_updated"):
            note += f"\nDaily Report ({target_d}) auto-updated ✓"
        api.send_message(chat_id, f"{note}\n\n{build_status_message()}")
        return

    # Direct numeric Daily Report input (explicit keywords)
    if any(k in lower for k in ("orders ", "conversations ", "wipes ", "offers ")):
        parsed_d = parse_daily_report_text(raw)
        saved = upsert_daily_report(parsed_d)
        api.send_message(
            chat_id,
            f"✅ Saved Daily Report ({saved['date_dmy']}):\n\n{saved['whatsapp_text']}",
        )
        return

    # Photo with empty/complaint caption -> safely add as Damage & Loss case
    if photo_rel and (not raw or any(w in lower for w in ("جوتي", "كوتشي", "تلف", "فقدان", "ضايع", "شكوى", "damage", "lost", "shoe"))):
        parsed_c = parse_random_complaint(raw or "شكوى واردة من تليجرام مع صورة")
        parsed_c["after_image"] = photo_rel
        created = create_case(parsed_c)
        api.send_message(
            chat_id,
            f"✅ تمت إضافة الحالة {created['case_number']}\n"
            f"Customer: {created['customer_name']} ({created['customer_phone'] or '—'})\n"
            f"Item: {created['item_description'] or created['category_label']} | {created['issue_label']}\n"
            f"21-Day Limit: {created['sla_label']}",
        )
        return

    if lower == "/reset":
        CHAT_HISTORY.pop(str(chat_id), None)
        api.send_message(chat_id, "تمام، بدأت محادثة جديدة من الصفر.")
        return

    # Full Conversational AI Agent with Memory & Live Tools
    gemini_key = get_gemini_api_key(load_config())
    if gemini_key and raw:
        try:
            reply_txt, reply_markup = run_ai_agent(api, chat_id, raw, gemini_key, photo_rel=photo_rel)
            api.send_message(chat_id, reply_txt, reply_markup=reply_markup)
            return
        except Exception as exc:
            print(f"[Warn] AI Agent error: {exc}")

    # Safe fallback when Gemini isn't configured or timed out — DO NOT create junk cases!
    api.send_message(
        chat_id,
        "ما فهمتش طلبك بالظبط، وعشان ما أضيفش حاجة بالغلط ما سجلتش أي Case جديدة.\n\n"
        "استخدم واحد من الأوامر دي أو ابعت تفاصيل الشكوى/الأرقام بوضوح:\n"
        "/status — ملخص الحالة\n"
        "/daily — التقرير اليومي (أو /daily 2026-12-25)\n"
        "/inbox — فحص الرسائل غير المقروءة\n"
        "/alerts — الحالات المتأخرة\n"
        "/tasks — المهام المستنية موافقتك\n"
        "/sync — مزامنة (أو /sync 2026-12-25)",
    )


def handle_callback(api: TelegramAPI, cfg: dict[str, Any], cq: dict[str, Any]) -> None:
    cq_id = cq["id"]
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")

    if data == "show_alerts":
        api.answer_callback(cq_id, "Loading alerts...")
        api.send_message(chat_id, build_alerts_message())
        return

    if data == "approve_daily_draft":
        snap = load_erp_snapshot()
        saved = upsert_daily_report(
            {
                "report_date": date.today().isoformat(),
                "orders_count": snap.get("dms_orders_1d") or 0,
                "conversations_count": snap.get("whatsapp_conversations_1d") or 0,
            }
        )
        api.answer_callback(cq_id, "Daily draft saved ✓")
        if chat_id and msg_id:
            api.edit_message(
                chat_id,
                msg_id,
                f"✅ Approved & Saved Daily Draft ({saved['date_dmy']}):\n\n{saved['whatsapp_text']}",
            )
        return

    if data.startswith("approve_tag_"):
        tag_num = data.replace("approve_tag_", "")
        api.answer_callback(cq_id, f"Tag {tag_num} approved")
        if chat_id and msg_id:
            api.edit_message(
                chat_id,
                msg_id,
                f"✅ Approved plan to create Tag {tag_num} (batch of 300 untagged).\n"
                "Open Dilmun ERP / run Browser Agent to execute the tag assignment safely.",
            )
        return

    if data.startswith("send_wa_") or data.startswith("cancel_wa_"):
        draft_id = data.split("_", 2)[-1].strip()
        store = _load_json_store(PENDING_WA_DRAFTS_PATH, {"drafts": {}, "active_by_chat": {}})
        draft = store.get("drafts", {}).get(draft_id)
        if not draft or draft.get("status") != "pending":
            api.answer_callback(cq_id, "المسودة دي منتهية أو اتبعتت قبل كده.")
            return
        if data.startswith("cancel_wa_"):
            draft["status"] = "cancelled"
            if store.get("active_by_chat", {}).get(str(chat_id)) == draft_id:
                store["active_by_chat"].pop(str(chat_id), None)
            _save_json_store(PENDING_WA_DRAFTS_PATH, store)
            api.answer_callback(cq_id, "تم إلغاء المسودة")
            if chat_id and msg_id:
                api.edit_message(chat_id, msg_id, f"❌ تم إلغاء مسودة الرد للعميل {draft['customer_name']} ({draft['phone']}).")
            return
        api.answer_callback(cq_id, "جاري الإرسال للعميل على الواتساب...")
        res = send_whatsapp_inbox_reply(
            conv_id=draft.get("conv_id"),
            phone=draft.get("phone", ""),
            message_text=draft.get("message", ""),
            headless=True,
        )
        if res.get("ok"):
            draft["status"] = "sent"
            draft["sent_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if store.get("active_by_chat", {}).get(str(chat_id)) == draft_id:
                store["active_by_chat"].pop(str(chat_id), None)
            _save_json_store(PENDING_WA_DRAFTS_PATH, store)
            if chat_id and msg_id:
                api.edit_message(
                    chat_id,
                    msg_id,
                    f"✅ تم إرسال الرد على واتساب بنجاح!\n"
                    f"👤 العميل: {draft['customer_name']} ({draft['phone']})\n"
                    f"💬 النص:\n{draft['message']}",
                )
        else:
            api.send_message(
                chat_id,
                f"⚠️ ما قدرتش أبعت الرسالة للعميل ({draft['customer_name']}):\n{res.get('error', 'خطأ غير معروف')}",
            )
        return

    if data.startswith("launch_camp_") or data.startswith("cancel_camp_"):
        cid = data.split("_", 2)[-1].strip()
        store = _load_json_store(PENDING_CAMPAIGNS_PATH, {"campaigns": {}})
        item = store.get("campaigns", {}).get(cid)
        if not item or item.get("status") != "pending":
            api.answer_callback(cq_id, "مسودة الحملة دي منتهية أو اتنفذت قبل كده.")
            return
        if data.startswith("cancel_camp_"):
            item["status"] = "cancelled"
            _save_json_store(PENDING_CAMPAIGNS_PATH, store)
            api.answer_callback(cq_id, "تم إلغاء الحملة")
            if chat_id and msg_id:
                api.edit_message(chat_id, msg_id, f"❌ تم إلغاء إنشاء الحملة #{item['campaign_name']}.")
            return
        api.answer_callback(cq_id, "جاري إنشاء وجدولة الحملة على الموقع...")
        res = create_scheduled_campaign(
            campaign_name=item["campaign_name"],
            tag_name=item["tag_name"],
            schedule_date=item["schedule_date"],
            schedule_time=item["schedule_time"],
            sender=item["sender"],
            template_name=item["template_name"],
            headless=True,
        )
        if res.get("ok"):
            item["status"] = "scheduled"
            item["scheduled_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _save_json_store(PENDING_CAMPAIGNS_PATH, store)
            if chat_id and msg_id:
                api.edit_message(
                    chat_id,
                    msg_id,
                    f"✅ تم إنشاء وجدولة الحملة #{item['campaign_name']} بنجاح!\n"
                    f"• Tag: {item['tag_name']} ({res.get('matched_recipients', item['matched_recipients'])} عميل)\n"
                    f"• Sender: {item['sender']}\n"
                    f"• Template: {item['template_name']}\n"
                    f"• Schedule: {item['schedule_date']} {item['schedule_time']}",
                )
        else:
            api.send_message(
                chat_id,
                f"⚠️ ما قدرتش أجدول الحملة #{item['campaign_name']}:\n{res.get('error', 'خطأ غير معروف')}",
            )
        return

    if data == "skip_task":
        api.answer_callback(cq_id, "Skipped")
        if chat_id and msg_id:
            api.edit_message(chat_id, msg_id, "⏭️ Skipped — no changes made.")
        return

    if data.startswith("allow_user_") or data.startswith("deny_user_"):
        owner_id = str(cfg.get("chat_id") or "").strip()
        if str(chat_id) != owner_id:
            api.answer_callback(cq_id, "Owner only")
            return
        if data.startswith("allow_user_"):
            target_id = data.replace("allow_user_", "").strip()
            allowed = [str(x) for x in (cfg.get("allowed_chat_ids") or [])]
            if target_id and target_id not in allowed and target_id != owner_id:
                allowed.append(target_id)
                cfg["allowed_chat_ids"] = allowed
                save_config(cfg)
            api.answer_callback(cq_id, "تمت إضافة المستخدم ✓")
            if chat_id and msg_id:
                api.edit_message(chat_id, msg_id, f"✅ تمت إضافة المستخدم ({target_id}) بنجاح!")
            if target_id:
                api.send_message(
                    target_id,
                    "✅ تمت الموافقة على دخولك! أهلاً بيك في بوت 1991 Laundry.\n"
                    "ابعت /start عشان تشوف الأوامر المتاحة.",
                )
        else:
            target_id = data.replace("deny_user_", "").strip()
            api.answer_callback(cq_id, "تم الرفض")
            if chat_id and msg_id:
                api.edit_message(chat_id, msg_id, f"❌ تم رفض طلب المستخدم ({target_id}).")
            if target_id:
                api.send_message(target_id, "❌ عذراً، لم تتم الموافقة على طلبك.")
        return

    api.answer_callback(cq_id)


def get_allowed_chat_ids(cfg: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    owner = str(cfg.get("chat_id") or "").strip()
    if owner:
        ids.add(owner)
    for x in cfg.get("allowed_chat_ids") or []:
        sx = str(x).strip()
        if sx:
            ids.add(sx)
    return ids


def run_bot_loop() -> None:
    init_db()
    cfg = load_config()
    token = (cfg.get("bot_token") or "").strip()
    if not token:
        print("Telegram bot not configured yet. Run: python telegram_bot.py --setup")
        sys.exit(1)

    api = TelegramAPI(token)
    owner_chat_id = str(cfg.get("chat_id") or "").strip()
    interval_sec = max(300, int(cfg.get("check_interval_minutes") or 30) * 60)
    inbox_interval_sec = max(180, int(cfg.get("inbox_check_minutes") or 5) * 60)
    last_check = 0.0
    last_inbox_check = 0.0
    inbox_seeded = False
    offset = 0
    pending_requests: set[str] = set()

    print(
        f"1991 Laundry Telegram Bot running (tasks: {interval_sec // 60} min, inbox watch: {inbox_interval_sec // 60} min)..."
    )
    while True:
        try:
            now = time.time()
            # Responsive Inbox new-message watcher (seeds silently on startup so old chats never spam)
            if owner_chat_id and (now - last_inbox_check >= inbox_interval_sec):
                last_inbox_check = now
                try:
                    check_and_notify_new_inbox_messages(api, cfg, seed_only=not inbox_seeded)
                    inbox_seeded = True
                except Exception as exc:
                    print(f"[Warn] Inbox watch error: {exc}")

            # Periodic proactive check (only once owner_chat_id is linked)
            if owner_chat_id and (now - last_check >= interval_sec):
                last_check = now
                if cfg.get("enabled_auto_playwright_sync") and is_erp_connector_ready():
                    try:
                        pull_dilmun_snapshot(headless=True)
                    except Exception:
                        pass
                msg_txt, markup = build_tasks_approval_message()
                if markup:
                    for target_uid in sorted(get_allowed_chat_ids(cfg)):
                        api.send_message(target_uid, msg_txt, reply_markup=markup)

            # Long-poll Telegram updates
            updates_resp = api.call("getUpdates", {"offset": offset, "timeout": 20}, timeout=30)
            for upd in updates_resp.get("result") or []:
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    cq = upd["callback_query"]
                    from_chat = str(cq.get("message", {}).get("chat", {}).get("id") or "")
                    if from_chat in get_allowed_chat_ids(cfg):
                        handle_callback(api, cfg, cq)
                        if cq.get("data", "").startswith(("allow_user_", "deny_user_")):
                            pending_requests.discard(cq["data"].split("_", 2)[-1])
                    continue

                message = upd.get("message")
                if not message:
                    continue
                chat_id = str(message.get("chat", {}).get("id") or "")
                text = message.get("text") or message.get("caption") or ""

                # Lock to the very first user who sends /start
                if not owner_chat_id:
                    owner_chat_id = chat_id
                    cfg["chat_id"] = owner_chat_id
                    save_config(cfg)
                    print(f"[OK] Locked bot to owner chat_id={owner_chat_id}")
                    api.send_message(
                        chat_id,
                        "✅ تم ربط البوت بحسابك بنجاح! أي إشعارات أو طلبات موافقة هتوصل هنا كل "
                        f"{interval_sec // 60} دقيقة.",
                    )
                elif chat_id not in get_allowed_chat_ids(cfg):
                    # Forward access request to the owner once with Approve / Deny buttons
                    if chat_id not in pending_requests:
                        pending_requests.add(chat_id)
                        sender = message.get("from") or {}
                        full_name = " ".join(
                            p for p in (sender.get("first_name", ""), sender.get("last_name", "")) if p
                        ).strip() or "Unknown"
                        uname = f"@{sender['username']}" if sender.get("username") else "بدون username"
                        api.send_message(
                            chat_id,
                            "تم إرسال طلبك لصاحب البوت، استنى موافقته.",
                        )
                        api.send_message(
                            owner_chat_id,
                            f"طلب دخول جديد للبوت:\n"
                            f"الاسم: {full_name}\n"
                            f"اليوزر: {uname}\n"
                            f"ID: {chat_id}\n\n"
                            "توافق تضيفه؟",
                            reply_markup={
                                "inline_keyboard": [
                                    [
                                        {"text": "✅ قبول وإضافة", "callback_data": f"allow_user_{chat_id}"},
                                        {"text": "❌ رفض", "callback_data": f"deny_user_{chat_id}"},
                                    ]
                                ]
                            },
                        )
                    continue

                # Owner-only team management commands
                if chat_id == owner_chat_id and text.strip().lower() == "/users":
                    extra = [str(x) for x in (cfg.get("allowed_chat_ids") or [])]
                    lines = [f"👑 Owner: {owner_chat_id}"]
                    if extra:
                        lines.extend(f"• User: {uid}  (/remove {uid})" for uid in extra)
                    else:
                        lines.append("• مفيش مستخدمين إضافيين لسه.")
                    api.send_message(chat_id, "\n".join(lines))
                    continue

                if chat_id == owner_chat_id and text.strip().lower().startswith("/remove "):
                    rem_id = text.strip().split(None, 1)[1].strip()
                    allowed = [str(x) for x in (cfg.get("allowed_chat_ids") or [])]
                    if rem_id in allowed:
                        allowed.remove(rem_id)
                        cfg["allowed_chat_ids"] = allowed
                        save_config(cfg)
                        pending_requests.discard(rem_id)
                        api.send_message(chat_id, f"✅ تم حذف المستخدم ({rem_id}) من البوت.")
                    else:
                        api.send_message(chat_id, f"الرقم ({rem_id}) مش موجود في القائمة.")
                    continue

                # Owner-only remote ERP session import (auto-deletes file from Telegram chat immediately!)
                doc = message.get("document")
                if (
                    chat_id == owner_chat_id
                    and isinstance(doc, dict)
                    and str(doc.get("file_name") or "").strip().lower() == "erp_storage_state.json"
                ):
                    try:
                        raw_bytes, _ = api.download_file_bytes(doc["file_id"])
                        parsed_state = json.loads(raw_bytes.decode("utf-8"))
                        if not isinstance(parsed_state, dict) or "cookies" not in parsed_state:
                            raise ValueError("Invalid storage_state format.")
                        DEFAULT_STORAGE_STATE.parent.mkdir(parents=True, exist_ok=True)
                        DEFAULT_STORAGE_STATE.write_bytes(raw_bytes)
                        try:
                            api.delete_message(chat_id, message["message_id"])
                        except Exception:
                            pass
                        api.send_message(chat_id, "🔐 استلمت ملف الجلسة ومسحته من الشات للأمان، جاري استيراد الدخول على المتصفح...")
                        imp = import_storage_state(DEFAULT_STORAGE_STATE, headless=True)
                        if imp.get("ok"):
                            api.send_message(
                                chat_id,
                                f"✅ تم تحديث جلسة الدخول بنجاح!\n"
                                f"• WhatsApp Connected: {'Yes ✅' if imp.get('whatsapp_connected') else 'No ⚠️'}\n"
                                f"• DMS Connected: {'Yes ✅' if imp.get('dms_connected') else 'No ⚠️'}\n"
                                f"• Cookies Imported: {imp.get('cookies_imported', 0)}",
                            )
                        else:
                            api.send_message(chat_id, f"⚠️ فشل استيراد الجلسة: {imp.get('error')}")
                    except Exception as exc:
                        api.send_message(chat_id, f"⚠️ مشكلة في استيراد ملف الجلسة: {exc}")
                    continue

                photo_rel = ""
                photos = message.get("photo")
                if photos:
                    best = photos[-1]
                    try:
                        photo_rel = api.download_photo(best["file_id"], UPLOADS_DIR)
                    except Exception:
                        photo_rel = ""

                # Voice note / Audio file support (Egyptian Arabic + English via Gemini)
                voice_obj = message.get("voice") or message.get("audio")
                if voice_obj and not text:
                    gemini_key = get_gemini_api_key(load_config())
                    if not gemini_key:
                        api.send_message(
                            chat_id,
                            "عشان أسمع الفويس وأفهمه بالمصري والإنجليزي محتاج تضيف Gemini API Key مرة واحدة.\n"
                            "اعمل دبل-كليك على setup_voice_key.bat في فولدر المشروع وحط المفتاح هناك (من غير ما تبعته في الشات).",
                        )
                        continue
                    try:
                        api.send_message(chat_id, "🎤 جاري سماع الفويس...")
                        audio_bytes, tg_path = api.download_file_bytes(voice_obj["file_id"])
                        mime = voice_obj.get("mime_type") or (
                            "audio/ogg" if tg_path.lower().endswith((".oga", ".ogg")) else "audio/mp3"
                        )
                        text = transcribe_audio_with_gemini(audio_bytes, mime, gemini_key)
                        if not text:
                            api.send_message(chat_id, "ما قدرتش أسمع الكلام بوضوح، ممكن تعيد الفويس أو تكتبه؟")
                            continue
                        api.send_message(chat_id, f"🎤 سمعت منك:\n{text}")
                    except Exception as exc:
                        api.send_message(chat_id, f"حصلت مشكلة في تفريغ الفويس: {exc}")
                        continue

                # Pass natural text and voice transcripts directly to the AI Agent
                handle_text_message(api, chat_id, text, photo_rel=photo_rel)
        except KeyboardInterrupt:
            print("\nStopping Telegram bot...")
            break
        except Exception as exc:
            print(f"[Warn] Loop error: {exc}")
            time.sleep(5)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="1991 Laundry Telegram Approval Bot")
    parser.add_argument("--setup", action="store_true", help="Run interactive token setup")
    parser.add_argument("--setup-voice", action="store_true", help="Add Gemini API key for voice notes")
    args = parser.parse_args()

    if args.setup:
        interactive_setup()
    elif args.setup_voice:
        interactive_voice_setup()
    else:
        run_bot_loop()
