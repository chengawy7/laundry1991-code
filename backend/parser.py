"""Smart bilingual (Bahraini Arabic + English) random complaint text parser."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

ARABIC_DIGITS_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

SHOE_KEYWORDS = [
    "جوتي", "جواتي", "كوتشي", "كوتش", "حذاء", "احذية", "أحذية", "نعال", "شوز",
    "سنيكر", "سنيكرز", "بوت", "كعب", "صندل", "شبشب",
    "shoe", "shoes", "sneaker", "sneakers", "boot", "boots", "loafer", "loafers",
    "sandal", "sandals", "heel", "heels", "slides", "footwear",
    "nike", "نايك", "نايكي", "adidas", "أديداس", "اديداس", "new balance", "نيو بالانس",
    "gucci", "قوتشي", "جوتشي", "puma", "بوما", "skechers", "سكتشرز", "vans", "فانز",
    "jordan", "جوردن", "yeezy", "ييزي", "converse", "كونفرس", "crocs", "كروكس",
    "asics", "balenciaga", "timberland", "dior", "lv", "louis vuitton", "on running",
]

CLOTHES_KEYWORDS = [
    "عباية", "عبايه", "دفة", "دفع", "ثوب", "دشداشة", "دشداشه", "غترة", "غتره", "شماغ",
    "قميص", "بنطلون", "فستان", "جاكيت", "بدلة", "بدله", "بلوزة", "تيشيرت", "بطانية",
    "مفرش", "ستارة", "زولية", "سجادة", "شنطة", "شنطه", "حقيبة", "ملابس", "هدوم", "قطعة",
    "abaya", "thobe", "shirt", "t-shirt", "pants", "trousers", "dress", "jacket",
    "suit", "coat", "blanket", "curtain", "carpet", "bag", "clothes", "garment",
]

LOSS_KEYWORDS = [
    "فقدان", "فقد", "ضايع", "ضايعة", "ضايعه", "ضاع", "ضاعت", "مفقود", "مفقودة", "مفقوده",
    "ما حصلوه", "ما لقوه", "ما لقيناه", "اختفى", "اختفت", "ناقص", "ناقصة",
    "lost", "missing", "misplaced", "loss",
]

ANGRY_KEYWORDS = [
    "متضايق", "متضايقة", "متضايقه", "معصب", "معصبة", "معصبه", "زعلان", "زعلانة", "زعلانه",
    "غاضب", "غاضبة", "مشتكي", "يشتكي", "تشتكي", "مهدد", "مستاء", "عاجل", "ضروري",
    "مستعجل", "مستعجلة", "angry", "upset", "furious", "mad", "urgent", "escalated", "vip",
]

FOLLOWUP_KEYWORDS = [
    "اتصال", "نتصل", "نكلمه", "نكلمها", "كلموه", "تواصل", "نتواصل", "متابعة", "متابعه",
    "يبيله اتصال", "يبيله متابعة", "يبيلها اتصال", "رد عليه", "رد عليها", "نرجع له",
    "call", "follow up", "followup", "follow-up", "contact", "callback",
]

COLOR_WORDS = {
    "أبيض", "ابيض", "أسود", "اسود", "أزرق", "ازرق", "أحمر", "احمر", "أخضر", "اخضر",
    "رمادي", "رصاصي", "بني", "بيج", "وردي", "أصفر", "اصفر", "كحلي", "ذهبي", "فضي",
    "سوداء", "بيضاء", "زرقاء", "حمراء", "جلد", "شمواه", "قماش", "حرير", "مطرزة",
    "white", "black", "blue", "red", "green", "grey", "gray", "brown", "beige", "pink",
    "leather", "suede", "navy", "gold", "silver",
}


def normalize_digits(text: str) -> str:
    return text.translate(ARABIC_DIGITS_MAP)


def _extract_date(norm_text: str, today: date) -> str:
    # 1) YYYY-MM-DD or YYYY/MM/DD
    m = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", norm_text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass

    # 2) DD/MM/YYYY or DD-MM-YYYY or DD/MM/YY
    m = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2}|\d{2})\b", norm_text)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            pass

    # 3) DD/MM (assume current year)
    m = re.search(r"(?:تاريخ|يوم|date)?\s*\b(\d{1,2})/(\d{1,2})\b", norm_text, re.IGNORECASE)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        if 1 <= d <= 31 and 1 <= mo <= 12:
            try:
                return date(today.year, mo, d).isoformat()
            except ValueError:
                pass

    lower = norm_text.lower()
    if any(k in lower for k in ("أمس", "امس", "البارحة", "البارحه", "yesterday")):
        return (today - timedelta(days=1)).isoformat()

    return today.isoformat()


def _extract_order_number(norm_text: str) -> str:
    patterns = [
        r"(?:أوردر|اوردر|فاتورة|فاتوره|طلب|رقم الطلب|رقم الفاتورة|order|ord|invoice|inv|receipt)\s*(?:رقم|#|no\.?|:|-)?\s*#?([A-Za-z0-9-]{2,16})",
        r"#([A-Za-z0-9-]{3,12})\b",
    ]
    for pat in patterns:
        m = re.search(pat, norm_text, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip("-:# ")
            if any(ch.isdigit() for ch in candidate):
                return candidate
    return ""


def _extract_phone(norm_text: str, order_number: str) -> str:
    # Remove dates so they aren't confused with phones
    cleaned = re.sub(r"\b\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\b", " ", norm_text)
    if order_number:
        cleaned = cleaned.replace(order_number, " ")

    # Bahraini mobile/landline with optional +973 / 00973
    m = re.search(r"(?:\+?973|00973)[\s-]*([1367]\d{7})\b", cleaned)
    if m:
        return f"+973 {m.group(1)}"

    m = re.search(r"(?<!\d)([36]\d{7}|17\d{6})(?!\d)", cleaned)
    if m:
        return m.group(1)

    # Generic 9-13 digit phone number (e.g. GCC/international)
    m = re.search(r"(?<!\d)(\+?\d{9,13})(?!\d)", cleaned)
    if m:
        return m.group(1)

    return ""


def _extract_cost_bhd(norm_text: str) -> float:
    # Check fils first (e.g. 500 فلس / 750 fils)
    m_fils = re.search(r"\b(\d{2,4})\s*(?:فلس|fils)\b", norm_text, re.IGNORECASE)
    fils_val = float(m_fils.group(1)) / 1000.0 if m_fils else 0.0

    # Check dinars
    patterns = [
        r"\b(\d+(?:\.\d{1,3})?)\s*(?:د\.?ب\.?|دينار|دنانير|bhd|bd)\b",
        r"\b(?:bhd|bd)\s*(\d+(?:\.\d{1,3})?)\b",
        r"(?:كلف|كلفت|التكلفة|التكلفه|تعويض|بمبلغ|مبلغ|cost|paid|compensation)\s*[:=-]?\s*(\d+(?:\.\d{1,3})?)\b",
    ]
    for pat in patterns:
        m = re.search(pat, norm_text, re.IGNORECASE)
        if m:
            try:
                val = float(m.group(1))
                if val < 10000:
                    return round(val + fils_val, 3)
            except ValueError:
                pass

    return round(fils_val, 3)


def _extract_item(norm_text: str) -> tuple[str, str]:
    lower = norm_text.lower()
    shoe_hits = [kw for kw in SHOE_KEYWORDS if kw in lower]
    clothes_hits = [kw for kw in CLOTHES_KEYWORDS if kw in lower]

    if shoe_hits:
        category = "shoes"
        anchor = shoe_hits[0]
    elif clothes_hits:
        category = "clothes"
        anchor = clothes_hits[0]
    else:
        category = "shoes"
        anchor = ""

    if not anchor:
        return category, ""

    # Capture a short natural description around the matched keyword
    tokens = re.findall(r"[\w\u0600-\u06FF'-]+", norm_text)
    anchor_idx = -1
    for i, tok in enumerate(tokens):
        if anchor in tok.lower():
            anchor_idx = i
            break

    if anchor_idx == -1:
        return category, anchor

    collected = [tokens[anchor_idx]]
    # Include up to 3 trailing words if they are brand/color/descriptor (not dates/phones/verbs)
    stop_words = {
        "تاريخ", "يوم", "أوردر", "اوردر", "فاتورة", "الزبون", "العميل", "متضايق", "معصب",
        "عقب", "بعد", "قبل", "الغسيل", "انشق", "فك", "اخترب", "تلف", "ضايع", "ضاع",
        "order", "date", "customer", "angry", "upset", "after", "before", "wash", "washing",
    }
    for tok in tokens[anchor_idx + 1 : anchor_idx + 4]:
        tl = tok.lower()
        if tl in stop_words or re.match(r"^\d{4,}$", tok):
            break
        if tl in COLOR_WORDS or any(k in tl for k in SHOE_KEYWORDS + CLOTHES_KEYWORDS) or len(collected) < 3:
            collected.append(tok)
        else:
            break

    return category, " ".join(collected[:4]).strip()


def _extract_customer_name(norm_text: str, phone: str, order_number: str) -> str:
    # 1) Explicit labeled name
    m = re.search(
        r"(?:اسم الزبون|اسم العميل|الزبون|العميل|الاسم|customer\s*name|customer|name)\s*[:=-]\s*([^\n,،|#0-9]{2,35})",
        norm_text,
        re.IGNORECASE,
    )
    if m:
        candidate = m.group(1).strip(" -:\t")
        # Stop before known non-name keywords
        for cut in ("أوردر", "اوردر", "فاتورة", "جوتي", "كوتشي", "عباية", "تاريخ", "order", "shoe"):
            idx = candidate.lower().find(cut)
            if idx > 1:
                candidate = candidate[:idx].strip()
        if len(candidate) >= 2:
            return candidate

    # 2) Leading clean words before phone / order / item / WhatsApp timestamp
    first_line = norm_text.strip().splitlines()[0]
    first_line = re.sub(r"^\[[^\]]+\]\s*", "", first_line)  # Strip [20/12/2026, 4:15 PM]
    if phone:
        first_line = first_line.replace(phone, " | ")
        first_line = first_line.replace(phone.replace("+973 ", ""), " | ")
    if order_number:
        first_line = first_line.replace(order_number, " | ")

    # Split at first digit or separator or item/status keyword
    tokens = re.findall(r"[\w\u0600-\u06FF]+", first_line)
    stop_tokens = set(
        SHOE_KEYWORDS
        + CLOTHES_KEYWORDS
        + LOSS_KEYWORDS
        + ANGRY_KEYWORDS
        + FOLLOWUP_KEYWORDS
        + [
            "أوردر", "اوردر", "فاتورة", "فاتوره", "طلب", "تاريخ", "يوم", "حالة", "شكوى",
            "تلف", "فقدان", "عندي", "في", "من", "على", "order", "case", "complaint", "issue",
            "damage", "damaged", "lost", "missing", "date", "today", "yesterday",
        ]
    )
    name_words: list[str] = []
    for tok in tokens:
        tl = tok.lower()
        if any(ch.isdigit() for ch in tok) or tl in stop_tokens:
            break
        if len(tok) >= 2:
            name_words.append(tok)
        if len(name_words) >= 3:
            break

    if name_words:
        return " ".join(name_words)

    return "زبون غير محدد"


def parse_random_complaint(raw_text: str, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    original = (raw_text or "").strip()
    norm = normalize_digits(original)
    lower = norm.lower()

    order_number = _extract_order_number(norm)
    customer_phone = _extract_phone(norm, order_number)
    complaint_date = _extract_date(norm, today)
    issue_type = "loss" if any(kw in lower for kw in LOSS_KEYWORDS) else "damage"
    item_category, item_description = _extract_item(norm)
    is_angry = 1 if any(kw in lower for kw in ANGRY_KEYWORDS) else 0
    needs_followup = 1 if (is_angry == 1 or any(kw in lower for kw in FOLLOWUP_KEYWORDS)) else 0
    cost_bhd = _extract_cost_bhd(norm)
    customer_name = _extract_customer_name(norm, customer_phone, order_number)

    # Infer status / resolution / fault_source if clearly stated
    status = "pending"
    fault_source = "pending_check"
    resolution_type = "none"

    if any(k in lower for k in ("مو من عندنا", "مو من المغسلة", "الضرر من قبل", "قبل الغسيل كان", "pre-existing", "rejected")):
        status = "rejected"
        fault_source = "pre_existing"
        resolution_type = "rejected_preexisting"
    elif any(k in lower for k in ("خلصت", "انحلت", "تم الحل", "تم التسليم", "مغلقة", "closed", "resolved")):
        status = "closed"
        fault_source = "our_fault"
        if any(k in lower for k in ("تعويض", "عوضناه", "عوضنا", "compensated", "compensation")):
            resolution_type = "compensated"
        elif any(k in lower for k in ("حصلناه", "لقيناه", "found")):
            resolution_type = "found"
        else:
            resolution_type = "repaired"
    elif any(k in lower for k in ("ما يتصلح", "مايتصلح", "لا يتصلح", "بانتظار التعويض", "نعوض", "تعويض", "unrepairable", "compensation")):
        status = "awaiting_compensation"
        fault_source = "our_fault"
    elif any(k in lower for k in ("تحت التصليح", "وديناه التصليح", "في التصليح", "يتصلح", "under repair", "repair shop")):
        status = "under_repair"
        fault_source = "our_fault"

    followup_note = ""
    if needs_followup:
        followup_note = "الزبون متضايق ويبيله اتصال ومتابعة" if is_angry else "يبيله اتصال ومتابعة"

    return {
        "customer_name": customer_name,
        "customer_phone": customer_phone,
        "order_number": order_number,
        "complaint_date": complaint_date,
        "item_category": item_category,
        "item_description": item_description,
        "issue_type": issue_type,
        "fault_source": fault_source,
        "status": status,
        "resolution_type": resolution_type,
        "cost_bhd": cost_bhd,
        "is_angry": is_angry,
        "needs_followup": needs_followup,
        "followup_note": followup_note,
        "comments": original,
        "raw_input": original,
    }


# ---------------------------------------------------------------------------
# Daily WhatsApp Report Formatter & Parser + Bulk Customer Follow-up Parser
# ---------------------------------------------------------------------------
def _format_custom_wa_line(item: dict[str, Any]) -> str | None:
    if not isinstance(item, dict):
        return None
    label = str(item.get("label") or "").strip()
    value = str(item.get("value") or "").strip()
    if not label:
        return None
    if item.get("pinned") and value == "":
        return None
    section = "bottom" if item.get("section") == "bottom" else "top"
    label_clean = label.rstrip(" :").strip()
    if not label_clean:
        return None
    if section == "top":
        if ":" in label:
            return f"{label_clean} : {value}".strip() if value else label_clean
        return f"{label_clean} {value}".strip()
    if value != "":
        return f"{label_clean} : {value}".rstrip(" :")
    return label_clean


def format_daily_whatsapp(data: dict[str, Any]) -> str:
    """Version 1 — Manager Brief WhatsApp Daily Report."""
    orders = int(data.get("orders_count") or 0)
    reservice = int(data.get("reservice_count") or 0)
    refix = int(data.get("refix_count") or 0)
    refix_is_old = bool(data.get("refix_is_old"))
    other = int(data.get("other_complaints") or 0)
    total_complaints = int(
        data.get("total_complaints")
        if data.get("total_complaints") is not None
        else (reservice + refix + other)
    )
    complaint_summary = str(data.get("complaint_summary") or "").strip()
    conversations = int(data.get("conversations_count") or 0)
    wipes = int(data.get("wipes_inquiries") or 0)
    offers = int(data.get("offers_inquiries") or 0)
    numbers = str(data.get("contact_numbers") or "").strip() or "-"

    raw_cf = data.get("custom_fields")
    if raw_cf is None:
        raw_cf = data.get("custom_fields_json")
    if isinstance(raw_cf, str):
        try:
            custom_fields = json.loads(raw_cf)
        except (TypeError, ValueError):
            custom_fields = []
    elif isinstance(raw_cf, list):
        custom_fields = raw_cf
    else:
        custom_fields = []

    top_lines: list[str] = []
    bottom_lines: list[str] = []
    for cf in custom_fields:
        formatted = _format_custom_wa_line(cf)
        if not formatted:
            continue
        if cf.get("section") == "bottom":
            bottom_lines.append(formatted)
        else:
            top_lines.append(formatted)

    parts: list[str] = []
    if reservice > 0:
        parts.append(f"{reservice} re-service")
    if refix > 0:
        parts.append(f"{refix} {'old refix' if refix_is_old else 'refix'}")
    if other > 0:
        if complaint_summary:
            parts.append(complaint_summary)
        else:
            parts.append(f"{other} other")

    breakdown = f" ({', '.join(parts)})" if (total_complaints > 0 and parts) else ""

    lines = [
        f"orders {orders}",
        f"re-service {reservice}",
    ]
    if refix > 0 and not refix_is_old:
        lines.append(f"refix {refix}")
    lines.extend(
        [
            f"complaints {total_complaints}{breakdown}",
            *top_lines,
            "",
            f"conversations {conversations}",
            f"wipes inquires : {wipes}",
            f"offers : {offers}",
            f"numbers {numbers}",
            *bottom_lines,
        ]
    )
    return "\n".join(lines)


def format_daily_detailed_report(data: dict[str, Any]) -> str:
    """Version 2 — Hazem's Detailed Personal Copy (with customer phones, quotes & campaign breakdown)."""
    date_dmy = str(data.get("date_dmy") or data.get("report_date") or "").strip()
    weekday_ar = str(data.get("weekday_ar") or "").strip()
    header_day = f"{date_dmy} ({weekday_ar})" if weekday_ar else date_dmy

    orders = int(data.get("orders_count") or 0)
    reservice = int(data.get("reservice_count") or 0)
    refix = int(data.get("refix_count") or 0)
    refix_is_old = bool(data.get("refix_is_old"))
    other = int(data.get("other_complaints") or 0)
    total_complaints = int(
        data.get("total_complaints")
        if data.get("total_complaints") is not None
        else (reservice + refix + other)
    )
    complaint_summary = str(data.get("complaint_summary") or "").strip()
    conversations = int(data.get("conversations_count") or 0)
    wipes = int(data.get("wipes_inquiries") or 0)
    offers = int(data.get("offers_inquiries") or 0)
    numbers = str(data.get("contact_numbers") or "").strip() or "-"
    notes = str(data.get("notes") or "").strip()

    raw_det = data.get("details")
    if raw_det is None:
        raw_det = data.get("details_json")
    if isinstance(raw_det, str):
        try:
            details = json.loads(raw_det)
        except (TypeError, ValueError):
            details = {}
    elif isinstance(raw_det, dict):
        details = raw_det
    else:
        details = {}

    signal_details = details.get("signal_details") if isinstance(details.get("signal_details"), list) else []
    campaign_breakdown = (
        details.get("campaign_breakdown") if isinstance(details.get("campaign_breakdown"), list) else []
    )

    parts: list[str] = []
    if reservice > 0:
        parts.append(f"{reservice} re-service")
    if refix > 0:
        parts.append(f"{refix} {'old refix' if refix_is_old else 'refix'}")
    if other > 0:
        parts.append(complaint_summary if complaint_summary else f"{other} other")
    breakdown = f" ({', '.join(parts)})" if (total_complaints > 0 and parts) else ""

    lines = [
        f"📋 التقرير اليومي التفصيلي (نسخة حازم) — {header_day}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"orders {orders}",
        f"re-service {reservice}",
        f"refix {refix}{' (old refix)' if (refix > 0 and refix_is_old) else ''}",
        f"complaints {total_complaints}{breakdown}",
        "",
        f"conversations {conversations}",
        f"wipes inquires : {wipes}",
        f"offers : {offers}",
        f"numbers {numbers}",
    ]

    lines.append("")
    lines.append("🎯 تفاصيل أرقام العروض (Offers Breakdown):")
    if campaign_breakdown:
        for cb in campaign_breakdown:
            lines.append(f"• {cb}")
    elif offers > 0 and numbers != "-":
        lines.append(f"• الأرقام: {numbers}")
    else:
        lines.append("• لا يوجد")

    comp_items = [
        it
        for it in signal_details
        if isinstance(it, dict) and str(it.get("category") or "").lower() != "wipes"
    ]
    wipes_items = [
        it
        for it in signal_details
        if isinstance(it, dict) and str(it.get("category") or "").lower() == "wipes"
    ]

    lines.append("")
    lines.append("⚠️ تفاصيل الشكاوى والـ Re-service والـ Refix (أرقام العملاء ونص الشكوى):")
    if comp_items:
        cat_labels = {
            "re-service": "Re-service",
            "reservice": "Re-service",
            "refix": "Refix - تلف",
            "other": "Complaint",
            "complaint": "Complaint",
        }
        for it in comp_items:
            cat_raw = str(it.get("category") or "other").lower()
            cat_lbl = cat_labels.get(cat_raw, cat_raw)
            cname = str(it.get("name") or "عميل").strip()
            cphone = str(it.get("phone") or it.get("full_phone") or "—").strip()
            reason = str(it.get("brief_reason") or "").strip()
            quote = str(it.get("quote") or it.get("snippet") or "").strip()
            reason_part = f" — {reason}" if reason else ""
            lines.append(f"• [{cat_lbl}] {cname} ({cphone}){reason_part}")
            if quote:
                lines.append(f'  💬 نص رسالة العميل: "{quote}"')
    elif total_complaints == 0:
        lines.append("• لا توجد شكاوى مسجلة في هذا اليوم")
    else:
        lines.append("• (لا توجد تفاصيل شات محفوظة — يمكنك إعادة السحب بـ Auto-Extract)")

    if wipes_items:
        lines.append("")
        lines.append("🧻 استفسارات الـ Wipes:")
        for it in wipes_items:
            cname = str(it.get("name") or "عميل").strip()
            cphone = str(it.get("phone") or it.get("full_phone") or "—").strip()
            quote = str(it.get("quote") or it.get("snippet") or "").strip()
            lines.append(f"• {cname} ({cphone})")
            if quote:
                lines.append(f'  💬 "{quote}"')

    if notes and not comp_items:
        lines.append("")
        lines.append(f"📝 ملاحظات: {notes}")

    return "\n".join(lines)


def parse_daily_report_text(raw_text: str, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    norm = normalize_digits((raw_text or "").strip())
    report_date = _extract_date(norm, today)

    def _find_int(patterns: list[str]) -> int:
        for pat in patterns:
            m = re.search(pat, norm, re.IGNORECASE)
            if m:
                for g in m.groups():
                    if g and g.isdigit():
                        return int(g)
        return 0

    orders_count = _find_int([
        r"(?:orders?|أوردرات|اوردرات|الطلبات|طلبات)\s*[:=-]?\s*(\d+)",
    ])
    conversations_count = _find_int([
        r"(?:conversations?|chats?|محادثات|المحادثات)\s*[:=-]?\s*(\d+)",
    ])
    reservice_count = _find_int([
        r"(?:re-?service|ريسيرفس|إعادة خدمة|اعادة خدمة)\s*[:=-]?\s*(\d+)",
        r"(\d+)\s*(?:re-?service|ريسيرفس|إعادة خدمة|اعادة خدمة)",
    ])

    # Check refix & whether it's marked old refix
    refix_count = 0
    refix_is_old = 0
    m_rf1 = re.search(r"(\d+)\s*(old\s+|قديم[ة]?\s+)?(?:re-?fix|ريفكس|إصلاح|اصلاح)", norm, re.IGNORECASE)
    m_rf2 = re.search(r"(old\s+|قديم[ة]?\s+)?(?:re-?fix|ريفكس|إصلاح|اصلاح)\s*(قديم[ة]?)?\s*[:=-]?\s*(\d+)", norm, re.IGNORECASE)
    if m_rf1:
        refix_count = int(m_rf1.group(1))
        if m_rf1.group(2):
            refix_is_old = 1
    elif m_rf2:
        refix_count = int(m_rf2.group(3))
        if m_rf2.group(1) or m_rf2.group(2):
            refix_is_old = 1
    if re.search(r"\bold\s+re-?fix\b|ريفكس\s+قديم", norm, re.IGNORECASE):
        refix_is_old = 1

    other_complaints = _find_int([
        r"(\d+)\s*(?:other|أخرى|اخرى)",
        r"(?:other|أخرى|اخرى)\s*[:=-]?\s*(\d+)",
    ])

    explicit_complaints = _find_int([
        r"(?:complaints?|شكاوى|الشكاوى|شكوى)\s*[:=-]?\s*(\d+)",
    ])
    computed_sum = reservice_count + refix_count + other_complaints
    total_complaints = max(explicit_complaints, computed_sum)

    wipes_inquiries = _find_int([
        r"(?:wipes?(?:\s+inquir\w*)?|وايبس)\s*[:=-]?\s*(\d+)",
    ])
    offers_inquiries = _find_int([
        r"(?:offers?(?:\s+inquir\w*)?|عروض|العروض|أوفرز|اوفرز)\s*[:=-]?\s*(\d+)",
    ])

    contact_numbers = ""
    m_num = re.search(r"(?:numbers?|أرقام|ارقام|الرقم|رقم)\s*[:=-]?\s*([+\d][\d\s,+/\\-]{5,})", norm, re.IGNORECASE)
    if m_num:
        contact_numbers = m_num.group(1).strip(" ,;-")

    # Detect unrecognized lines as custom fields
    known_line_re = re.compile(
        r"^(?:orders?|أوردرات|اوردرات|الطلبات|طلبات|re-?service|ريسيرفس|إعادة خدمة|اعادة خدمة|"
        r"complaints?|شكاوى|الشكاوى|شكوى|(?:old\s+)?re-?fix|ريفكس|إصلاح|اصلاح|other|أخرى|اخرى|"
        r"conversations?|chats?|محادثات|المحادثات|wipes?(?:\s+inquir\w*)?|وايبس|"
        r"offers?(?:\s+inquir\w*)?|عروض|العروض|أوفرز|اوفرز|numbers?|أرقام|ارقام|الرقم|رقم)\b",
        re.IGNORECASE,
    )
    standalone_date_re = re.compile(r"^(?:تاريخ|date)?\s*\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?$", re.IGNORECASE)
    conv_header_re = re.compile(r"^(?:conversations?|chats?|محادثات|المحادثات)\b", re.IGNORECASE)

    custom_fields: list[dict[str, str]] = []
    seen_conv = False
    for raw_ln in norm.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if conv_header_re.search(ln):
            seen_conv = True
            continue
        if known_line_re.search(ln) or standalone_date_re.match(ln):
            continue
        m_cf = re.match(r"^([^:=\n]+?)\s*(?::|=|\s)\s*(.+)$", ln)
        if m_cf:
            lbl = m_cf.group(1).strip(" :=")
            val = m_cf.group(2).strip()
            if lbl and val:
                custom_fields.append(
                    {"label": lbl, "value": val, "section": "bottom" if seen_conv else "top"}
                )

    result = {
        "report_date": report_date,
        "orders_count": orders_count,
        "conversations_count": conversations_count,
        "reservice_count": reservice_count,
        "refix_count": refix_count,
        "refix_is_old": refix_is_old,
        "other_complaints": other_complaints,
        "total_complaints": total_complaints,
        "wipes_inquiries": wipes_inquiries,
        "offers_inquiries": offers_inquiries,
        "contact_numbers": contact_numbers,
        "custom_fields": custom_fields,
    }
    result["whatsapp_text"] = format_daily_whatsapp(result)
    return result


def parse_bulk_followups(raw_text: str, call_date: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Remove optional leading numbering like "1. " or "12) "
        line = re.sub(r"^\s*\d{1,3}\s*[.)\-:]\s*", "", line)
        norm_line = normalize_digits(line)
        m_phone = re.search(r"(\+?\d[\d\s-]{6,14}\d)", norm_line)
        if m_phone:
            raw_phone = m_phone.group(1)
            phone = re.sub(r"[\s-]+", "", raw_phone)
            # Remove matched phone span from original line (works cleanly since digits map 1:1)
            start, end = m_phone.span(1)
            feedback = (line[:start] + " " + line[end:]).strip(" \t-:،,|")
        else:
            phone = "—"
            feedback = line
        items.append(
            {
                "call_date": call_date,
                "customer_phone": phone,
                "feedback_text": feedback or "تم التواصل",
            }
        )
    return items

