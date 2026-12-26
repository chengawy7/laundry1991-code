"""Optional Playwright persistent-browser sync connector for 1991 Laundry Dilmun ERP portals.

Read-only by default: opens a local persistent Chromium profile (`data/browser_profile/`)
so the user logs in once manually (NO passwords are ever stored in code or files).
"""
from __future__ import annotations

import importlib.util
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.attribution import (
    build_manager_complaint_summary,
    classify_chat_signals,
    extract_phones_from_text,
    match_campaign_orders,
    normalize_bh_phone,
    summarize_complaint_reason,
)
from backend.db import DATA_DIR
from backend.erp_sync import load_erp_snapshot, save_erp_snapshot

PROFILE_DIR = DATA_DIR / "browser_profile"
DEFAULT_STORAGE_STATE = DATA_DIR / "erp_storage_state.json"
DILMUN_LOGIN_URL = "https://1991cleaning.com/login"
DILMUN_WHATSAPP_URL = "https://1991cleaning.com/whatsapp"
WHATSAPP_DASHBOARD_URL = "https://whatsapp.dilmun-erp.com/dashboard"
WHATSAPP_CUSTOMERS_URL = "https://whatsapp.dilmun-erp.com/customers/index"
WHATSAPP_CAMPAIGNS_URL = "https://whatsapp.dilmun-erp.com/campaign-hub"
WHATSAPP_INBOX_URL = "https://whatsapp.dilmun-erp.com/inbox?unread=1"
DMS_DASHBOARD_URL = "https://deliverymanagement.dilmun-erp.com/dashboard"
DMS_ORDERS_HISTORY_URL = "https://deliverymanagement.dilmun-erp.com/admin/orders-history"
DMS_CAMPAIGN_REPORT_URL = "https://deliverymanagement.dilmun-erp.com/admin/campaign-report"


def _pull_dms_orders_for_date(page: Any, sel_date: str) -> tuple[bool, int | None, list[str]]:
    """Read exact total orders count and ALL customer mobile numbers from /admin/orders-history
    (plus any extra numbers from /admin/campaign-report)."""
    page.goto(DMS_ORDERS_HISTORY_URL, wait_until="networkidle", timeout=35000)
    page.wait_for_timeout(1200)
    if "/login" in page.url.lower():
        return False, None, []

    orders_count: int | None = None
    order_phones: list[str] = []
    d_inputs = page.locator("input[type='date']")
    if d_inputs.count() >= 2:
        d_inputs.nth(0).fill(sel_date)
        d_inputs.nth(1).fill(sel_date)
        page.wait_for_timeout(1800)
    oh_txt = page.inner_text("body")
    m_oh = re.search(r"Showing\s+\d+\s+to\s+\d+\s+of\s+(\d[\d,]*)\s+orders?", oh_txt, re.IGNORECASE)
    if m_oh:
        orders_count = int(m_oh.group(1).replace(",", ""))
    elif re.search(r"no\s+orders?\s+found|showing\s+0\s+to\s+0|0\s+orders?", oh_txt, re.IGNORECASE):
        orders_count = 0

    # Paginate ALL pages of /admin/orders-history so every order's phone number is collected
    for _ in range(10):
        table = page.locator("table tbody")
        if table.count() > 0:
            order_phones.extend(extract_phones_from_text(table.inner_text()))
        next_btn = page.locator("button, a").filter(has_text=re.compile(r"next|›|»", re.IGNORECASE))
        if next_btn.count() == 0:
            break
        el = next_btn.first
        tag = el.evaluate("e => e.tagName")
        cls = (el.get_attribute("class") or "").lower()
        is_disabled = (
            el.is_disabled()
            if tag == "BUTTON"
            else ("disabled" in cls or el.get_attribute("aria-disabled") == "true")
        )
        if is_disabled:
            break
        el.click()
        page.wait_for_timeout(1200)

    # Also include /admin/campaign-report mobile numbers as a backup union
    try:
        page.goto(DMS_CAMPAIGN_REPORT_URL, wait_until="networkidle", timeout=35000)
        page.wait_for_timeout(1200)
        c_inputs = page.locator("input[type='date']")
        if c_inputs.count() >= 2:
            c_inputs.nth(0).fill(sel_date)
            c_inputs.nth(1).fill(sel_date)
            page.wait_for_timeout(1800)
        for _ in range(6):
            table = page.locator("table tbody")
            if table.count() > 0:
                order_phones.extend(extract_phones_from_text(table.inner_text()))
            next_btn = page.locator("button, a").filter(has_text=re.compile(r"next|›|»", re.IGNORECASE))
            if next_btn.count() == 0:
                break
            el = next_btn.first
            tag = el.evaluate("e => e.tagName")
            cls = (el.get_attribute("class") or "").lower()
            if (
                el.is_disabled()
                if tag == "BUTTON"
                else ("disabled" in cls or el.get_attribute("aria-disabled") == "true")
            ):
                break
            el.click()
            page.wait_for_timeout(1200)
    except Exception:
        pass

    # Deduplicate preserving order
    unique_phones = list(dict.fromkeys(order_phones))
    return True, orders_count, unique_phones


def is_playwright_installed() -> bool:
    return bool(importlib.util.find_spec("playwright"))


def is_erp_connector_ready() -> bool:
    """True if either Pure-HTTP storage_state exists OR Playwright browser is installed."""
    return DEFAULT_STORAGE_STATE.exists() or is_playwright_installed()


def _launch_persistent_ctx(p: Any, headless: bool = True) -> Any:
    """Launch persistent Chromium with Linux Docker-safe flags (--disable-dev-shm-usage, --no-sandbox)."""
    extra_args = ["--disable-dev-shm-usage", "--no-sandbox"] if sys.platform.startswith("linux") else []
    return p.chromium.launch_persistent_context(
        str(PROFILE_DIR),
        headless=headless,
        viewport={"width": 1280, "height": 840},
        args=extra_args,
    )


def _extract_first_int(pattern: str, text: str) -> int | None:
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        return None
    raw = m.group(1).replace(",", "").strip()
    return int(raw) if raw.isdigit() else None


def open_login_browser() -> None:
    """Launch visible Chromium with a persistent profile so Hazem can log in once manually."""
    if not is_playwright_installed():
        raise RuntimeError(
            "Playwright is not installed. Run: pip install playwright && playwright install chromium"
        )
    from playwright.sync_api import sync_playwright

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=False)
        page1 = ctx.pages[0] if ctx.pages else ctx.new_page()
        page1.goto(DILMUN_LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
        page2 = ctx.new_page()
        page2.goto(DMS_DASHBOARD_URL, wait_until="domcontentloaded", timeout=45000)
        print(
            "Browser opened.\n"
            "1) In Tab 1 (1991cleaning.com/login): sign in, open Whatsapp -> Open Whatsapp.\n"
            "2) In Tab 2 (deliverymanagement.dilmun-erp.com): sign in with Remember Me.\n"
            "3) Once both dashboards are open, close the Chromium window."
        )
        try:
            while ctx.pages:
                ctx.pages[0].wait_for_timeout(1000)
        except Exception:
            pass
        ctx.close()


def _try_select_whatsapp_date(page: Any, target_date_iso: str) -> bool:
    """Select either '1 Day' (today) or 'Custom' (target_date_iso) on WhatsApp Dashboard."""
    today_iso = datetime.now().strftime("%Y-%m-%d")
    if target_date_iso == today_iso:
        one_day_btn = page.get_by_role("button", name="1 Day")
        if one_day_btn.count() > 0:
            one_day_btn.first.click()
            page.wait_for_timeout(1500)
            return True
        return False

    # Past date -> click "Custom" date range filter and fill From/To = target_date_iso
    custom_btn = page.get_by_role("button", name="Custom")
    if custom_btn.count() > 0:
        custom_btn.first.click()
        page.wait_for_timeout(800)
    date_inputs = page.locator("input[type='date']")
    if date_inputs.count() >= 2:
        date_inputs.nth(0).fill(target_date_iso)
        date_inputs.nth(1).fill(target_date_iso)
        apply_btn = page.get_by_role("button", name=re.compile(r"apply|filter|show|go|تطبيق|بحث", re.IGNORECASE))
        if apply_btn.count() > 0:
            apply_btn.first.click()
        else:
            date_inputs.nth(1).press("Enter")
        page.wait_for_timeout(1800)
        return True
    elif date_inputs.count() == 1:
        date_inputs.nth(0).fill(target_date_iso)
        date_inputs.nth(0).press("Enter")
        page.wait_for_timeout(1800)
        return True
    return False


def _ensure_whatsapp_session(page: Any) -> bool:
    page.goto(WHATSAPP_DASHBOARD_URL, wait_until="networkidle", timeout=45000)
    if "/login" in page.url.lower():
        page.goto(DILMUN_WHATSAPP_URL, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(1500)
        open_wa = page.locator("a:has-text('Open Whatsapp'), a[href*='open-whatsapp']")
        if "/login" not in page.url.lower() and open_wa.count() > 0:
            href = open_wa.first.get_attribute("href")
            if href:
                target_url = href if href.startswith("http") else f"https://1991cleaning.com{href}"
                page.goto(target_url, wait_until="networkidle", timeout=45000)
            else:
                open_wa.first.click()
                page.wait_for_timeout(3500)
            if "/dashboard" not in page.url.lower() and "/login" not in page.url.lower():
                page.goto(WHATSAPP_DASHBOARD_URL, wait_until="networkidle", timeout=45000)
    return "/login" not in page.url.lower() and "whatsapp.dilmun-erp.com" in page.url.lower()


def pull_dilmun_snapshot(headless: bool = True, target_date: str | None = None) -> dict[str, Any]:
    """Read-only pull of aggregate counters from authenticated Dilmun ERP portals."""
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_pull_dilmun_snapshot

            http_res = http_pull_dilmun_snapshot(target_date=target_date, state_path=DEFAULT_STORAGE_STATE)
            if http_res.get("whatsapp_connected") or http_res.get("dms_connected"):
                return http_res
        except Exception:
            pass
    if not is_playwright_installed():
        raise RuntimeError(
            "Playwright is not installed. Run: pip install playwright && playwright install chromium"
        )
    if not PROFILE_DIR.exists():
        raise RuntimeError(
            "No saved browser login profile yet. Click 'Login Browser' once."
        )

    from playwright.sync_api import sync_playwright

    today_iso = datetime.now().strftime("%Y-%m-%d")
    sel_date = (target_date or today_iso).strip()[:10]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updates: dict[str, Any] = {
        "snapshot_date": sel_date,
        "last_erp_sync_at": now_str,
        "source": "playwright_live_sync",
    }
    unread_preview_count = 0

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        # 1) WhatsApp Dashboard (supports today via '1 Day' OR past date via 'Custom')
        if _ensure_whatsapp_session(page):
            updates["whatsapp_connected"] = True
            body_7d = page.inner_text("body")
            c7 = _extract_first_int(r"Conversations\s+Total\s+(\d[\d,]*)", body_7d)
            if c7 is not None:
                updates["whatsapp_conversations_7d"] = c7
            dr = re.search(r"Delivery Rate\s+([\d.]+)%", body_7d, re.IGNORECASE)
            if dr:
                try:
                    updates["whatsapp_delivery_rate_7d"] = float(dr.group(1))
                except ValueError:
                    pass

            if _try_select_whatsapp_date(page, sel_date):
                body_day = page.inner_text("body")
                c_day = _extract_first_int(r"Conversations\s+Total\s+(\d[\d,]*)", body_day)
                if c_day is not None:
                    updates["whatsapp_conversations_1d"] = c_day

            # 2) Unread Inbox count (aggregate only — no private transcripts)
            page.goto(WHATSAPP_INBOX_URL, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(2000)
            if "/login" not in page.url.lower():
                unread_preview_count = page.locator("text=AGENT").count() + page.locator("text=BOT").count()

            # 3) Campaign Hub (latest sequential campaign number)
            page.goto(WHATSAPP_CAMPAIGNS_URL, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)
            if "/login" not in page.url.lower():
                first_row = page.locator("table tbody tr").first
                if first_row.count() > 0:
                    row_txt = first_row.inner_text()
                    m_camp = re.search(r"\b(\d{2,4})\b", row_txt)
                    if m_camp:
                        updates["latest_campaign"] = m_camp.group(1)

            # 4) Customers -> Untagged count
            page.goto(WHATSAPP_CUSTOMERS_URL, wait_until="domcontentloaded", timeout=35000)
            page.wait_for_timeout(1500)
            if "/login" not in page.url.lower():
                untagged_btn = page.get_by_role("button", name="Untagged")
                if untagged_btn.count() > 0:
                    untagged_btn.first.click()
                    page.wait_for_timeout(1800)
                    body_cust = page.inner_text("body")
                    m_tot = re.search(r"Showing\s+\d+\s*[–-]\s*\d+\s+of\s+(\d[\d,]*)", body_cust, re.IGNORECASE)
                    if m_tot:
                        updates["whatsapp_untagged_count"] = int(m_tot.group(1).replace(",", ""))
        else:
            updates["whatsapp_connected"] = False

        # 5) Delivery / Orders Management (DMS) — exact count from /admin/orders-history
        dms_ok, dms_ord_cnt, _ = _pull_dms_orders_for_date(page, sel_date)
        updates["dms_connected"] = dms_ok
        if dms_ok and dms_ord_cnt is not None:
            updates["dms_orders_1d"] = dms_ord_cnt

        ctx.close()

    snap = save_erp_snapshot(updates)
    snap["inbox_visible_unread_items"] = unread_preview_count
    return snap


def pull_unread_inbox_preview(limit: int = 5, headless: bool = True) -> dict[str, Any]:
    """Read-only preview of unread Inbox chats (for Hazem's Telegram Bot check)."""
    if not is_playwright_installed():
        return {"connected": False, "error": "Playwright not installed."}
    if not PROFILE_DIR.exists():
        return {"connected": False, "error": "Browser profile missing. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not _ensure_whatsapp_session(page):
            ctx.close()
            return {"connected": False, "error": "WhatsApp session expired. Click Login Browser once."}

        page.goto(WHATSAPP_INBOX_URL, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(2500)
        if "/login" in page.url.lower():
            ctx.close()
            return {"connected": False, "error": "WhatsApp session expired. Click Login Browser once."}

        # Grab visible chat rows safely from the left pane
        raw_text = page.inner_text("body")
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        agent_count = page.locator("text=AGENT").count()
        bot_count = page.locator("text=BOT").count()
        ctx.close()

    return {
        "connected": True,
        "visible_total": agent_count + bot_count,
        "agent_count": agent_count,
        "bot_count": bot_count,
        "raw_excerpt": "\n".join(lines[: min(len(lines), 80)]),
    }


def _to_bh_date(ts_str: str | None) -> str:
    """Convert WhatsApp Portal timestamps to Bahrain local date (UTC+3).
    Note: ISO strings ending in 'Z' or offset are converted to +03:00; naive 'YYYY-MM-DD HH:MM:SS'
    strings in `last_message_at` are already Bahrain local time.
    """
    if not ts_str:
        return ""
    s = str(ts_str).strip()
    bh_tz = timezone(timedelta(hours=3))
    try:
        if "Z" in s or "+" in s[10:]:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt.astimezone(bh_tz).strftime("%Y-%m-%d")
        return s[:10]
    except Exception:
        return s[:10]


def _extract_inbox_signals_via_inertia(page: Any, target_date: str) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    """Read ALL conversations active on target_date using the authenticated Inertia JSON endpoints
    and classify ONLY inbound customer messages (plus complain-labeled chats active on target_date).
    """
    captured_ver: dict[str, str] = {}

    def on_req(req: Any) -> None:
        if "/inbox?page=" in req.url and req.headers.get("x-inertia-version"):
            captured_ver["v"] = req.headers["x-inertia-version"]

    def on_resp(resp: Any) -> None:
        if "/inbox?page=" in resp.url and "json" in (resp.headers.get("content-type") or ""):
            try:
                j = resp.json()
                if j.get("version"):
                    captured_ver["v"] = j["version"]
            except Exception:
                pass

    page.on("request", on_req)
    page.on("response", on_resp)
    page.goto("https://whatsapp.dilmun-erp.com/inbox", wait_until="networkidle", timeout=35000)
    page.wait_for_timeout(900)
    lm = page.get_by_role("button", name="Load More")
    if lm.count() > 0:
        lm.first.click()
        page.wait_for_timeout(1500)
    page.remove_listener("request", on_req)
    page.remove_listener("response", on_resp)

    version = captured_ver.get("v")
    if not version:
        return (
            {
                "wipes_inquiries": 0,
                "reservice_count": 0,
                "refix_count": 0,
                "other_complaints": 0,
                "total_complaints": 0,
            },
            [],
            0,
        )

    # Paginate conversations until last_message_at < target_date (max 35 pages = 525 convs)
    convs: list[dict[str, Any]] = page.evaluate(
        """async ({version, target}) => {
            const headers = {
                'X-Inertia': 'true',
                'X-Inertia-Version': version,
                'X-Inertia-Partial-Component': 'Inbox/Index',
                'X-Inertia-Partial-Data': 'convs',
                'X-Requested-With': 'XMLHttpRequest',
                'Accept': 'text/html, application/xhtml+xml'
            };
            const out = [];
            const seen = new Set();
            for (let pg = 1; pg <= 35; pg++) {
                const r = await fetch(`/inbox?page=${pg}`, {headers});
                if (!r.ok) break;
                const j = await r.json();
                const data = j.props?.convs?.data || [];
                if (!data.length) break;
                let oldest = '';
                for (const c of data) {
                    if (!seen.has(c.id)) {
                        seen.add(c.id);
                        out.push(c);
                    }
                    const ts = (c.last_message_at || '').slice(0, 10);
                    if (ts) oldest = ts;
                }
                if (oldest && oldest < target) break;
            }
            return out;
        }""",
        {"version": version, "target": target_date},
    )

    candidate_ids: list[int] = []
    for c in convs:
        last_d = _to_bh_date(c.get("last_message_at") or c.get("updated_at") or "")
        if last_d >= target_date:
            candidate_ids.append(c["id"])

    if not candidate_ids:
        return (
            {
                "wipes_inquiries": 0,
                "reservice_count": 0,
                "refix_count": 0,
                "other_complaints": 0,
                "total_complaints": 0,
            },
            [],
            0,
        )

    # Fetch full message history for candidate conversations in small parallel batches
    active_convs: list[dict[str, Any]] = page.evaluate(
        """async ({version, cids}) => {
            const headers = {
                'X-Inertia': 'true',
                'X-Inertia-Version': version,
                'X-Inertia-Partial-Component': 'Inbox/Index',
                'X-Inertia-Partial-Data': 'activeConv',
                'X-Requested-With': 'XMLHttpRequest',
                'Accept': 'text/html, application/xhtml+xml'
            };
            const out = [];
            for (let i = 0; i < cids.length; i += 8) {
                const chunk = cids.slice(i, i + 8);
                const rs = await Promise.all(
                    chunk.map(cid =>
                        fetch(`/inbox/${cid}`, {headers})
                            .then(r => r.ok ? r.json() : null)
                            .catch(() => null)
                    )
                );
                for (const j of rs) {
                    if (j?.props?.activeConv) out.push(j.props.activeConv);
                }
            }
            return out;
        }""",
        {"version": version, "cids": candidate_ids},
    )

    chats_for_day: list[dict[str, Any]] = []
    from backend.attribution import COMPLAINT_TERMS, REFIX_TERMS, RESERVICE_TERMS, WIPES_TERMS

    details: list[dict[str, Any]] = []
    for conv in active_convs:
        conv_name = str(conv.get("name") or "")
        # Skip 1991 Laundry's own branch accounts forwarding templates into Support Inbox
        if re.search(r"1991\s*laundry", conv_name, re.IGNORECASE):
            continue
        msgs = conv.get("messages") or []
        labels = [
            (lb.get("name", "") if isinstance(lb, dict) else str(lb))
            for lb in (conv.get("labels") or [])
        ]
        inbound_texts: list[str] = []
        for m in msgs:
            md = _to_bh_date(m.get("created_at") or m.get("sent_at") or "")
            if md != target_date:
                continue
            direction = str(m.get("direction") or "").lower()
            if direction not in ("in", "inbound", "incoming", "received"):
                continue
            body = str(m.get("body") or m.get("message") or m.get("text") or "").strip()
            if not body:
                continue
            # Ignore forwarded automated branch footer notices
            if "for any enquiry and complain" in body.lower() or "في حال اي استفسار او شكوى" in body:
                continue
            inbound_texts.append(body)

        if not inbound_texts:
            continue

        joined = "\n".join(inbound_texts)
        full_ph = str(conv.get("phone") or "").strip()
        short_ph = normalize_bh_phone(full_ph) or full_ph
        chats_for_day.append(
            {
                "id": str(conv.get("id")),
                "text": joined,
                "labels": labels,
                "name": conv_name,
                "phone": short_ph,
            }
        )

        tl = joined.lower()
        lb_blob = " ".join(labels).lower()
        tags: list[str] = []
        primary_cat = ""
        if any(t in tl for t in WIPES_TERMS):
            tags.append("wipes")
        if any(t in tl for t in REFIX_TERMS):
            tags.append("refix")
            primary_cat = "refix"
        elif any(t in tl for t in RESERVICE_TERMS):
            tags.append("re-service")
            primary_cat = "re-service"
        elif "complain" in lb_blob or any(t in tl for t in COMPLAINT_TERMS):
            tags.append("complaint")
            primary_cat = "other"
        if not primary_cat and "wipes" in tags:
            primary_cat = "wipes"

        if primary_cat:
            quote = joined.replace("\n", " | ")[:320]
            details.append(
                {
                    "conv_id": conv.get("id"),
                    "phone": short_ph,
                    "full_phone": full_ph,
                    "name": conv_name or "عميل",
                    "category": primary_cat,
                    "tags": tags,
                    "brief_reason": summarize_complaint_reason(joined, primary_cat),
                    "quote": quote,
                    "snippet": quote[:160],
                }
            )

    sig = classify_chat_signals(chats_for_day)
    return sig, details, len(chats_for_day)


def pull_daily_report_signals(
    target_date: str | None = None,
    campaign_tag: str | None = None,
    headless: bool = True,
) -> dict[str, Any]:
    """Read-only full Daily Report auto-extraction:
    1) WhatsApp Dashboard -> conversations count for target_date
    2) Campaign Hub (COMPLETED campaigns only, Delivered/Sent/Read recipients only)
       + optional Customers numeric tag (~300 phones) -> campaign_phones
    3) WhatsApp Inbox (via Inertia JSON API) -> strictly INBOUND customer messages on target_date
       classified into wipes inquiries, re-service, refix, and other complaints
    4) Delivery / Orders (DMS) -> exact orders count + ALL order customer phones
       from /admin/orders-history (+ /admin/campaign-report backup) for target_date
    5) Computes matched offers count, matched numbers, and per-campaign breakdown
    """
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_pull_daily_report_signals

            http_res = http_pull_daily_report_signals(
                target_date=target_date, campaign_tag=campaign_tag, state_path=DEFAULT_STORAGE_STATE
            )
            if http_res.get("connected"):
                return http_res
        except Exception:
            pass
    if not is_playwright_installed():
        return {"connected": False, "error": "Playwright not installed."}
    if not PROFILE_DIR.exists():
        return {"connected": False, "error": "Browser profile missing. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    today_iso = datetime.now().strftime("%Y-%m-%d")
    sel_date = (target_date or today_iso).strip()[:10]
    sel_dt = datetime.strptime(sel_date, "%Y-%m-%d")

    conversations_count: int | None = None
    orders_count: int | None = None
    campaign_phones: list[str] = []
    campaign_phone_map: dict[str, list[str]] = {}
    order_phones: list[str] = []
    matched_tag_used = (campaign_tag or "").strip()
    wipes_chats = 0
    reservice_chats = 0
    refix_chats = 0
    other_complaints = 0
    scanned_chats_count = 0
    signal_details: list[dict[str, Any]] = []
    wa_ok = False
    dms_ok = False
    notes: list[str] = []

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        # 1) DMS FIRST -> exact Orders count + ALL order phones (/admin/orders-history)
        dms_ok, orders_count, dms_phones = _pull_dms_orders_for_date(page, sel_date)
        if dms_ok:
            order_phones.extend(dms_phones)
        else:
            notes.append("DMS session expired")

        # 2) WhatsApp Portal -> conversations, completed campaigns, and inbound Inbox signals
        if _ensure_whatsapp_session(page):
            wa_ok = True
            if _try_select_whatsapp_date(page, sel_date):
                c_day = _extract_first_int(r"Conversations\s+Total\s+(\d[\d,]*)", page.inner_text("body"))
                if c_day is not None:
                    conversations_count = c_day

            # 2A) Campaign Hub -> scan COMPLETED campaigns sent within last 7 days up to sel_date
            page.goto(WHATSAPP_CAMPAIGNS_URL, wait_until="networkidle", timeout=35000)
            page.wait_for_timeout(1200)
            completed_targets: list[tuple[str, str]] = []
            rows = page.locator("table tbody tr")
            for i in range(min(20, rows.count())):
                r = rows.nth(i)
                rtxt = r.inner_text()
                # Explicitly skip QUEUED / DRAFT / SCHEDULED / PENDING campaigns before checking COMPLETED
                if re.search(r"\b(QUEUED|DRAFT|SCHEDULED|PENDING|CANCELLED)\b", rtxt, re.IGNORECASE):
                    continue
                if not re.search(r"\b(COMPLETED|FINISHED|DONE)\b", rtxt, re.IGNORECASE):
                    continue
                link = r.locator("a:has-text('Report')")
                if link.count() == 0:
                    continue
                href = link.first.get_attribute("href")
                if not href:
                    continue
                m_num = re.search(r"\b(\d{2,4})\b", rtxt)
                cname = m_num.group(1) if m_num else f"row-{i + 1}"
                # Check campaign date if parseable (keep campaigns within [sel_date - 7d, sel_date])
                m_dt = re.search(r"\b(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})\b", rtxt)
                if m_dt:
                    try:
                        cdt = datetime.strptime(m_dt.group(1), "%d %b %Y")
                        delta = (sel_dt - cdt).days
                        if delta < -1 or delta > 7:
                            continue
                    except ValueError:
                        pass
                full_url = href if href.startswith("http") else f"https://whatsapp.dilmun-erp.com{href}"
                completed_targets.append((cname, full_url))
                if len(completed_targets) >= 5:
                    break

            for cname, href in completed_targets:
                try:
                    page.goto(href, wait_until="networkidle", timeout=30000)
                    page.wait_for_timeout(900)
                    deliv_phs: list[str] = []
                    for tr in page.locator("table tbody tr").all():
                        tt = tr.inner_text()
                        if re.search(r"\bFailed\b", tt, re.IGNORECASE):
                            continue
                        if re.search(r"\b(Delivered|Read|Sent)\b", tt, re.IGNORECASE):
                            deliv_phs.extend(extract_phones_from_text(tt))
                    if deliv_phs:
                        campaign_phone_map[f"Camp {cname}"] = list(dict.fromkeys(deliv_phs))
                        campaign_phones.extend(deliv_phs)
                except Exception:
                    pass

            # 2B) Customer Management -> ONLY scan explicit numeric tag if Hazem specified one
            if matched_tag_used:
                page.goto(WHATSAPP_CUSTOMERS_URL, wait_until="networkidle", timeout=35000)
                page.wait_for_timeout(1200)
                try:
                    tag_btn = page.get_by_role("button", name=matched_tag_used, exact=True)
                    if tag_btn.count() > 0:
                        tag_btn.first.click()
                        page.wait_for_timeout(1400)
                        sel_len = page.locator("select").first
                        if sel_len.count() > 0:
                            try:
                                sel_len.select_option(value="1000")
                                page.wait_for_timeout(1500)
                            except Exception:
                                pass
                        tag_phs = extract_phones_from_text(page.inner_text("table"))
                        if tag_phs:
                            campaign_phone_map[f"Tag {matched_tag_used}"] = list(dict.fromkeys(tag_phs))
                            campaign_phones.extend(tag_phs)
                        notes.append(f"Tag {matched_tag_used} scanned ({len(tag_phs)} phones)")
                except Exception:
                    pass
            elif completed_targets:
                notes.append("Campaigns scanned: " + ", ".join(c for c, _ in completed_targets))

            # 3) Inbox signals via Inertia JSON API (inbound customer messages only on sel_date)
            try:
                inb_sig, signal_details, scanned_chats_count = _extract_inbox_signals_via_inertia(page, sel_date)
                wipes_chats = inb_sig["wipes_inquiries"]
                reservice_chats = inb_sig["reservice_count"]
                refix_chats = inb_sig["refix_count"]
                other_complaints = inb_sig["other_complaints"]
                notes.append(f"Inbox scanned: {scanned_chats_count} inbound chats on {sel_date}")
            except Exception as exc:
                notes.append(f"Inbox scan issue: {exc}")
        else:
            notes.append("WhatsApp session expired")

        ctx.close()

    match_res = match_campaign_orders(campaign_phones, order_phones)
    # Build per-campaign match breakdown so Hazem can verify every matched offer phone
    campaign_breakdown: list[str] = []
    seen_breakdown_phones: set[str] = set()
    for label, ph_list in campaign_phone_map.items():
        sub = match_campaign_orders(ph_list, order_phones)
        new_hits = [p for p in sub["matched_numbers"] if p not in seen_breakdown_phones]
        if new_hits:
            seen_breakdown_phones.update(new_hits)
            campaign_breakdown.append(f"{label}: {', '.join(new_hits)}")
    match_res["campaign_breakdown"] = campaign_breakdown

    snap_updates: dict[str, Any] = {
        "snapshot_date": sel_date,
        "last_erp_sync_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "playwright_auto_extract",
        "whatsapp_connected": wa_ok,
        "dms_connected": dms_ok,
    }
    if conversations_count is not None:
        snap_updates["whatsapp_conversations_1d"] = conversations_count
    if orders_count is not None:
        snap_updates["dms_orders_1d"] = orders_count
    if matched_tag_used:
        snap_updates["latest_tag"] = matched_tag_used
    save_erp_snapshot(snap_updates)

    return {
        "connected": wa_ok or dms_ok,
        "whatsapp_connected": wa_ok,
        "dms_connected": dms_ok,
        "target_date": sel_date,
        "campaign_tag_used": matched_tag_used,
        "conversations_count": conversations_count,
        "orders_count": orders_count,
        "match": match_res,
        "wipes_inquiries": wipes_chats,
        "reservice_count": reservice_chats,
        "refix_count": refix_chats,
        "other_complaints": other_complaints,
        "complaint_summary": build_manager_complaint_summary(signal_details),
        "scanned_inbound_chats": scanned_chats_count,
        "signal_details": signal_details,
        "notes": notes,
    }


def _get_inbox_inertia_version(page: Any) -> str:
    """Capture the live Inertia version token from /inbox so JSON endpoints work cleanly."""
    captured: dict[str, str] = {}

    def on_req(req: Any) -> None:
        if "/inbox?page=" in req.url and req.headers.get("x-inertia-version"):
            captured["v"] = req.headers["x-inertia-version"]

    def on_resp(resp: Any) -> None:
        if "/inbox?page=" in resp.url and "json" in (resp.headers.get("content-type") or ""):
            try:
                j = resp.json()
                if j.get("version"):
                    captured["v"] = j["version"]
            except Exception:
                pass

    page.on("request", on_req)
    page.on("response", on_resp)
    page.goto("https://whatsapp.dilmun-erp.com/inbox", wait_until="networkidle", timeout=35000)
    page.wait_for_timeout(800)
    lm = page.get_by_role("button", name="Load More")
    if lm.count() > 0:
        lm.first.click()
        page.wait_for_timeout(1400)
    page.remove_listener("request", on_req)
    page.remove_listener("response", on_resp)
    return captured.get("v") or ""


def pull_inbox_actionable_chats(
    limit: int = 8,
    filter_mode: str = "needs_reply",
    search_query: str = "",
    headless: bool = True,
) -> dict[str, Any]:
    """Read-only Inbox reader via Inertia JSON returning rich customer messages for Telegram assistant."""
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_pull_inbox_actionable_chats

            http_res = http_pull_inbox_actionable_chats(
                limit=limit,
                filter_mode=filter_mode,
                search_query=search_query,
                state_path=DEFAULT_STORAGE_STATE,
            )
            if http_res.get("connected"):
                return http_res
        except Exception:
            pass
    if not is_playwright_installed():
        return {"connected": False, "error": "Playwright not installed.", "chats": []}
    if not PROFILE_DIR.exists():
        return {"connected": False, "error": "Browser profile missing. Click Login Browser once.", "chats": []}

    from playwright.sync_api import sync_playwright

    mode = (filter_mode or "needs_reply").strip().lower()
    sq = (search_query or "").strip().lower()
    sq_digits = normalize_bh_phone(sq)

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not _ensure_whatsapp_session(page):
            ctx.close()
            return {"connected": False, "error": "WhatsApp session expired. Click Login Browser once.", "chats": []}

        version = _get_inbox_inertia_version(page)
        if not version:
            ctx.close()
            return {"connected": False, "error": "Could not read Inbox version.", "chats": []}

        url_tpl = "/inbox?unread=1&page=" if mode == "unread" else "/inbox?page="
        max_pages = 2 if mode == "unread" else (4 if sq else 3)
        convs: list[dict[str, Any]] = page.evaluate(
            """async ({version, urlTpl, maxPages}) => {
                const headers = {
                    'X-Inertia': 'true',
                    'X-Inertia-Version': version,
                    'X-Inertia-Partial-Component': 'Inbox/Index',
                    'X-Inertia-Partial-Data': 'convs',
                    'X-Requested-With': 'XMLHttpRequest',
                    'Accept': 'text/html, application/xhtml+xml'
                };
                const out = [];
                const seen = new Set();
                for (let pg = 1; pg <= maxPages; pg++) {
                    const r = await fetch(`${urlTpl}${pg}`, {headers});
                    if (!r.ok) break;
                    const j = await r.json();
                    const data = j.props?.convs?.data || [];
                    if (!data.length) break;
                    for (const c of data) {
                        if (!seen.has(c.id)) {
                            seen.add(c.id);
                            out.push(c);
                        }
                    }
                }
                return out;
            }""",
            {"version": version, "urlTpl": url_tpl, "maxPages": max_pages},
        )

        selected_ids: list[int] = []
        for c in convs:
            cname = str(c.get("name") or "")
            if re.search(r"1991\s*laundry", cname, re.IGNORECASE):
                continue
            cphone = str(c.get("phone") or "")
            cphone_short = normalize_bh_phone(cphone)
            if sq:
                if sq not in cname.lower() and sq not in cphone.lower() and (not sq_digits or sq_digits not in cphone_short):
                    continue
            else:
                unread = int(c.get("unread_count") or 0)
                handover = int(c.get("handover") or 0)
                want_talk = int(c.get("want_to_talk") or 0)
                latest_msg = c.get("latest_message") or {}
                latest_dir = str(latest_msg.get("direction") or "").lower()
                if mode == "unread" and unread <= 0:
                    continue
                if mode == "needs_reply":
                    if not (unread > 0 or want_talk == 1 or (handover == 1 and latest_dir in ("in", "inbound"))):
                        continue
            selected_ids.append(c["id"])
            if len(selected_ids) >= max(1, min(limit, 12)):
                break

        # Fallback: if needs_reply had 0 hits and no search, grab top 5 recent chats with inbound messages
        if not selected_ids and mode == "needs_reply" and not sq:
            for c in convs:
                cname = str(c.get("name") or "")
                if re.search(r"1991\s*laundry", cname, re.IGNORECASE):
                    continue
                if c.get("last_inbound_at"):
                    selected_ids.append(c["id"])
                if len(selected_ids) >= min(limit, 5):
                    break

        active_convs: list[dict[str, Any]] = []
        if selected_ids:
            active_convs = page.evaluate(
                """async ({version, cids}) => {
                    const headers = {
                        'X-Inertia': 'true',
                        'X-Inertia-Version': version,
                        'X-Inertia-Partial-Component': 'Inbox/Index',
                        'X-Inertia-Partial-Data': 'activeConv',
                        'X-Requested-With': 'XMLHttpRequest',
                        'Accept': 'text/html, application/xhtml+xml'
                    };
                    const out = [];
                    for (let i = 0; i < cids.length; i += 6) {
                        const chunk = cids.slice(i, i + 6);
                        const rs = await Promise.all(
                            chunk.map(cid =>
                                fetch(`/inbox/${cid}`, {headers})
                                    .then(r => r.ok ? r.json() : null)
                                    .catch(() => null)
                            )
                        );
                        for (const j of rs) {
                            if (j?.props?.activeConv) out.push(j.props.activeConv);
                        }
                    }
                    return out;
                }""",
                {"version": version, "cids": selected_ids},
            )
        ctx.close()

    chats_out: list[dict[str, Any]] = []
    for conv in active_convs:
        msgs = conv.get("messages") or []
        recent_msgs: list[dict[str, Any]] = []
        latest_inbound_id: int | None = None
        latest_inbound_text = ""
        for m in msgs:
            d = str(m.get("direction") or "").lower()
            if d in ("in", "inbound", "incoming", "received"):
                mid = m.get("id")
                if isinstance(mid, int):
                    latest_inbound_id = mid
                body_in = str(m.get("body") or m.get("message") or "").strip()
                if body_in:
                    latest_inbound_text = body_in
        for m in msgs[-5:]:
            d = str(m.get("direction") or "").lower()
            sender = "customer" if d in ("in", "inbound", "incoming", "received") else "laundry"
            body = str(m.get("body") or m.get("message") or "").strip()
            if not body:
                mtype = str(m.get("type") or "media")
                body = f"[{mtype}]"
            recent_msgs.append(
                {
                    "id": m.get("id"),
                    "from": sender,
                    "text": body[:300],
                    "at": str(m.get("sent_at") or m.get("created_at") or "")[:19],
                }
            )
        win = conv.get("window")
        window_open = bool(win.get("open", True)) if isinstance(win, dict) else bool(win if win is not None else True)
        full_ph = str(conv.get("phone") or "").strip()
        chats_out.append(
            {
                "conv_id": conv.get("id"),
                "name": str(conv.get("name") or "عميل").strip(),
                "phone": normalize_bh_phone(full_ph) or full_ph,
                "full_phone": full_ph,
                "unread_count": int(conv.get("unread_count") or 0),
                "mode": "AGENT" if int(conv.get("handover") or 0) == 1 else "BOT",
                "want_to_talk": bool(conv.get("want_to_talk")),
                "window_open": window_open,
                "last_message_at": str(conv.get("last_message_at") or ""),
                "latest_inbound_id": latest_inbound_id,
                "latest_inbound_text": latest_inbound_text[:300],
                "recent_messages": recent_msgs,
            }
        )

    return {
        "connected": True,
        "filter_mode": mode,
        "count": len(chats_out),
        "chats": chats_out,
    }


def send_whatsapp_inbox_reply(
    conv_id: int | None,
    phone: str,
    message_text: str,
    headless: bool = True,
) -> dict[str, Any]:
    """Send an explicitly approved WhatsApp reply inside /inbox.
    MUST ONLY be called after the owner taps the Telegram Approve inline button.
    """
    text_to_send = str(message_text or "").strip()
    if not text_to_send:
        return {"ok": False, "error": "الرسالة فاضية."}
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_send_whatsapp_inbox_reply

            http_res = http_send_whatsapp_inbox_reply(
                conv_id=conv_id, phone=phone, message_text=text_to_send, state_path=DEFAULT_STORAGE_STATE
            )
            if http_res.get("ok") or not is_playwright_installed():
                return http_res
        except Exception:
            if not is_playwright_installed():
                return {"ok": False, "error": "فشل إرسال الرسالة عبر HTTP."}
    if not is_playwright_installed():
        return {"ok": False, "error": "Playwright not installed."}
    if not PROFILE_DIR.exists():
        return {"ok": False, "error": "Browser profile missing. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    short_ph = normalize_bh_phone(phone)
    full_ph = f"973{short_ph}" if len(short_ph) == 8 else str(phone or "").strip()

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not _ensure_whatsapp_session(page):
            ctx.close()
            return {"ok": False, "error": "جلسة الواتساب منتهية — افتح Login Browser وسجّل دخول."}

        target_url = f"https://whatsapp.dilmun-erp.com/inbox/{conv_id}" if conv_id else "https://whatsapp.dilmun-erp.com/inbox"
        page.goto(target_url, wait_until="networkidle", timeout=35000)
        page.wait_for_timeout(1400)

        ta = page.get_by_placeholder("Type a message...")
        take_btn = page.locator("button[title='Take this conversation']")

        # If direct /inbox/{conv_id} didn't open the active chat pane, search by phone in Inbox list
        if ta.count() == 0 and take_btn.count() == 0 and short_ph:
            page.goto("https://whatsapp.dilmun-erp.com/inbox", wait_until="networkidle", timeout=35000)
            page.wait_for_timeout(1200)
            sb = page.locator("input[placeholder*='Search']").first
            if sb.count() > 0:
                sb.fill(short_ph)
                page.wait_for_timeout(1800)
            hit = page.locator(f"text={full_ph}").first
            if hit.count() == 0:
                hit = page.locator(f"text={short_ph}").first
            if hit.count() > 0:
                hit.click()
                page.wait_for_timeout(1800)

        # If currently owned by BOT, take over conversation first
        take_btn = page.locator("button[title='Take this conversation']")
        if take_btn.count() > 0 and take_btn.first.is_visible():
            take_btn.first.click()
            page.wait_for_timeout(1400)

        ta = page.get_by_placeholder("Type a message...")
        if ta.count() == 0 or not ta.first.is_visible() or not ta.first.is_enabled():
            ctx.close()
            return {
                "ok": False,
                "error": "نافذة الـ 24 ساعة في واتساب مقفولة للشات ده (أو خانة الرسالة غير متاحة) — لازم Send Template من الموقع.",
            }

        ta.first.fill(text_to_send)
        page.wait_for_timeout(300)
        send_btn = ta.first.locator("xpath=following::button[1]")
        if send_btn.count() > 0 and send_btn.first.is_visible() and send_btn.first.is_enabled():
            send_btn.first.click()
        else:
            ta.first.press("Enter")
        page.wait_for_timeout(2000)
        ctx.close()

    return {
        "ok": True,
        "conv_id": conv_id,
        "phone": full_ph or short_ph,
        "sent_text": text_to_send,
    }


def inspect_campaigns_and_tags(headless: bool = True) -> dict[str, Any]:
    """Read-only inspection of recent campaigns, available customer tags, and untagged count."""
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_inspect_campaigns_and_tags

            http_res = http_inspect_campaigns_and_tags(state_path=DEFAULT_STORAGE_STATE)
            if http_res.get("connected"):
                return http_res
        except Exception:
            pass
    if not is_playwright_installed():
        return {"connected": False, "error": "Playwright not installed."}
    if not PROFILE_DIR.exists():
        return {"connected": False, "error": "Browser profile missing. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not _ensure_whatsapp_session(page):
            ctx.close()
            return {"connected": False, "error": "WhatsApp session expired. Click Login Browser once."}

        # 1) Recent campaigns
        page.goto(WHATSAPP_CAMPAIGNS_URL, wait_until="networkidle", timeout=35000)
        page.wait_for_timeout(1000)
        recent_campaigns: list[dict[str, str]] = []
        max_camp_num = 0
        rows = page.locator("table tbody tr")
        for i in range(min(8, rows.count())):
            rt = rows.nth(i).inner_text().replace("\n", " | ").strip()
            m_num = re.search(r"\b(\d{2,4})\b", rt)
            if m_num:
                max_camp_num = max(max_camp_num, int(m_num.group(1)))
            recent_campaigns.append({"row": rt[:180]})

        # 2) Customers tags & untagged count
        page.goto(WHATSAPP_CUSTOMERS_URL, wait_until="networkidle", timeout=35000)
        page.wait_for_timeout(1000)
        tags_resp = page.evaluate("async () => (await fetch('/customers/tags')).json()")
        dt_un = page.evaluate(
            "async () => (await fetch('/customers/datatable?untagged=1&draw=1&start=0&length=1')).json()"
        )
        tags_list = tags_resp.get("tags") if isinstance(tags_resp, dict) else (tags_resp if isinstance(tags_resp, list) else [])
        numeric_tags = sorted({int(t) for t in tags_list if str(t).strip().isdigit()})
        untagged_cnt = int(dt_un.get("recordsFiltered") or 0)
        total_customers = int(dt_un.get("recordsTotal") or 0)

        # 3) Approved templates on /campaign-hub/create
        page.goto("https://whatsapp.dilmun-erp.com/campaign-hub/create", wait_until="networkidle", timeout=35000)
        page.wait_for_timeout(900)
        sels = page.locator("select")
        senders = (
            [o.inner_text().strip() for o in sels.nth(0).locator("option").all() if o.get_attribute("value")]
            if sels.count() >= 1
            else []
        )
        templates = (
            [o.inner_text().strip() for o in sels.nth(1).locator("option").all() if o.get_attribute("value")]
            if sels.count() >= 2
            else []
        )
        ctx.close()

    next_camp = str(max_camp_num + 1) if max_camp_num else "120"
    latest_tag = str(numeric_tags[-1]) if numeric_tags else "110"
    untagged_explanation = (
        f"إجمالي العملاء على الموقع {total_customers:,} عميل، ومنهم {total_customers - untagged_cnt:,} متصنفين بالفعل بتاجات "
        f"(من list 5..17 و 18 لحد {latest_tag})، فالمتبقي بدون تاج فعلياً هو {untagged_cnt} عميل بس. "
        f"علشان كده لو عايز نعمل حملة جديدة (رقم {next_camp}) نقدر نختار تاج جاهز من التاجات الموجودة."
    )
    return {
        "connected": True,
        "next_campaign_number": next_camp,
        "latest_numeric_tag": latest_tag,
        "recent_numeric_tags": [str(x) for x in numeric_tags[-15:]],
        "total_customers": total_customers,
        "untagged_count": untagged_cnt,
        "untagged_explanation": untagged_explanation,
        "senders": senders,
        "templates": templates,
        "recent_campaigns": recent_campaigns,
    }


def _select_campaign_step1_and_tag(
    page: Any,
    campaign_name: str,
    tag_name: str,
    sender: str,
    template_name: str,
) -> tuple[bool, int, str]:
    """Shared helper for Step 1 (Name/Sender/Template) and Step 2 (By Tag + Preview Count)."""
    page.goto("https://whatsapp.dilmun-erp.com/campaign-hub/create", wait_until="networkidle", timeout=35000)
    page.wait_for_timeout(900)

    page.get_by_placeholder("e.g. Eid Promo 2026").fill(str(campaign_name).strip())
    sels = page.locator("select")
    if sels.count() < 2:
        return False, 0, "لم يتم العثور على قوائم Sender و Template في صفحة إنشاء الحملة."

    # Select sender by label match
    sender_val = ""
    for opt in sels.nth(0).locator("option").all():
        if sender.strip() in opt.inner_text().strip():
            sender_val = opt.get_attribute("value") or ""
            break
    if not sender_val:
        return False, 0, f"رقم الإرسال {sender} غير موجود في قائمة Senders."
    sels.nth(0).select_option(value=sender_val)

    # Select template by case-insensitive exact or substring match
    tpl_val = ""
    tpl_low = template_name.strip().lower()
    for opt in sels.nth(1).locator("option").all():
        ot = opt.inner_text().strip().lower()
        if ot == tpl_low or tpl_low in ot:
            tpl_val = opt.get_attribute("value") or ""
            break
    if not tpl_val:
        return False, 0, f"القالب '{template_name}' غير موجود في قائمة القوالب المعتمدة."
    sels.nth(1).select_option(value=tpl_val)
    page.wait_for_timeout(400)

    page.get_by_role("button", name="Continue").first.click()
    page.wait_for_timeout(800)

    page.get_by_role("button", name="By Tag").first.click()
    page.wait_for_timeout(600)

    tag_clean = str(tag_name).strip()
    tag_btn = page.get_by_role("button", name=tag_clean, exact=True)
    if tag_btn.count() > 0 and tag_btn.first.is_visible():
        tag_btn.first.click()
    else:
        tag_inp = page.get_by_placeholder("Select above or type a tag…")
        if tag_inp.count() > 0:
            tag_inp.first.fill(tag_clean)
        else:
            return False, 0, f"التاج '{tag_clean}' غير متاح."

    page.wait_for_timeout(400)
    prev_btn = page.get_by_role("button", name="Preview Count")
    if prev_btn.count() > 0:
        prev_btn.first.click()
        page.wait_for_timeout(1500)

    body_txt = page.inner_text("body")
    m_cnt = re.search(r"(\d[\d,]*)\s+contacts?\s+match", body_txt, re.IGNORECASE)
    matched = int(m_cnt.group(1).replace(",", "")) if m_cnt else 0
    return True, matched, ""


def preview_campaign_setup(
    campaign_name: str,
    tag_name: str,
    sender: str = "97336366777",
    template_name: str = "campaign_the_absence_was_long",
    headless: bool = True,
) -> dict[str, Any]:
    """Read-only verification of Step 1 + Step 2 (By Tag -> Preview Count) WITHOUT creating/launching."""
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_preview_campaign_setup

            http_res = http_preview_campaign_setup(
                campaign_name=campaign_name,
                tag_name=tag_name,
                sender=sender,
                template_name=template_name,
                state_path=DEFAULT_STORAGE_STATE,
            )
            if http_res.get("ok") or not is_playwright_installed():
                return http_res
        except Exception:
            pass
    if not is_playwright_installed():
        return {"ok": False, "error": "Playwright not installed."}
    if not PROFILE_DIR.exists():
        return {"ok": False, "error": "Browser profile missing. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not _ensure_whatsapp_session(page):
            ctx.close()
            return {"ok": False, "error": "جلسة الواتساب منتهية — افتح Login Browser وسجّل دخول."}

        ok, matched, err = _select_campaign_step1_and_tag(page, campaign_name, tag_name, sender, template_name)
        ctx.close()

    if not ok:
        return {"ok": False, "error": err}
    return {
        "ok": True,
        "campaign_name": campaign_name,
        "tag_name": tag_name,
        "sender": sender,
        "template_name": template_name,
        "matched_recipients": matched,
    }


def create_scheduled_campaign(
    campaign_name: str,
    tag_name: str,
    schedule_date: str,
    schedule_time: str = "07:30",
    sender: str = "97336366777",
    template_name: str = "campaign_the_absence_was_long",
    headless: bool = True,
) -> dict[str, Any]:
    """Create & schedule a WhatsApp campaign on /campaign-hub/create.
    MUST ONLY be called after the owner taps the Telegram Approve inline button.
    """
    if DEFAULT_STORAGE_STATE.exists():
        try:
            from backend.http_erp_client import http_create_scheduled_campaign

            http_res = http_create_scheduled_campaign(
                campaign_name=campaign_name,
                tag_name=tag_name,
                schedule_date=schedule_date,
                schedule_time=schedule_time,
                sender=sender,
                template_name=template_name,
                state_path=DEFAULT_STORAGE_STATE,
            )
            if http_res.get("ok") or not is_playwright_installed():
                return http_res
        except Exception:
            pass
    if not is_playwright_installed():
        return {"ok": False, "error": "Playwright not installed."}
    if not PROFILE_DIR.exists():
        return {"ok": False, "error": "Browser profile missing. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not _ensure_whatsapp_session(page):
            ctx.close()
            return {"ok": False, "error": "جلسة الواتساب منتهية — افتح Login Browser وسجّل دخول."}

        ok, matched, err = _select_campaign_step1_and_tag(page, campaign_name, tag_name, sender, template_name)
        if not ok:
            ctx.close()
            return {"ok": False, "error": err}
        if matched <= 0:
            ctx.close()
            return {"ok": False, "error": f"التاج '{tag_name}' طلع 0 عملاء — تم إلغاء إنشاء الحملة للأمان."}

        # Step 2 -> Step 3
        vis_cont = [b for b in page.get_by_role("button", name="Continue").all() if b.is_visible()]
        if not vis_cont:
            ctx.close()
            return {"ok": False, "error": "لم يتم العثور على زر Continue في خطوة اختيار التاج."}
        vis_cont[-1].click()
        page.wait_for_timeout(900)

        # Step 3: Schedule for Later (default & safe) unless IMMEDIATE was explicitly approved
        if str(schedule_date).strip().upper() != "IMMEDIATE":
            sched_lbl = page.locator("label", has_text="Schedule for Later").first
            if sched_lbl.count() == 0:
                ctx.close()
                return {"ok": False, "error": "خيار Schedule for Later غير ظاهر."}
            sched_lbl.click()
            page.wait_for_timeout(600)
            dt_input = page.locator("input[type='datetime-local']").first
            if dt_input.count() == 0:
                ctx.close()
                return {"ok": False, "error": "خانة التاريخ والوقت غير ظاهرة."}
            dt_val = f"{schedule_date.strip()[:10]}T{schedule_time.strip()[:5]}"
            dt_input.fill(dt_val)
            page.wait_for_timeout(500)

        vis_rev = [b for b in page.get_by_role("button", name="Review").all() if b.is_visible()]
        if not vis_rev or vis_rev[-1].is_disabled():
            ctx.close()
            return {"ok": False, "error": "زر Review غير مفعل — تأكد أن وقت الجدولة في المستقبل."}
        vis_rev[-1].click()
        page.wait_for_timeout(1000)

        # Step 4: Submit (Schedule Campaign / Launch Now)
        submit_btn = page.locator("button[type='submit']").first
        if submit_btn.count() == 0 or not submit_btn.is_visible():
            ctx.close()
            return {"ok": False, "error": "لم يتم العثور على زر تأكيد إنشاء الحملة."}
        submit_btn.click()
        page.wait_for_timeout(2500)
        final_url = page.url
        ctx.close()

    return {
        "ok": True,
        "campaign_name": campaign_name,
        "tag_name": tag_name,
        "matched_recipients": matched,
        "sender": sender,
        "template_name": template_name,
        "schedule": f"{schedule_date} {schedule_time}",
        "final_url": final_url,
    }


def export_storage_state(
    out_path: Path | None = None,
    headless: bool = True,
) -> dict[str, Any]:
    """Export decrypted cross-platform cookies + localStorage from PROFILE_DIR to JSON
    (needed when migrating Windows DPAPI-encrypted Chromium profile to a Linux Cloud VM).
    """
    if not is_playwright_installed():
        return {"ok": False, "error": "Playwright is not installed."}
    if not PROFILE_DIR.exists():
        return {"ok": False, "error": "No saved browser login profile yet. Click Login Browser once."}

    from playwright.sync_api import sync_playwright

    dest = Path(out_path) if out_path else DEFAULT_STORAGE_STATE
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        state = ctx.storage_state(path=str(dest))
        ctx.close()

    return {
        "ok": True,
        "path": str(dest),
        "cookies_count": len(state.get("cookies") or []),
        "origins_count": len(state.get("origins") or []),
    }


def import_storage_state(
    state_path: Path | None = None,
    headless: bool = True,
) -> dict[str, Any]:
    """Import cross-platform storage_state JSON into this machine's persistent PROFILE_DIR
    (or validate directly via Pure-HTTP when running without Playwright on Render)
    and verify live WhatsApp & DMS authentication.
    """
    import json as _json

    src = Path(state_path) if state_path else DEFAULT_STORAGE_STATE
    if not src.exists():
        return {"ok": False, "error": f"Storage state file not found: {src}"}
    try:
        state = _json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return {"ok": False, "error": "Invalid storage state JSON."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to read storage state: {exc}"}

    cookies = state.get("cookies") or []
    if not is_playwright_installed():
        from backend.http_erp_client import http_pull_dilmun_snapshot

        snap = http_pull_dilmun_snapshot(state_path=src)
        return {
            "ok": True,
            "whatsapp_connected": bool(snap.get("whatsapp_connected")),
            "dms_connected": bool(snap.get("dms_connected")),
            "cookies_imported": len(cookies),
        }

    from playwright.sync_api import sync_playwright

    origins = state.get("origins") or []
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        ctx = _launch_persistent_ctx(p, headless=headless)
        if cookies:
            ctx.add_cookies(cookies)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for orig in origins:
            origin_url = orig.get("origin")
            ls_items = orig.get("localStorage") or []
            if not origin_url or not ls_items:
                continue
            try:
                page.goto(origin_url, wait_until="domcontentloaded", timeout=25000)
                for item in ls_items:
                    k = item.get("name")
                    v = item.get("value")
                    if k is not None and v is not None:
                        page.evaluate("([k, v]) => window.localStorage.setItem(k, v)", [k, v])
            except Exception:
                pass

        wa_ok = False
        dms_ok = False
        try:
            wa_ok = _ensure_whatsapp_session(page)
        except Exception:
            wa_ok = False
        try:
            page.goto(DMS_ORDERS_HISTORY_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1000)
            dms_ok = "/login" not in page.url.lower()
        except Exception:
            dms_ok = False
        ctx.close()

    save_erp_snapshot(
        {
            "whatsapp_connected": wa_ok,
            "dms_connected": dms_ok,
            "last_erp_sync_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": "storage_state_import",
        }
    )
    return {
        "ok": True,
        "whatsapp_connected": wa_ok,
        "dms_connected": dms_ok,
        "cookies_imported": len(cookies),
    }


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="1991 Laundry Playwright Sync Connector")
    parser.add_argument("--login", action="store_true", help="Open visible browser to sign in once")
    parser.add_argument("--headed", action="store_true", help="Run pull in visible browser window")
    parser.add_argument("--export-state", action="store_true", help="Export decrypted session cookies/localStorage")
    parser.add_argument("--import-state", action="store_true", help="Import session cookies/localStorage into profile")
    parser.add_argument("--state-file", default="", help="Optional custom path for storage_state JSON")
    args = parser.parse_args()

    sf = Path(args.state_file) if args.state_file else None
    if args.login:
        open_login_browser()
    elif args.export_state:
        print(json.dumps(export_storage_state(out_path=sf, headless=not args.headed), ensure_ascii=False, indent=2))
    elif args.import_state:
        print(json.dumps(import_storage_state(state_path=sf, headless=not args.headed), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(pull_dilmun_snapshot(headless=not args.headed), ensure_ascii=False, indent=2))
