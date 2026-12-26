"""Campaign-to-Order attribution matcher and WhatsApp chat signal classifier for 1991 Laundry."""
from __future__ import annotations

import re
from typing import Any

from backend.parser import normalize_digits

WIPES_TERMS = (
    "wipes",
    "wipe",
    "wips",
    "shoe wipes",
    "cleaning wipes",
    "وايبس",
    "شوز وايبس",
    "شو وايبس",
    "منديل",
    "مناديل",
    "wet wipe",
)

RESERVICE_TERMS = (
    "re-service",
    "reservice",
    "re service",
    "re-clean",
    "reclean",
    "اعادة خدمة",
    "إعادة خدمة",
    "اعاده خدمه",
    "اعادة تنظيف",
    "إعادة تنظيف",
    "تنظيف مرة ثانية",
    "تنظيف مره ثانيه",
    "مو نظيف",
    "مب نظيف",
    "ما تنظف",
    "ماتنظف",
    "ما نظف",
    "مانظف",
    "بقع الصابون",
    "not clean",
    "not properly cleaned",
    "didn't clean",
    "still dirty",
    "clean again",
)

REFIX_TERMS = (
    "refix",
    "re-fix",
    "re fix",
    "ريفكس",
    "تلف",
    "تالف",
    "انشق",
    "مقطوع",
    "انقطع",
    "انفك",
    "تفكك",
    "متفكك",
    "فك الخياطة",
    "اخترب",
    "خربان",
    "خراب",
    "خرب",
    "خربت",
    "باظ",
    "باظت",
    "تغير لون",
    "تغير لونه",
    "بهت",
    "ذاب",
    "تقشر",
    "احترق",
    "فرط",
    "ضرر",
    "تضرر",
    "اصلاح",
    "إصلاح",
    "ما يتصلح",
    "damage",
    "damaged",
    "torn",
    "ripped",
    "ruined",
    "discolor",
    "faded",
    "peeling",
)

COMPLAINT_TERMS = (
    "complain",
    "complaint",
    "شكوى",
    "مشتكي",
    "متضايق",
    "معصب",
    "زعلان",
    "ضايع",
    "ضاع",
    "مفقود",
    "غلط",
    "سيء",
    "سيئ",
    "missing",
    "lost",
    "unhappy",
    "bad service",
    "terrible",
)


def normalize_bh_phone(raw: str) -> str:
    """Normalize any Bahraini/Gulf phone format (e.g. +973 3393-3782 -> 33933782)."""
    digits = re.sub(r"\D", "", normalize_digits(str(raw or "")))
    if not digits:
        return ""
    if digits.startswith("00973") and len(digits) > 5:
        digits = digits[5:]
    elif digits.startswith("973") and len(digits) == 11:
        digits = digits[3:]
    elif digits.startswith("973") and len(digits) > 10:
        digits = digits[-8:]
    return digits


def extract_phones_from_text(raw_text: str) -> list[str]:
    """Extract unique normalized phone numbers from free text, WhatsApp lists, CSV, or tables."""
    norm = normalize_digits(str(raw_text or ""))
    # Find potential phone tokens (optional +, 7..15 digits with optional spaces/dashes)
    candidates = re.findall(r"(?<!\d)(?:\+?\d[\d\s\-]{6,14}\d)(?!\d)", norm)
    seen: set[str] = set()
    out: list[str] = []
    for cand in candidates:
        ph = normalize_bh_phone(cand)
        if len(ph) < 7:
            continue
        # Skip obvious date strings that collapsed into 8 digits starting with 202
        if re.match(r"^202\d{5}$", ph):
            continue
        if ph not in seen:
            seen.add(ph)
            out.append(ph)
    return out


def match_campaign_orders(
    campaign_phones: list[str],
    order_phones: list[str],
) -> dict[str, Any]:
    """Return customers who received a campaign AND placed an order (offers count + numbers)."""
    norm_campaign: list[str] = []
    camp_set: set[str] = set()
    for p in campaign_phones or []:
        np = normalize_bh_phone(p)
        if len(np) >= 7 and np not in camp_set:
            camp_set.add(np)
            norm_campaign.append(np)

    norm_orders: list[str] = []
    ord_set: set[str] = set()
    for p in order_phones or []:
        np = normalize_bh_phone(p)
        if len(np) >= 7 and np not in ord_set:
            ord_set.add(np)
            norm_orders.append(np)

    matched = [p for p in norm_orders if p in camp_set]
    offers_count = len(matched)
    camp_total = len(norm_campaign)
    conv_pct = round((offers_count / camp_total) * 100, 1) if camp_total else 0.0

    return {
        "matched_numbers": matched,
        "numbers_text": ", ".join(matched),
        "offers_count": offers_count,
        "campaign_total": camp_total,
        "orders_total": len(norm_orders),
        "conversion_rate_pct": conv_pct,
    }


def summarize_complaint_reason(text: str, category: str, is_old_refix: bool = False) -> str:
    """Return a concise Arabic/English reason suitable for the Manager WhatsApp Brief."""
    cat = str(category or "").strip().lower()
    if cat in ("re-service", "reservice"):
        return "re-service"
    if cat == "refix":
        return "old refix" if is_old_refix else "refix (تلف بالحذاء)"
    if cat == "wipes":
        return "استفسار وايبس"

    tl = normalize_digits(str(text or "")).lower()
    if any(k in tl for k in ("دلفري", "توصيل", "مندوب", "استلم", "مايه", "ليحين مايه", "تأخير", "تاخر", "موعد", "delivery", "driver", "late")):
        return "زبون متضايق من تأخير التوصيل"
    if any(k in tl for k in ("تنظيف", "سيئ", "سيء", "غسلته", "وصخ", "بقع", "ريحة", "جودة", "clean", "dirty")):
        return "زبون متضايق من جودة التنظيف"
    if any(k in tl for k in ("ضايع", "ضاع", "ناقص", "فقدان", "مفقود", "missing", "lost")):
        return "شكوى فقدان / قطعة ناقصة"
    if any(k in tl for k in ("فاتورة", "سعر", "غالي", "مبلغ", "حساب", "invoice", "price", "charge")):
        return "ملاحظة على الفاتورة / السعر"
    if any(k in tl for k in ("تردون", "ما تردون", "تأخر بالرد", "معاملة")):
        return "ملاحظة على تأخر الرد"
    return "شكوى خدمة عملاء"


def build_manager_complaint_summary(signal_details: list[dict[str, Any]]) -> str:
    """Aggregate brief reasons for 'other' complaints into a concise Manager summary string."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for item in signal_details or []:
        cat = str(item.get("category") or "").strip().lower()
        if not cat:
            tags = [str(t).lower() for t in (item.get("tags") or [])]
            if "refix" in tags:
                cat = "refix"
            elif "re-service" in tags or "reservice" in tags:
                cat = "re-service"
            elif "complaint" in tags or "other" in tags:
                cat = "other"
            elif "wipes" in tags:
                cat = "wipes"
        if cat not in ("other", "complaint"):
            continue
        reason = str(item.get("brief_reason") or "").strip()
        if not reason:
            reason = summarize_complaint_reason(
                str(item.get("quote") or item.get("snippet") or ""), "other"
            )
        if reason not in counts:
            counts[reason] = 0
            order.append(reason)
        counts[reason] += 1

    if not order:
        return ""
    parts: list[str] = []
    for r in order:
        c = counts[r]
        if c > 1:
            parts.append(f"{c} {r}")
        else:
            parts.append(r)
    return "، ".join(parts)


def classify_chat_signals(chats: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify daily chats into wipes inquiries, re-service, refix, and other complaints.

    Each chat dict may contain: {'id': str, 'text': str, 'labels': list[str], 'name': str, 'phone': str}.
    Each chat is counted at most once for wipes and at most once for complaint category
    (priority: refix > reservice > other_complaints).
    """
    wipes_hits: set[str] = set()
    reservice_hits: set[str] = set()
    refix_hits: set[str] = set()
    other_hits: set[str] = set()
    classified_items: list[dict[str, Any]] = []

    for idx, ch in enumerate(chats or []):
        cid = str(ch.get("id") or f"chat-{idx}")
        raw_txt = str(ch.get("text") or "").strip()
        txt = normalize_digits(raw_txt).lower()
        labels = [str(lb).lower() for lb in (ch.get("labels") or [])]
        label_blob = " ".join(labels)
        name = str(ch.get("name") or "").strip()
        phone = normalize_bh_phone(str(ch.get("phone") or "")) or str(ch.get("phone") or "").strip()
        quote = raw_txt.replace("\n", " | ")[:320]

        is_wipes = any(t in txt for t in WIPES_TERMS)
        if is_wipes:
            wipes_hits.add(cid)

        comp_cat = ""
        if any(t in txt for t in REFIX_TERMS):
            refix_hits.add(cid)
            comp_cat = "refix"
        elif any(t in txt for t in RESERVICE_TERMS):
            reservice_hits.add(cid)
            comp_cat = "re-service"
        elif "complain" in label_blob or any(t in txt for t in COMPLAINT_TERMS):
            other_hits.add(cid)
            comp_cat = "other"

        if comp_cat:
            classified_items.append(
                {
                    "id": cid,
                    "name": name,
                    "phone": phone,
                    "category": comp_cat,
                    "brief_reason": summarize_complaint_reason(raw_txt, comp_cat),
                    "quote": quote,
                }
            )
        elif is_wipes:
            classified_items.append(
                {
                    "id": cid,
                    "name": name,
                    "phone": phone,
                    "category": "wipes",
                    "brief_reason": summarize_complaint_reason(raw_txt, "wipes"),
                    "quote": quote,
                }
            )

    total_complaints = len(reservice_hits) + len(refix_hits) + len(other_hits)
    return {
        "wipes_inquiries": len(wipes_hits),
        "reservice_count": len(reservice_hits),
        "refix_count": len(refix_hits),
        "other_complaints": len(other_hits),
        "total_complaints": total_complaints,
        "classified_items": classified_items,
        "complaint_summary": build_manager_complaint_summary(classified_items),
    }
