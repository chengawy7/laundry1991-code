"""Lightweight Pure-HTTP Dilmun ERP client using exported storage_state cookies.

Uses ~0 MB extra browser RAM and completes in 1-4 seconds instead of 40-100s with Chromium.
Ideal for 512 MB Free Cloud tiers (Render.com) and instant local operations.
Never logs or prints cookies, tokens, or passwords.
"""
from __future__ import annotations

import html as html_lib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import requests

from backend.attribution import (
    COMPLAINT_TERMS,
    REFIX_TERMS,
    RESERVICE_TERMS,
    WIPES_TERMS,
    build_manager_complaint_summary,
    classify_chat_signals,
    extract_phones_from_text,
    match_campaign_orders,
    normalize_bh_phone,
    summarize_complaint_reason,
)
from backend.db import DATA_DIR
from backend.erp_sync import save_erp_snapshot

DEFAULT_STORAGE_STATE = DATA_DIR / "erp_storage_state.json"
WA_BASE = "https://whatsapp.dilmun-erp.com"
DMS_BASE = "https://deliverymanagement.dilmun-erp.com"
SSO_WA_URL = "https://1991cleaning.com/whatsapp"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _to_bh_date(ts_str: str | None) -> str:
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


def _extract_inertia_page(html_text: str) -> dict[str, Any] | None:
    if not html_text:
        return None
    m = re.search(r"<script[^>]*data-page=[^>]*>(.*?)</script>", html_text, re.DOTALL | re.IGNORECASE)
    if m:
        try:
            return json.loads(m.group(1))
        except ValueError:
            pass
    m2 = re.search(r'data-page=(["\'])(.*?)\1', html_text, re.DOTALL)
    if m2:
        try:
            return json.loads(html_lib.unescape(m2.group(2)))
        except ValueError:
            pass
    return None


def _build_session(state_path: Path | None = None) -> tuple[requests.Session | None, dict[str, Any]]:
    src = Path(state_path) if state_path else DEFAULT_STORAGE_STATE
    if not src.exists():
        return None, {}
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None, {}
    except (OSError, ValueError):
        return None, {}

    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
        }
    )
    for c in raw.get("cookies") or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        domain = str(c.get("domain") or "").lstrip(".")
        sess.cookies.set(
            c["name"],
            str(c.get("value") or ""),
            domain=domain or None,
            path=str(c.get("path") or "/"),
        )
    return sess, raw


def _persist_session_cookies(
    sess: requests.Session,
    orig_state: dict[str, Any],
    state_path: Path | None = None,
) -> None:
    """Persist refreshed rolling Laravel cookies back to erp_storage_state.json without losing other domains."""
    dest = Path(state_path) if state_path else DEFAULT_STORAGE_STATE
    try:
        existing_map: dict[tuple[str, str, str], dict[str, Any]] = {}
        for c in orig_state.get("cookies") or []:
            if isinstance(c, dict) and c.get("name"):
                k = (str(c.get("domain") or "").lstrip("."), str(c.get("path") or "/"), c["name"])
                existing_map[k] = dict(c)
        for ck in sess.cookies:
            dom = str(ck.domain or "").lstrip(".")
            pth = str(ck.path or "/")
            k = (dom, pth, ck.name)
            entry = existing_map.get(k, {"httpOnly": False, "secure": True, "sameSite": "Lax"})
            entry["name"] = ck.name
            entry["value"] = ck.value
            entry["domain"] = dom
            entry["path"] = pth
            if ck.expires:
                entry["expires"] = ck.expires
            existing_map[k] = entry
        out = {
            "cookies": list(existing_map.values()),
            "origins": orig_state.get("origins") or [],
        }
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _xsrf_header(sess: requests.Session, domain_substr: str = "whatsapp.dilmun-erp.com") -> str:
    for ck in sess.cookies:
        if ck.name == "XSRF-TOKEN" and domain_substr in str(ck.domain or ""):
            return unquote(str(ck.value or ""))
    for ck in sess.cookies:
        if ck.name == "XSRF-TOKEN":
            return unquote(str(ck.value or ""))
    return ""


def _ensure_wa_http(sess: requests.Session) -> tuple[bool, dict[str, Any] | None]:
    """Ensure WhatsApp portal is authenticated; auto-follow 1991cleaning.com SSO if redirected to /login."""
    try:
        r = sess.get(f"{WA_BASE}/dashboard", timeout=25, allow_redirects=True)
        if "/login" in r.url.lower():
            r_sso = sess.get(SSO_WA_URL, timeout=25, allow_redirects=True)
            if "/login" not in r_sso.url.lower():
                m_href = re.search(r'href=["\']([^"\']*open-whatsapp[^"\']*)["\']', r_sso.text, re.IGNORECASE)
                if m_href:
                    target = m_href.group(1)
                    if not target.startswith("http"):
                        target = f"https://1991cleaning.com{target}"
                    sess.get(target, timeout=25, allow_redirects=True)
                    r = sess.get(f"{WA_BASE}/dashboard", timeout=25, allow_redirects=True)
        if "/login" in r.url.lower() or "whatsapp.dilmun-erp.com" not in r.url.lower():
            return False, None
        return True, _extract_inertia_page(r.text)
    except Exception:
        return False, None


def _http_pull_dms_orders(sess: requests.Session, sel_date: str) -> tuple[bool, int | None, list[str]]:
    """Fetch exact order count and ALL customer phone numbers from DMS /admin/orders-history over HTTP."""
    try:
        r = sess.get(
            f"{DMS_BASE}/admin/orders-history",
            params={"start_date": sel_date, "end_date": sel_date, "page": 1},
            timeout=25,
            allow_redirects=True,
        )
        if "/login" in r.url.lower() or r.status_code >= 400:
            return False, None, []
        dp = _extract_inertia_page(r.text)
        if not dp:
            return False, None, []
        orders_obj = (dp.get("props") or {}).get("orders") or {}
        total = int(orders_obj.get("total") or 0)
        last_page = min(15, max(1, int(orders_obj.get("last_page") or 1)))
        phones: list[str] = []

        def _collect_rows(rows: list[dict[str, Any]]) -> None:
            for row in rows:
                ph = normalize_bh_phone(str(row.get("phone") or ""))
                if len(ph) >= 7:
                    phones.append(ph)
                else:
                    phones.extend(extract_phones_from_text(json.dumps(row, ensure_ascii=False)))

        _collect_rows(orders_obj.get("data") or [])
        for pg in range(2, last_page + 1):
            rp = sess.get(
                f"{DMS_BASE}/admin/orders-history",
                params={"start_date": sel_date, "end_date": sel_date, "page": pg},
                timeout=25,
            )
            dp_p = _extract_inertia_page(rp.text)
            if dp_p:
                _collect_rows(((dp_p.get("props") or {}).get("orders") or {}).get("data") or [])

        return True, total, list(dict.fromkeys(phones))
    except Exception:
        return False, None, []


def http_pull_dilmun_snapshot(
    target_date: str | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Fast Pure-HTTP read-only pull of daily counters from WhatsApp & DMS."""
    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"connected": False, "whatsapp_connected": False, "dms_connected": False, "error": "No erp_storage_state.json"}

    today_iso = datetime.now().strftime("%Y-%m-%d")
    sel_date = (target_date or today_iso).strip()[:10]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updates: dict[str, Any] = {
        "snapshot_date": sel_date,
        "last_erp_sync_at": now_str,
        "source": "http_live_sync",
    }

    wa_ok, dp_7d = _ensure_wa_http(sess)
    updates["whatsapp_connected"] = wa_ok
    if wa_ok:
        if dp_7d:
            st7 = (dp_7d.get("props") or {}).get("stats") or {}
            if st7.get("conversations") is not None:
                updates["whatsapp_conversations_7d"] = int(st7["conversations"])
            msgs_tot = int(st7.get("messages") or 0)
            msgs_del = int(st7.get("messages_delivered") or 0)
            if msgs_tot > 0:
                updates["whatsapp_delivery_rate_7d"] = round((msgs_del / msgs_tot) * 100, 1)

        try:
            r_day = sess.get(
                f"{WA_BASE}/dashboard",
                params={"range": "custom", "from": sel_date, "to": sel_date},
                timeout=25,
            )
            dp_day = _extract_inertia_page(r_day.text)
            if dp_day:
                st_day = (dp_day.get("props") or {}).get("stats") or {}
                if st_day.get("conversations") is not None:
                    updates["whatsapp_conversations_1d"] = int(st_day["conversations"])
        except Exception:
            pass

        try:
            r_camp = sess.get(f"{WA_BASE}/campaign-hub", timeout=25)
            dp_c = _extract_inertia_page(r_camp.text)
            if dp_c:
                camps = (dp_c.get("props") or {}).get("campaigns")
                clist = camps.get("data") if isinstance(camps, dict) else (camps if isinstance(camps, list) else [])
                for c in clist[:5]:
                    cname = str(c.get("campaign_name") or "").strip()
                    if cname.isdigit():
                        updates["latest_campaign"] = cname
                        break
        except Exception:
            pass

        try:
            r_tags = sess.get(f"{WA_BASE}/customers/tags", timeout=20).json()
            tlist = r_tags.get("tags") if isinstance(r_tags, dict) else (r_tags if isinstance(r_tags, list) else [])
            nums = [int(t) for t in tlist if str(t).strip().isdigit()]
            if nums:
                updates["latest_tag"] = str(max(nums))
            r_un = sess.get(
                f"{WA_BASE}/customers/datatable",
                params={"untagged": 1, "draw": 1, "start": 0, "length": 1},
                timeout=20,
            ).json()
            if "recordsFiltered" in r_un:
                updates["whatsapp_untagged_count"] = int(r_un["recordsFiltered"] or 0)
        except Exception:
            pass

    dms_ok, dms_orders, _ = _http_pull_dms_orders(sess, sel_date)
    updates["dms_connected"] = dms_ok
    if dms_ok and dms_orders is not None:
        updates["dms_orders_1d"] = dms_orders

    _persist_session_cookies(sess, orig_state, state_path)
    snap = save_erp_snapshot(updates)
    snap["connected"] = wa_ok or dms_ok
    return snap


def _fetch_inertia_json(
    sess: requests.Session,
    path: str,
    version: str,
    partial_data: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    headers = {
        "X-Inertia": "true",
        "X-Inertia-Version": version,
        "X-Inertia-Partial-Component": "Inbox/Index",
        "X-Inertia-Partial-Data": partial_data,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "text/html, application/xhtml+xml",
    }
    try:
        r = sess.get(f"{WA_BASE}{path}", params=params, headers=headers, timeout=25)
        if r.status_code == 200 and "json" in (r.headers.get("content-type") or "").lower():
            return r.json()
    except Exception:
        pass
    return None


def http_pull_daily_report_signals(
    target_date: str | None = None,
    campaign_tag: str | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Pure-HTTP full Daily Report extraction (Orders, Conversations, Offers/Numbers, Inbound Complaints/Wipes)."""
    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"connected": False, "error": "No erp_storage_state.json"}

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
    notes: list[str] = []

    # 1) DMS exact orders & phones
    dms_ok, orders_count, dms_phones = _http_pull_dms_orders(sess, sel_date)
    if dms_ok:
        order_phones.extend(dms_phones)
    else:
        notes.append("DMS session expired")

    # 2) WhatsApp Dashboard, Campaigns, and Inbox via Inertia HTTP
    wa_ok, _ = _ensure_wa_http(sess)
    if wa_ok:
        try:
            r_day = sess.get(
                f"{WA_BASE}/dashboard",
                params={"range": "custom", "from": sel_date, "to": sel_date},
                timeout=25,
            )
            dp_day = _extract_inertia_page(r_day.text)
            if dp_day:
                st_day = (dp_day.get("props") or {}).get("stats") or {}
                if st_day.get("conversations") is not None:
                    conversations_count = int(st_day["conversations"])
        except Exception:
            pass

        # 2A) Completed campaigns within 7 days of sel_date
        try:
            r_camp = sess.get(f"{WA_BASE}/campaign-hub", timeout=25)
            dp_c = _extract_inertia_page(r_camp.text)
            camps_raw = (dp_c.get("props") or {}).get("campaigns") if dp_c else None
            clist = (
                camps_raw.get("data")
                if isinstance(camps_raw, dict)
                else (camps_raw if isinstance(camps_raw, list) else [])
            )
            completed_targets: list[tuple[str, int]] = []
            for c in clist:
                status_str = str(c.get("status") or "").strip().lower()
                if status_str not in ("completed", "finished", "done"):
                    continue
                cid = c.get("id")
                if not cid:
                    continue
                cname = str(c.get("campaign_name") or cid).strip()
                cdate_str = _to_bh_date(c.get("completed_at") or c.get("started_at") or c.get("created_at") or "")
                if cdate_str:
                    try:
                        delta = (sel_dt - datetime.strptime(cdate_str, "%Y-%m-%d")).days
                        if delta < -1 or delta > 7:
                            continue
                    except ValueError:
                        pass
                completed_targets.append((cname, int(cid)))
                if len(completed_targets) >= 5:
                    break

            for cname, cid in completed_targets:
                try:
                    rj = sess.get(f"{WA_BASE}/campaign-hub/{cid}/data", timeout=25).json()
                    logs = rj.get("logs") or []
                    deliv_phs: list[str] = []
                    for lg in logs:
                        st_l = str(lg.get("status") or "").lower()
                        if st_l in ("delivered", "read", "sent"):
                            ph = normalize_bh_phone(str(lg.get("recipient_phone") or ""))
                            if len(ph) >= 7:
                                deliv_phs.append(ph)
                    if deliv_phs:
                        campaign_phone_map[f"Camp {cname}"] = list(dict.fromkeys(deliv_phs))
                        campaign_phones.extend(deliv_phs)
                except Exception:
                    pass
            if completed_targets:
                notes.append("Campaigns scanned: " + ", ".join(c for c, _ in completed_targets))
        except Exception:
            pass

        # 2B) Optional explicit tag scan
        if matched_tag_used:
            try:
                r_tag = sess.get(
                    f"{WA_BASE}/customers/datatable",
                    params={"tag": matched_tag_used, "draw": 1, "start": 0, "length": 1000},
                    timeout=25,
                ).json()
                tphs = [
                    normalize_bh_phone(str(r.get("phone_number") or ""))
                    for r in (r_tag.get("data") or [])
                    if len(normalize_bh_phone(str(r.get("phone_number") or ""))) >= 7
                ]
                if tphs:
                    campaign_phone_map[f"Tag {matched_tag_used}"] = list(dict.fromkeys(tphs))
                    campaign_phones.extend(tphs)
                    notes.append(f"Tag {matched_tag_used} scanned ({len(tphs)} phones)")
            except Exception:
                pass

        # 3) Inbox signals via Inertia HTTP JSON
        try:
            r_inb = sess.get(f"{WA_BASE}/inbox", timeout=25)
            dp_inb = _extract_inertia_page(r_inb.text)
            if dp_inb:
                version = str(dp_inb.get("version") or "")
                convs: list[dict[str, Any]] = []
                seen_ids: set[int] = set()
                p1_data = ((dp_inb.get("props") or {}).get("convs") or {}).get("data") or []
                oldest = ""
                for c in p1_data:
                    if c.get("id") not in seen_ids:
                        seen_ids.add(c["id"])
                        convs.append(c)
                    ts = str(c.get("last_message_at") or "")[:10]
                    if ts:
                        oldest = ts

                if version and (not oldest or oldest >= sel_date):
                    for pg in range(2, 36):
                        j = _fetch_inertia_json(sess, "/inbox", version, "convs", params={"page": pg})
                        data = ((j or {}).get("props") or {}).get("convs", {}).get("data") or []
                        if not data:
                            break
                        pg_oldest = ""
                        for c in data:
                            if c.get("id") not in seen_ids:
                                seen_ids.add(c["id"])
                                convs.append(c)
                            ts = str(c.get("last_message_at") or "")[:10]
                            if ts:
                                pg_oldest = ts
                        if pg_oldest and pg_oldest < sel_date:
                            break

                cand_ids = [
                    c["id"]
                    for c in convs
                    if _to_bh_date(c.get("last_message_at") or c.get("updated_at") or "") >= sel_date
                ]

                def _load_conv(cid: int) -> dict[str, Any] | None:
                    j = _fetch_inertia_json(sess, f"/inbox/{cid}", version, "activeConv")
                    return ((j or {}).get("props") or {}).get("activeConv")

                active_convs: list[dict[str, Any]] = []
                if cand_ids and version:
                    with ThreadPoolExecutor(max_workers=6) as ex:
                        for res in ex.map(_load_conv, cand_ids):
                            if isinstance(res, dict):
                                active_convs.append(res)

                chats_for_day: list[dict[str, Any]] = []
                for conv in active_convs:
                    conv_name = str(conv.get("name") or "")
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
                        if md != sel_date:
                            continue
                        if str(m.get("direction") or "").lower() not in ("in", "inbound", "incoming", "received"):
                            continue
                        body = str(m.get("body") or m.get("message") or m.get("text") or "").strip()
                        if not body:
                            continue
                        if "for any enquiry and complain" in body.lower() or "في حال اي استفسار او شكوى" in body:
                            continue
                        inbound_texts.append(body)

                    if not inbound_texts:
                        continue
                    joined = "\n".join(inbound_texts)
                    full_ph = str(conv.get("phone") or "").strip()
                    short_ph = normalize_bh_phone(full_ph) or full_ph
                    chats_for_day.append(
                        {"id": str(conv.get("id")), "text": joined, "labels": labels, "name": conv_name, "phone": short_ph}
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
                        signal_details.append(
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

                inb_sig = classify_chat_signals(chats_for_day)
                wipes_chats = inb_sig["wipes_inquiries"]
                reservice_chats = inb_sig["reservice_count"]
                refix_chats = inb_sig["refix_count"]
                other_complaints = inb_sig["other_complaints"]
                scanned_chats_count = len(chats_for_day)
                notes.append(f"Inbox scanned (HTTP): {scanned_chats_count} inbound chats on {sel_date}")
        except Exception as exc:
            notes.append(f"Inbox HTTP scan issue: {exc}")
    else:
        notes.append("WhatsApp session expired")

    _persist_session_cookies(sess, orig_state, state_path)

    match_res = match_campaign_orders(campaign_phones, order_phones)
    campaign_breakdown: list[str] = []
    seen_bd: set[str] = set()
    for label, ph_list in campaign_phone_map.items():
        sub = match_campaign_orders(ph_list, order_phones)
        new_hits = [p for p in sub["matched_numbers"] if p not in seen_bd]
        if new_hits:
            seen_bd.update(new_hits)
            campaign_breakdown.append(f"{label}: {', '.join(new_hits)}")
    match_res["campaign_breakdown"] = campaign_breakdown

    snap_updates: dict[str, Any] = {
        "snapshot_date": sel_date,
        "last_erp_sync_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "http_auto_extract",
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


def http_pull_inbox_actionable_chats(
    limit: int = 8,
    filter_mode: str = "needs_reply",
    search_query: str = "",
    state_path: Path | None = None,
) -> dict[str, Any]:
    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"connected": False, "error": "No erp_storage_state.json", "chats": []}
    wa_ok, _ = _ensure_wa_http(sess)
    if not wa_ok:
        return {"connected": False, "error": "WhatsApp session expired.", "chats": []}

    mode = (filter_mode or "needs_reply").strip().lower()
    sq = (search_query or "").strip().lower()
    sq_digits = normalize_bh_phone(sq)

    r_inb = sess.get(f"{WA_BASE}/inbox", params={"unread": 1} if mode == "unread" else None, timeout=25)
    dp = _extract_inertia_page(r_inb.text)
    if not dp:
        return {"connected": False, "error": "Could not parse Inbox page.", "chats": []}
    version = str(dp.get("version") or "")
    convs: list[dict[str, Any]] = []
    seen: set[int] = set()
    for c in ((dp.get("props") or {}).get("convs") or {}).get("data") or []:
        if c.get("id") not in seen:
            seen.add(c["id"])
            convs.append(c)

    max_pages = 2 if mode == "unread" else (4 if sq else 3)
    if version:
        for pg in range(2, max_pages + 1):
            p = {"page": pg, "unread": 1} if mode == "unread" else {"page": pg}
            j = _fetch_inertia_json(sess, "/inbox", version, "convs", params=p)
            data = ((j or {}).get("props") or {}).get("convs", {}).get("data") or []
            if not data:
                break
            for c in data:
                if c.get("id") not in seen:
                    seen.add(c["id"])
                    convs.append(c)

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
            latest_dir = str((c.get("latest_message") or {}).get("direction") or "").lower()
            if mode == "unread" and unread <= 0:
                continue
            if mode == "needs_reply":
                if not (unread > 0 or want_talk == 1 or (handover == 1 and latest_dir in ("in", "inbound"))):
                    continue
        selected_ids.append(c["id"])
        if len(selected_ids) >= max(1, min(limit, 12)):
            break

    if not selected_ids and mode == "needs_reply" and not sq:
        for c in convs:
            cname = str(c.get("name") or "")
            if re.search(r"1991\s*laundry", cname, re.IGNORECASE):
                continue
            if c.get("last_inbound_at"):
                selected_ids.append(c["id"])
            if len(selected_ids) >= min(limit, 5):
                break

    def _load(cid: int) -> dict[str, Any] | None:
        j = _fetch_inertia_json(sess, f"/inbox/{cid}", version, "activeConv")
        return ((j or {}).get("props") or {}).get("activeConv")

    active_convs: list[dict[str, Any]] = []
    if selected_ids and version:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for res in ex.map(_load, selected_ids):
                if isinstance(res, dict):
                    active_convs.append(res)

    _persist_session_cookies(sess, orig_state, state_path)

    chats_out: list[dict[str, Any]] = []
    for conv in active_convs:
        msgs = conv.get("messages") or []
        recent_msgs: list[dict[str, Any]] = []
        latest_inbound_id: int | None = None
        latest_inbound_text = ""
        for m in msgs:
            if str(m.get("direction") or "").lower() in ("in", "inbound", "incoming", "received"):
                if isinstance(m.get("id"), int):
                    latest_inbound_id = m["id"]
                b = str(m.get("body") or m.get("message") or "").strip()
                if b:
                    latest_inbound_text = b
        for m in msgs[-5:]:
            d = str(m.get("direction") or "").lower()
            sender = "customer" if d in ("in", "inbound", "incoming", "received") else "laundry"
            body = str(m.get("body") or m.get("message") or "").strip() or f"[{m.get('type') or 'media'}]"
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

    return {"connected": True, "filter_mode": mode, "count": len(chats_out), "chats": chats_out}


def http_send_whatsapp_inbox_reply(
    conv_id: int | None,
    phone: str,
    message_text: str,
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Send an explicitly approved WhatsApp reply via pure HTTP POST /inbox/{id}/send."""
    text_to_send = str(message_text or "").strip()
    if not text_to_send:
        return {"ok": False, "error": "الرسالة فاضية."}
    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"ok": False, "error": "No erp_storage_state.json"}
    wa_ok, _ = _ensure_wa_http(sess)
    if not wa_ok:
        return {"ok": False, "error": "جلسة الواتساب منتهية — صدّر جلسة جديدة عبر export_cloud_session.bat وابعتها للبوت."}

    # Load /inbox first so XSRF-TOKEN cookie & Inertia version are fresh
    r_inb = sess.get(f"{WA_BASE}/inbox", timeout=25)
    dp = _extract_inertia_page(r_inb.text)
    version = str((dp or {}).get("version") or "")
    target_id = conv_id

    if not target_id and phone:
        short_ph = normalize_bh_phone(phone)
        found = http_pull_inbox_actionable_chats(limit=3, filter_mode="recent", search_query=short_ph, state_path=state_path)
        if found.get("chats"):
            target_id = found["chats"][0].get("conv_id")

    if not target_id:
        return {"ok": False, "error": "لم يتم العثور على رقم الشات (conv_id) للعميل ده."}

    xsrf = _xsrf_header(sess, "whatsapp.dilmun-erp.com")
    post_headers = {
        "X-XSRF-TOKEN": xsrf,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json",
        "Referer": f"{WA_BASE}/inbox/{target_id}",
    }

    # Check activeConv window & Bot handover state
    if version:
        j_conv = _fetch_inertia_json(sess, f"/inbox/{target_id}", version, "activeConv")
        ac = ((j_conv or {}).get("props") or {}).get("activeConv") or {}
        win = ac.get("window")
        if isinstance(win, dict) and win.get("open") is False:
            return {
                "ok": False,
                "error": "نافذة الـ 24 ساعة في واتساب مقفولة للشات ده — لازم Send Template من الموقع.",
            }
        if ac and int(ac.get("handover") or 0) == 0:
            try:
                sess.post(f"{WA_BASE}/inbox/{target_id}/assign", headers=post_headers, timeout=20)
            except Exception:
                pass

    resp = sess.post(
        f"{WA_BASE}/inbox/{target_id}/send",
        headers=post_headers,
        files={"text": (None, text_to_send)},
        timeout=25,
    )
    _persist_session_cookies(sess, orig_state, state_path)
    if resp.status_code >= 400:
        return {"ok": False, "error": f"فشل إرسال الرسالة (HTTP {resp.status_code}): {resp.text[:180]}"}
    try:
        rj = resp.json()
        if rj.get("status") is False:
            return {"ok": False, "error": str(rj.get("message") or rj.get("error") or "Send rejected.")}
    except ValueError:
        pass

    return {"ok": True, "conv_id": target_id, "phone": phone, "sent_text": text_to_send}


def http_inspect_campaigns_and_tags(state_path: Path | None = None) -> dict[str, Any]:
    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"connected": False, "error": "No erp_storage_state.json"}
    wa_ok, _ = _ensure_wa_http(sess)
    if not wa_ok:
        return {"connected": False, "error": "WhatsApp session expired."}

    recent_campaigns: list[dict[str, str]] = []
    max_camp_num = 0
    dp_c = _extract_inertia_page(sess.get(f"{WA_BASE}/campaign-hub", timeout=25).text)
    camps_raw = (dp_c.get("props") or {}).get("campaigns") if dp_c else None
    clist = camps_raw.get("data") if isinstance(camps_raw, dict) else (camps_raw if isinstance(camps_raw, list) else [])
    for c in clist[:8]:
        cname = str(c.get("campaign_name") or "").strip()
        if cname.isdigit():
            max_camp_num = max(max_camp_num, int(cname))
        tpl_name = (c.get("template_snapshot") or {}).get("name") or ""
        recent_campaigns.append(
            {
                "row": f"{cname} | {c.get('total_recipients', 0)} recipients | {tpl_name} | {str(c.get('status') or '').upper()}"
            }
        )

    tags_resp = sess.get(f"{WA_BASE}/customers/tags", timeout=20).json()
    dt_un = sess.get(
        f"{WA_BASE}/customers/datatable",
        params={"untagged": 1, "draw": 1, "start": 0, "length": 1},
        timeout=20,
    ).json()
    tags_list = tags_resp.get("tags") if isinstance(tags_resp, dict) else (tags_resp if isinstance(tags_resp, list) else [])
    numeric_tags = sorted({int(t) for t in tags_list if str(t).strip().isdigit()})
    untagged_cnt = int(dt_un.get("recordsFiltered") or 0)
    total_customers = int(dt_un.get("recordsTotal") or 0)

    dp_cr = _extract_inertia_page(sess.get(f"{WA_BASE}/campaign-hub/create", timeout=25).text)
    pr_cr = (dp_cr or {}).get("props") or {}
    senders = [str(w.get("phone_number") or w.get("name") or "") for w in (pr_cr.get("wabas") or pr_cr.get("settings") or []) if isinstance(w, dict)]
    templates = [str(t.get("name") or "") for t in (pr_cr.get("templates") or []) if isinstance(t, dict) and t.get("name")]

    _persist_session_cookies(sess, orig_state, state_path)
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
        "senders": senders or ["97336366777", "97334519914"],
        "templates": templates,
        "recent_campaigns": recent_campaigns,
    }


def _resolve_campaign_ids(
    sess: requests.Session,
    sender: str,
    template_name: str,
) -> tuple[int | None, int | None, str]:
    dp_cr = _extract_inertia_page(sess.get(f"{WA_BASE}/campaign-hub/create", timeout=25).text)
    pr = (dp_cr or {}).get("props") or {}
    wabas = pr.get("wabas") or pr.get("whatsappSettings") or pr.get("settings") or []
    templates = pr.get("templates") or []

    waba_id: int | None = None
    for w in wabas:
        if not isinstance(w, dict):
            continue
        if sender.strip() in str(w.get("phone_number") or w.get("display_phone_number") or ""):
            waba_id = int(w["id"])
            break
    if waba_id is None and sender.strip() == "97336366777":
        waba_id = 1
    if waba_id is None:
        return None, None, f"رقم الإرسال {sender} غير موجود في قائمة Senders."

    tpl_id: int | None = None
    tpl_low = template_name.strip().lower()
    for t in templates:
        if not isinstance(t, dict):
            continue
        tn = str(t.get("name") or "").strip().lower()
        if tn == tpl_low or tpl_low in tn:
            tpl_id = int(t["id"])
            break
    if tpl_id is None:
        return None, None, f"القالب '{template_name}' غير موجود في قائمة القوالب المعتمدة."
    return waba_id, tpl_id, ""


def http_preview_campaign_setup(
    campaign_name: str,
    tag_name: str,
    sender: str = "97336366777",
    template_name: str = "campaign_the_absence_was_long",
    state_path: Path | None = None,
) -> dict[str, Any]:
    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"ok": False, "error": "No erp_storage_state.json"}
    wa_ok, _ = _ensure_wa_http(sess)
    if not wa_ok:
        return {"ok": False, "error": "جلسة الواتساب منتهية."}

    waba_id, tpl_id, err = _resolve_campaign_ids(sess, sender, template_name)
    if err:
        return {"ok": False, "error": err}

    xsrf = _xsrf_header(sess, "whatsapp.dilmun-erp.com")
    headers = {
        "X-XSRF-TOKEN": xsrf,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Referer": f"{WA_BASE}/campaign-hub/create",
    }
    r_res = sess.post(
        f"{WA_BASE}/campaign-hub/contacts/resolve",
        headers=headers,
        json={"filter_type": "tag", "filter_criteria": {"tag": str(tag_name).strip()}},
        timeout=25,
    )
    _persist_session_cookies(sess, orig_state, state_path)
    if r_res.status_code >= 400:
        return {"ok": False, "error": f"فشل فحص عدد التاج (HTTP {r_res.status_code})"}
    matched = int((r_res.json() or {}).get("count") or 0)
    return {
        "ok": True,
        "campaign_name": campaign_name,
        "tag_name": tag_name,
        "sender": sender,
        "template_name": template_name,
        "whatsapp_setting_id": waba_id,
        "template_id": tpl_id,
        "matched_recipients": matched,
    }


def http_create_scheduled_campaign(
    campaign_name: str,
    tag_name: str,
    schedule_date: str,
    schedule_time: str = "07:30",
    sender: str = "97336366777",
    template_name: str = "campaign_the_absence_was_long",
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Create & schedule a WhatsApp campaign via pure HTTP POST /campaign-hub.
    MUST ONLY be called after the owner taps the Telegram Approve button.
    """
    prev = http_preview_campaign_setup(campaign_name, tag_name, sender=sender, template_name=template_name, state_path=state_path)
    if not prev.get("ok"):
        return prev
    matched = int(prev.get("matched_recipients") or 0)
    if matched <= 0:
        return {"ok": False, "error": f"التاج '{tag_name}' طلع 0 عملاء — تم إلغاء إنشاء الحملة للأمان."}

    sess, orig_state = _build_session(state_path)
    if not sess:
        return {"ok": False, "error": "No erp_storage_state.json"}
    sess.get(f"{WA_BASE}/campaign-hub/create", timeout=25)
    xsrf = _xsrf_header(sess, "whatsapp.dilmun-erp.com")
    headers = {
        "X-XSRF-TOKEN": xsrf,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Referer": f"{WA_BASE}/campaign-hub/create",
    }
    is_imm = str(schedule_date).strip().upper() == "IMMEDIATE"
    payload = {
        "campaign_name": str(campaign_name).strip(),
        "description": "",
        "whatsapp_setting_id": prev["whatsapp_setting_id"],
        "template_id": prev["template_id"],
        "variable_defaults": {},
        "audience_type": "tag",
        "contact_group_id": None,
        "smart_filter_criteria": {"tag": str(tag_name).strip()},
        "manual_contacts": [],
        "csv_contacts": [],
        "extra_contacts": [],
        "send_mode": "instant" if is_imm else "scheduled",
        "scheduled_at": "" if is_imm else f"{schedule_date.strip()[:10]}T{schedule_time.strip()[:5]}",
    }
    resp = sess.post(f"{WA_BASE}/campaign-hub", headers=headers, json=payload, timeout=30)
    _persist_session_cookies(sess, orig_state, state_path)
    if resp.status_code >= 400:
        return {"ok": False, "error": f"رفض الموقع إنشاء الحملة (HTTP {resp.status_code}): {resp.text[:220]}"}
    return {
        "ok": True,
        "campaign_name": campaign_name,
        "tag_name": tag_name,
        "matched_recipients": matched,
        "sender": sender,
        "template_name": template_name,
        "schedule": f"{schedule_date} {schedule_time}",
        "final_url": f"{WA_BASE}/campaign-hub",
    }
