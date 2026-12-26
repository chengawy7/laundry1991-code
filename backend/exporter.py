"""Excel (.xlsx) and Arabic/English PDF (.pdf) report exporters for Bahraini Laundry Hub."""
from __future__ import annotations

import io
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import arabic_reshaper
from bidi.algorithm import get_display
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from backend.db import (
    BASE_DIR,
    CATEGORY_LABELS,
    DATA_DIR,
    ISSUE_LABELS,
    RESOLUTION_LABELS,
    STATUS_LABELS,
    format_bhd,
)

_FONTS_REGISTERED = False
FONT_REG = "ArialAr"
FONT_BOLD = "ArialArBold"


def _ensure_pdf_fonts() -> None:
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    win_fonts = Path(r"C:\Windows\Fonts")
    local_fonts = DATA_DIR / "fonts"
    candidates_reg = [
        win_fonts / "arial.ttf",
        win_fonts / "tahoma.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
        local_fonts / "DejaVuSans.ttf",
    ]
    candidates_bold = [
        win_fonts / "arialbd.ttf",
        win_fonts / "tahomabd.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
        local_fonts / "DejaVuSans-Bold.ttf",
    ]

    reg_path = next((p for p in candidates_reg if p.exists()), None)
    bold_path = next((p for p in candidates_bold if p.exists()), None)

    if not reg_path:
        # Auto-bootstrap open-source DejaVuSans Arabic font on minimal Linux containers (e.g. Render Python)
        try:
            import urllib.request

            local_fonts.mkdir(parents=True, exist_ok=True)
            for fname, url in (
                ("DejaVuSans.ttf", "https://cdn.jsdelivr.net/npm/dejavu-fonts-ttf@2.37.3/ttf/DejaVuSans.ttf"),
                ("DejaVuSans-Bold.ttf", "https://cdn.jsdelivr.net/npm/dejavu-fonts-ttf@2.37.3/ttf/DejaVuSans-Bold.ttf"),
            ):
                dest = local_fonts / fname
                if not dest.exists():
                    urllib.request.urlretrieve(url, str(dest))
            if (local_fonts / "DejaVuSans.ttf").exists():
                reg_path = local_fonts / "DejaVuSans.ttf"
                bold_path = (local_fonts / "DejaVuSans-Bold.ttf") if (local_fonts / "DejaVuSans-Bold.ttf").exists() else reg_path
        except Exception:
            pass

    bold_path = bold_path or reg_path
    if not reg_path:
        raise RuntimeError(
            "Arabic-capable TrueType font not found. On Linux run: sudo apt-get install -y fonts-dejavu-core"
        )

    pdfmetrics.registerFont(TTFont(FONT_REG, str(reg_path)))
    pdfmetrics.registerFont(TTFont(FONT_BOLD, str(bold_path)))
    _FONTS_REGISTERED = True


def shape_rtl_single(text: Any) -> str:
    s = str(text if text is not None else "").strip()
    if not s:
        return ""
    reshaped = arabic_reshaper.reshape(s)
    return get_display(reshaped, base_dir="R")


def shape_rtl_lines(text: Any, font_name: str, font_size: float, max_width: float) -> list[str]:
    """Split logical paragraphs first, then reshape & bidi each line to prevent top-to-bottom inversion."""
    raw = str(text if text is not None else "").strip()
    if not raw:
        return [""]
    safe_width = max(24.0, max_width * 0.90)
    out: list[str] = []
    for para in raw.splitlines():
        para = para.strip()
        if not para:
            continue
        wrapped = simpleSplit(para, font_name, font_size, safe_width)
        for line in wrapped:
            out.append(shape_rtl_single(line))
    return out or [""]


# ---------------------------------------------------------------------------
# Excel (.xlsx) Export
# ---------------------------------------------------------------------------
def generate_excel_bytes(
    cases: list[dict[str, Any]],
    kpis: dict[str, Any],
    filter_summary: str,
    report_title: str = "1991 Laundry — Damage & Loss Report",
    include_kpis: bool = True,
    include_comments: bool = True,
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Cases - الحالات"
    ws.views.sheetView[0].rightToLeft = True

    thin_side = Side(style="thin", color="CBD5E1")
    border_cell = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    fill_title = PatternFill("solid", fgColor="0F172A")
    fill_sub = PatternFill("solid", fgColor="E2E8F0")
    fill_header = PatternFill("solid", fgColor="0F766E")
    fill_zebra = PatternFill("solid", fgColor="F8FAFC")
    fill_total = PatternFill("solid", fgColor="CCFBF1")

    fill_red = PatternFill("solid", fgColor="FEE2E2")
    fill_amber = PatternFill("solid", fgColor="FEF3C7")
    fill_green = PatternFill("solid", fgColor="DCFCE7")

    font_title = Font(name="Arial", size=14, bold=True, color="FFFFFF")
    font_sub = Font(name="Arial", size=10, italic=True, color="334155")
    font_header = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    font_body = Font(name="Arial", size=10, color="0F172A")
    font_bold = Font(name="Arial", size=10, bold=True, color="0F172A")

    headers = [
        ("Case Number", 14),
        ("Order #", 13),
        ("اسم الزبون (Customer)", 20),
        ("التلفون (Phone)", 15),
        ("القطعة (Category)", 16),
        ("وصف القطعة (Item)", 24),
        ("المشكلة (Issue)", 15),
        ("تاريخ الشكوى (Date)", 14),
        ("الموعد الأقصى (21d)", 14),
        ("مهلة 21 يوم (21-Day Limit)", 24),
        ("الحالة (Status)", 20),
        ("طريقة الحل (Resolution)", 22),
        ("التكلفة (BHD)", 15),
        ("أولوية الزبون", 20),
    ]
    if include_comments:
        headers.append(("الملاحظات (Comments)", 38))

    total_cols = len(headers)
    last_col_letter = get_column_letter(total_cols)

    # Banner rows
    ws.merge_cells(f"A1:{last_col_letter}1")
    ws["A1"] = report_title
    ws["A1"].font = font_title
    ws["A1"].fill = fill_title
    ws["A1"].alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[1].height = 30

    ws.merge_cells(f"A2:{last_col_letter}2")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    ws["A2"] = f"تاريخ التصدير: {ts}   |   الفلاتر: {filter_summary}   |   عدد الحالات: {len(cases)}   |   الإجمالي: {format_bhd(kpis.get('total_cost_bhd', 0))}"
    ws["A2"].font = font_sub
    ws["A2"].fill = fill_sub
    ws["A2"].alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[2].height = 22

    header_row = 4
    ws.row_dimensions[header_row].height = 26
    for idx, (col_name, col_width) in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=idx, value=col_name)
        cell.font = font_header
        cell.fill = fill_header
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border_cell
        ws.column_dimensions[get_column_letter(idx)].width = col_width

    # Data rows
    for row_offset, c in enumerate(cases, start=1):
        r = header_row + row_offset
        priority_tags = []
        if c.get("is_angry"):
            priority_tags.append("زبون متضايق (Angry)")
        if c.get("needs_followup"):
            priority_tags.append("يبيله اتصال (Call)")
        priority_str = " / ".join(priority_tags) if priority_tags else "عادي"

        values = [
            c.get("case_number", ""),
            c.get("order_number", ""),
            c.get("customer_name", ""),
            c.get("customer_phone", ""),
            CATEGORY_LABELS.get(c.get("item_category", ""), c.get("item_category", "")),
            c.get("item_description", ""),
            ISSUE_LABELS.get(c.get("issue_type", ""), c.get("issue_type", "")),
            c.get("complaint_date", ""),
            c.get("due_date", ""),
            c.get("sla_label", ""),
            STATUS_LABELS.get(c.get("status", ""), c.get("status", "")),
            RESOLUTION_LABELS.get(c.get("resolution_type", "none"), "—"),
            float(c.get("cost_bhd") or 0.0),
            priority_str,
        ]
        if include_comments:
            values.append(c.get("comments", ""))

        is_even = row_offset % 2 == 0
        ws.row_dimensions[r].height = 24
        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=r, column=col_idx, value=val)
            cell.font = font_body
            cell.border = border_cell
            if is_even:
                cell.fill = fill_zebra
            if col_idx == 13:
                cell.number_format = '#,##0.000 "BHD"'
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif col_idx in (1, 2, 4, 8, 9):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)

            # Highlight SLA cell
            if col_idx == 10:
                lvl = c.get("sla_level")
                if lvl in ("overdue", "critical"):
                    cell.fill = fill_red
                elif lvl == "warning":
                    cell.fill = fill_amber
                elif lvl in ("ok", "closed_ok"):
                    cell.fill = fill_green
            # Highlight Angry priority cell
            if col_idx == 14 and c.get("is_angry"):
                cell.fill = fill_red

    # Totals row
    tot_row = header_row + len(cases) + 1
    ws.row_dimensions[tot_row].height = 26
    for col_idx in range(1, total_cols + 1):
        cell = ws.cell(row=tot_row, column=col_idx)
        cell.fill = fill_total
        cell.font = font_bold
        cell.border = border_cell
    ws.cell(row=tot_row, column=1, value=f"الإجمالي ({len(cases)} حالة)").alignment = Alignment(
        horizontal="right", vertical="center"
    )
    cost_tot_cell = ws.cell(row=tot_row, column=13, value=float(kpis.get("total_cost_bhd") or 0.0))
    cost_tot_cell.number_format = '#,##0.000 "BHD"'
    cost_tot_cell.alignment = Alignment(horizontal="center", vertical="center")

    ws.freeze_panes = f"A{header_row + 1}"
    ws.auto_filter.ref = f"A{header_row}:{last_col_letter}{max(header_row, tot_row - 1)}"

    # Sheet 2: KPIs Summary
    if include_kpis:
        ws2 = wb.create_sheet(title="KPIs Summary - الملخص")
        ws2.views.sheetView[0].rightToLeft = True
        ws2.column_dimensions["A"].width = 36
        ws2.column_dimensions["B"].width = 24

        ws2.merge_cells("A1:B1")
        ws2["A1"] = "ملخص مؤشرات الأداء والتكاليف (KPIs Summary)"
        ws2["A1"].font = font_title
        ws2["A1"].fill = fill_title
        ws2["A1"].alignment = Alignment(horizontal="right", vertical="center")
        ws2.row_dimensions[1].height = 30

        ws2.merge_cells("A2:B2")
        ws2["A2"] = f"الفلاتر المطبقة: {filter_summary}"
        ws2["A2"].font = font_sub
        ws2["A2"].fill = fill_sub
        ws2["A2"].alignment = Alignment(horizontal="right", vertical="center")
        ws2.row_dimensions[2].height = 22

        kpi_rows = [
            ("إجمالي الحالات (Total Cases)", kpis.get("total", 0), None),
            ("الحالات المفتوحة (Open / Active)", kpis.get("open_total", 0), None),
            ("  • Pending (قيد الفحص)", kpis.get("pending", 0), None),
            ("  • Under Repair (تحت التصليح)", kpis.get("under_repair", 0), None),
            ("  • Awaiting Compensation (بانتظار التعويض)", kpis.get("awaiting_compensation", 0), None),
            ("الحالات المكتملة (Closed)", kpis.get("closed", 0), None),
            ("الحالات المرفوضة - مو من المغسلة (Rejected)", kpis.get("rejected", 0), None),
            ("حالات الجواتي (Shoes)", kpis.get("shoes_count", 0), None),
            ("حالات الملابس والأخرى (Clothes & Others)", kpis.get("clothes_count", 0), None),
            ("حالات التلف (Damage)", kpis.get("damage_count", 0), None),
            ("حالات الفقدان (Loss)", kpis.get("loss_count", 0), None),
            ("حالات مفتوحة متأخرة (> 21 يوم / Overdue)", kpis.get("sla_overdue_open", 0), None),
            ("عملاء متضايقين مفتوحين (Angry Open)", kpis.get("angry_open", 0), None),
            ("نسبة الحل خلال 21 يوم (Resolved ≤ 21d %)", f"{kpis.get('sla_compliance_pct', 100)}%", None),
            ("متوسط أيام الحل (Avg Resolution Days)", f"{kpis.get('avg_resolution_days', 0)} يوم", None),
            ("إجمالي تكلفة التصليح (Repair Cost BHD)", float(kpis.get("repair_cost_bhd", 0.0)), '#,##0.000 "BHD"'),
            ("إجمالي تكلفة التعويضات (Compensation BHD)", float(kpis.get("compensation_cost_bhd", 0.0)), '#,##0.000 "BHD"'),
            ("الإجمالي الكلي للتكاليف (Total Cost BHD)", float(kpis.get("total_cost_bhd", 0.0)), '#,##0.000 "BHD"'),
        ]

        for idx, (label, val, num_fmt) in enumerate(kpi_rows, start=4):
            ws2.row_dimensions[idx].height = 23
            c1 = ws2.cell(row=idx, column=1, value=label)
            c2 = ws2.cell(row=idx, column=2, value=val)
            c1.font = font_bold if idx == len(kpi_rows) + 3 else font_body
            c2.font = font_bold if idx == len(kpi_rows) + 3 else font_body
            c1.border = border_cell
            c2.border = border_cell
            c1.alignment = Alignment(horizontal="right", vertical="center")
            c2.alignment = Alignment(horizontal="center", vertical="center")
            if num_fmt:
                c2.number_format = num_fmt
            if idx == len(kpi_rows) + 3:
                c1.fill = fill_total
                c2.fill = fill_total
            elif idx % 2 == 0:
                c1.fill = fill_zebra
                c2.fill = fill_zebra

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PDF (.pdf) Export Helpers (ReportLab Canvas + Safe RTL Line Shaping)
# ---------------------------------------------------------------------------
def _resolve_image_path(rel_path: str | None, uploads_root: Path | None = None) -> Path | None:
    if not rel_path:
        return None
    clean = rel_path.strip().lstrip("/\\")
    if clean.startswith("uploads/"):
        clean = clean[len("uploads/"):]
    root = uploads_root or (DATA_DIR / "uploads")
    candidate = (root / clean).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def _draw_fitted_image(c: canvas.Canvas, img_path: Path, x: float, y: float, box_w: float, box_h: float) -> None:
    try:
        with Image.open(img_path) as im:
            im = im.convert("RGB")
            iw, ih = im.size
            scale = min(box_w / iw, box_h / ih)
            nw, nh = iw * scale, ih * scale
            dx = x + (box_w - nw) / 2
            dy = y + (box_h - nh) / 2
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            buf.seek(0)
            c.drawImage(ImageReader(buf), dx, dy, width=nw, height=nh)
    except Exception:
        c.setFillColor(colors.HexColor("#94A3B8"))
        c.setFont(FONT_REG, 9)
        c.drawCentredString(x + box_w / 2, y + box_h / 2, shape_rtl_single("تعذر عرض الصورة"))


def _draw_pdf_header(c: canvas.Canvas, page_w: float, page_h: float, title: str, subtitle: str) -> float:
    bar_h = 56
    c.setFillColor(colors.HexColor("#0F172A"))
    c.rect(0, page_h - bar_h, page_w, bar_h, stroke=0, fill=1)

    c.setFillColor(colors.white)
    c.setFont(FONT_BOLD, 14)
    c.drawRightString(page_w - 28, page_h - 24, shape_rtl_single(title))

    c.setFillColor(colors.HexColor("#CBD5E1"))
    c.setFont(FONT_REG, 8.5)
    c.drawRightString(page_w - 28, page_h - 42, shape_rtl_single(subtitle))

    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    c.drawString(28, page_h - 24, f"Exported: {ts}")
    return page_h - bar_h - 16


def _draw_pdf_footer(c: canvas.Canvas, page_w: float, page_num: int) -> None:
    c.setStrokeColor(colors.HexColor("#E2E8F0"))
    c.line(28, 28, page_w - 28, 28)
    c.setFillColor(colors.HexColor("#64748B"))
    c.setFont(FONT_REG, 8)
    c.drawString(28, 15, f"Page {page_num}")
    c.drawRightString(page_w - 28, 15, shape_rtl_single("1991 Laundry — Customer Service Management (BHD)"))


def generate_pdf_bytes(
    cases: list[dict[str, Any]],
    kpis: dict[str, Any],
    filter_summary: str,
    report_title: str = "1991 Laundry — Damage & Loss Report",
    include_kpis: bool = True,
    include_comments: bool = True,
    include_photos: bool = False,
    uploads_dir: Path | None = None,
) -> bytes:
    _ensure_pdf_fonts()
    buf = io.BytesIO()
    page_w, page_h = landscape(A4)
    c = canvas.Canvas(buf, pagesize=(page_w, page_h))
    page_num = 1
    margin = 28.0
    usable_w = page_w - 2 * margin

    y = _draw_pdf_header(c, page_w, page_h, report_title, filter_summary)

    # KPI summary strip
    if include_kpis:
        cards = [
            ("إجمالي الحالات", str(kpis.get("total", 0)), "#0F766E"),
            ("المفتوحة (Open)", str(kpis.get("open_total", 0)), "#0369A1"),
            ("طافت 21 يوم (Overdue)", str(kpis.get("sla_overdue_open", 0)), "#B91C1C"),
            ("المكتملة (Closed)", str(kpis.get("closed", 0)), "#15803D"),
            ("تكلفة التصليح", format_bhd(kpis.get("repair_cost_bhd", 0)), "#4338CA"),
            ("التعويضات", format_bhd(kpis.get("compensation_cost_bhd", 0)), "#B45309"),
            ("الإجمالي (BHD)", format_bhd(kpis.get("total_cost_bhd", 0)), "#0F172A"),
        ]
        gap = 8.0
        card_w = (usable_w - gap * (len(cards) - 1)) / len(cards)
        card_h = 44.0
        # Draw right-to-left
        for idx, (lbl, val, hex_col) in enumerate(cards):
            cx = page_w - margin - (idx + 1) * card_w - idx * gap
            c.setFillColor(colors.HexColor("#F8FAFC"))
            c.setStrokeColor(colors.HexColor("#CBD5E1"))
            c.roundRect(cx, y - card_h, card_w, card_h, 5, stroke=1, fill=1)
            c.setFillColor(colors.HexColor(hex_col))
            c.rect(cx, y - 4, card_w, 4, stroke=0, fill=1)

            c.setFillColor(colors.HexColor("#475569"))
            c.setFont(FONT_REG, 7.5)
            c.drawRightString(cx + card_w - 6, y - 16, shape_rtl_single(lbl))

            c.setFillColor(colors.HexColor(hex_col))
            c.setFont(FONT_BOLD, 10.5)
            c.drawRightString(cx + card_w - 6, y - 34, shape_rtl_single(val))

        y -= card_h + 14

    # Table columns (ordered visually right-to-left)
    if include_comments:
        col_specs = [
            ("Case #", 56),
            ("الزبون والتلفون", 104),
            ("القطعة والمشكلة", 112),
            ("تاريخ الشكوى", 62),
            ("مهلة 21 يوم", 98),
            ("الحالة (Status)", 96),
            ("التكلفة (BHD)", 68),
            ("الملاحظات (Comments)", usable_w - (56 + 104 + 112 + 62 + 98 + 96 + 68)),
        ]
    else:
        col_specs = [
            ("Case #", 66),
            ("Order #", 68),
            ("الزبون والتلفون", 136),
            ("القطعة والمشكلة", 150),
            ("تاريخ الشكوى", 74),
            ("مهلة 21 يوم", 114),
            ("الحالة (Status)", 106),
            ("التكلفة (BHD)", usable_w - (66 + 68 + 136 + 150 + 74 + 114 + 106)),
        ]

    def draw_table_header(cur_y: float) -> float:
        hdr_h = 24.0
        c.setFillColor(colors.HexColor("#0F766E"))
        c.rect(margin, cur_y - hdr_h, usable_w, hdr_h, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont(FONT_BOLD, 8.5)
        rx = page_w - margin
        for col_title, col_w in col_specs:
            c.drawRightString(rx - 5, cur_y - 15, shape_rtl_single(col_title))
            rx -= col_w
        return cur_y - hdr_h

    y = draw_table_header(y)
    font_size = 8.0
    line_h = 11.0

    for idx, case in enumerate(cases):
        cust_text = case.get("customer_name", "")
        if case.get("customer_phone"):
            cust_text += f"\n{case['customer_phone']}"
        if case.get("is_angry"):
            cust_text += "\n[متضايق - Angry]"

        item_text = case.get("item_description") or CATEGORY_LABELS.get(case.get("item_category", ""), "")
        item_text += f"\n{ISSUE_LABELS.get(case.get('issue_type', ''), '')}"

        status_text = STATUS_LABELS.get(case.get("status", ""), case.get("status", ""))
        if case.get("resolution_type") and case["resolution_type"] != "none":
            status_text += f"\n{RESOLUTION_LABELS.get(case['resolution_type'], '')}"

        if include_comments:
            row_cells = [
                f"{case.get('case_number', '')}\n{case.get('order_number', '')}".strip(),
                cust_text,
                item_text,
                case.get("complaint_date", ""),
                case.get("sla_label", ""),
                status_text,
                format_bhd(case.get("cost_bhd", 0)),
                (case.get("comments") or "—")[:180],
            ]
        else:
            row_cells = [
                case.get("case_number", ""),
                case.get("order_number", "") or "—",
                cust_text,
                item_text,
                case.get("complaint_date", ""),
                case.get("sla_label", ""),
                status_text,
                format_bhd(case.get("cost_bhd", 0)),
            ]

        wrapped_cols = [
            shape_rtl_lines(val, FONT_REG, font_size, col_specs[i][1] - 8)
            for i, val in enumerate(row_cells)
        ]
        max_lines = max(len(lines) for lines in wrapped_cols)
        row_h = max(22.0, max_lines * line_h + 8.0)

        if y - row_h < 42:
            _draw_pdf_footer(c, page_w, page_num)
            c.showPage()
            page_num += 1
            y = _draw_pdf_header(c, page_w, page_h, report_title, filter_summary)
            y = draw_table_header(y)

        # Row background
        if idx % 2 == 1:
            c.setFillColor(colors.HexColor("#F8FAFC"))
            c.rect(margin, y - row_h, usable_w, row_h, stroke=0, fill=1)

        # Draw cells RTL
        c.setStrokeColor(colors.HexColor("#E2E8F0"))
        c.rect(margin, y - row_h, usable_w, row_h, stroke=1, fill=0)

        rx = page_w - margin
        for col_i, lines in enumerate(wrapped_cols):
            col_w = col_specs[col_i][1]
            # Highlight overdue/critical SLA text
            if col_specs[col_i][0].startswith("مهلة 21"):
                lvl = case.get("sla_level")
                if lvl in ("overdue", "critical"):
                    c.setFillColor(colors.HexColor("#B91C1C"))
                    c.setFont(FONT_BOLD, font_size)
                elif lvl == "warning":
                    c.setFillColor(colors.HexColor("#B45309"))
                    c.setFont(FONT_BOLD, font_size)
                else:
                    c.setFillColor(colors.HexColor("#15803D"))
                    c.setFont(FONT_REG, font_size)
            else:
                c.setFillColor(colors.HexColor("#0F172A"))
                c.setFont(FONT_BOLD if col_i == 0 else FONT_REG, font_size)

            ty = y - 12.0
            for ln in lines:
                c.drawRightString(rx - 5, ty, ln)
                ty -= line_h
            rx -= col_w

        y -= row_h

    if not cases:
        c.setFillColor(colors.HexColor("#64748B"))
        c.setFont(FONT_REG, 11)
        c.drawCentredString(page_w / 2, y - 30, shape_rtl_single("لا توجد حالات مطابقة للفلاتر المختارة."))

    _draw_pdf_footer(c, page_w, page_num)

    # Optional Before/After Photos Appendix
    if include_photos:
        cases_with_imgs = [cs for cs in cases if cs.get("before_image") or cs.get("after_image")]
        for cs in cases_with_imgs:
            c.showPage()
            page_num += 1
            y_p = _draw_pdf_header(
                c,
                page_w,
                page_h,
                f"ملحق صور الحالة: {cs.get('case_number', '')} — {cs.get('customer_name', '')}",
                f"{cs.get('item_description', '')} | {STATUS_LABELS.get(cs.get('status', ''), '')} | {format_bhd(cs.get('cost_bhd', 0))}",
            )
            box_gap = 20.0
            box_w = (usable_w - box_gap) / 2
            box_h = 330.0

            for side_idx, (label, img_rel) in enumerate(
                [("قبل الغسيل (Before Wash)", cs.get("before_image")), ("بعد الغسيل (After Wash)", cs.get("after_image"))]
            ):
                bx = page_w - margin - box_w if side_idx == 0 else margin
                c.setFillColor(colors.HexColor("#F8FAFC"))
                c.setStrokeColor(colors.HexColor("#CBD5E1"))
                c.roundRect(bx, y_p - box_h - 24, box_w, box_h + 24, 6, stroke=1, fill=1)
                c.setFillColor(colors.HexColor("#0F172A"))
                c.setFont(FONT_BOLD, 10)
                c.drawRightString(bx + box_w - 10, y_p - 16, shape_rtl_single(label))

                img_path = _resolve_image_path(img_rel, uploads_dir)
                if img_path:
                    _draw_fitted_image(c, img_path, bx + 8, y_p - box_h - 18, box_w - 16, box_h - 12)
                else:
                    c.setFillColor(colors.HexColor("#94A3B8"))
                    c.setFont(FONT_REG, 10)
                    c.drawCentredString(bx + box_w / 2, y_p - box_h / 2 - 12, shape_rtl_single("ما في صورة مرفوعة"))

            _draw_pdf_footer(c, page_w, page_num)

    c.save()
    return buf.getvalue()


def generate_single_case_pdf_bytes(
    case: dict[str, Any],
    comments_list: list[dict[str, Any]],
    uploads_dir: Path | None = None,
) -> bytes:
    _ensure_pdf_fonts()
    buf = io.BytesIO()
    page_w, page_h = A4  # Portrait dossier
    c = canvas.Canvas(buf, pagesize=(page_w, page_h))
    margin = 32.0
    usable_w = page_w - 2 * margin

    title = f"ملف الحالة: {case.get('case_number', '')} — {case.get('customer_name', '')}"
    sub = f"Order: {case.get('order_number') or '—'} | Date: {case.get('complaint_date', '')} | 21-Day Limit: {case.get('sla_label', '')}"
    y = _draw_pdf_header(c, page_w, page_h, title, sub)

    # Info box
    info_rows = [
        ("اسم الزبون (Customer):", case.get("customer_name", ""), "رقم التلفون (Phone):", case.get("customer_phone") or "—"),
        ("رقم الحالة (Case #):", case.get("case_number", ""), "رقم الأوردر (Order #):", case.get("order_number") or "—"),
        ("نوع القطعة (Category):", CATEGORY_LABELS.get(case.get("item_category", ""), ""), "وصف القطعة (Item):", case.get("item_description") or "—"),
        ("نوع المشكلة (Issue):", ISSUE_LABELS.get(case.get("issue_type", ""), ""), "الحالة (Status):", STATUS_LABELS.get(case.get("status", ""), "")),
        ("تاريخ الشكوى:", case.get("complaint_date", ""), "الموعد الأقصى (21 يوم):", case.get("due_date", "")),
        ("طريقة الحل:", RESOLUTION_LABELS.get(case.get("resolution_type", "none"), "—"), "التكلفة (Cost BHD):", format_bhd(case.get("cost_bhd", 0))),
    ]
    box_h = len(info_rows) * 22 + 14
    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.roundRect(margin, y - box_h, usable_w, box_h, 6, stroke=1, fill=1)

    row_y = y - 18
    for l1, v1, l2, v2 in info_rows:
        c.setFont(FONT_BOLD, 9)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawRightString(page_w - margin - 10, row_y, shape_rtl_single(l1))
        c.setFont(FONT_REG, 9)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.drawRightString(page_w - margin - 115, row_y, shape_rtl_single(v1))

        c.setFont(FONT_BOLD, 9)
        c.setFillColor(colors.HexColor("#475569"))
        c.drawRightString(page_w / 2 - 10, row_y, shape_rtl_single(l2))
        c.setFont(FONT_REG, 9)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.drawRightString(page_w / 2 - 120, row_y, shape_rtl_single(v2))
        row_y -= 22

    y -= box_h + 16

    # Before & After Photos side by side
    c.setFont(FONT_BOLD, 11)
    c.setFillColor(colors.HexColor("#0F766E"))
    c.drawRightString(page_w - margin, y, shape_rtl_single("مقارنة الصور (قبل الغسيل vs بعد الغسيل)"))
    y -= 10

    gap = 14.0
    pbox_w = (usable_w - gap) / 2
    pbox_h = 200.0
    for idx, (lbl, img_rel) in enumerate(
        [("قبل الغسيل (Before Wash)", case.get("before_image")), ("بعد الغسيل (After Wash)", case.get("after_image"))]
    ):
        bx = page_w - margin - pbox_w if idx == 0 else margin
        c.setFillColor(colors.HexColor("#F8FAFC"))
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.roundRect(bx, y - pbox_h - 22, pbox_w, pbox_h + 22, 6, stroke=1, fill=1)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.setFont(FONT_BOLD, 9)
        c.drawRightString(bx + pbox_w - 8, y - 15, shape_rtl_single(lbl))

        p = _resolve_image_path(img_rel, uploads_dir)
        if p:
            _draw_fitted_image(c, p, bx + 6, y - pbox_h - 16, pbox_w - 12, pbox_h - 10)
        else:
            c.setFillColor(colors.HexColor("#94A3B8"))
            c.setFont(FONT_REG, 9)
            c.drawCentredString(bx + pbox_w / 2, y - pbox_h / 2 - 10, shape_rtl_single("ما في صورة مرفوعة"))

    y -= pbox_h + 40

    # Main comments
    c.setFont(FONT_BOLD, 10.5)
    c.setFillColor(colors.HexColor("#0F766E"))
    c.drawRightString(page_w - margin, y, shape_rtl_single("تفاصيل الشكوى والملاحظات (Comments)"))
    y -= 16
    c.setFont(FONT_REG, 9.5)
    c.setFillColor(colors.HexColor("#0F172A"))
    for ln in shape_rtl_lines(case.get("comments") or "لا توجد ملاحظات.", FONT_REG, 9.5, usable_w):
        if y < 60:
            break
        c.drawRightString(page_w - margin, y, ln)
        y -= 13

    # Timeline comments
    if comments_list and y > 80:
        y -= 10
        c.setFont(FONT_BOLD, 10.5)
        c.setFillColor(colors.HexColor("#0F766E"))
        c.drawRightString(page_w - margin, y, shape_rtl_single("سجل المتابعة (Timeline Updates)"))
        y -= 16
        c.setFont(FONT_REG, 9)
        c.setFillColor(colors.HexColor("#334155"))
        for item in comments_list[:8]:
            line_txt = f"[{item.get('created_at', '')[:16]}] {item.get('note', '')}"
            for ln in shape_rtl_lines(line_txt, FONT_REG, 9, usable_w):
                if y < 48:
                    break
                c.drawRightString(page_w - margin, y, ln)
                y -= 12.5
            y -= 4

    _draw_pdf_footer(c, page_w, 1)
    c.save()
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Official 1991 Weekly Report PDF (Portrait A4 — Matching Hazem's Sample PDF)
# ---------------------------------------------------------------------------
class NumberedCanvas(canvas.Canvas):
    """Two-pass ReportLab canvas that draws 'Page X of Y' and RTL footer on every page."""

    def __init__(self, *args: Any, footer_rtl: str = "", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, Any]] = []
        self._footer_rtl = footer_rtl

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        if self._code:
            self._saved_page_states.append(dict(self.__dict__))
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_footer(total_pages)
            super().showPage()
        super().save()

    def _draw_page_footer(self, total_pages: int) -> None:
        page_w = self._pagesize[0]
        margin = 36.0
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.7)
        self.line(margin, 32, page_w - margin, 32)
        self.setFillColor(colors.HexColor("#64748B"))
        self.setFont(FONT_REG, 8.5)
        self.drawString(margin, 18, f"Page {self._pageNumber} of {total_pages}")
        if self._footer_rtl:
            self.drawRightString(page_w - margin, 18, shape_rtl_single(self._footer_rtl))


def _draw_1991_logo(c: canvas.Canvas, x: float, y: float, max_w: float = 64.0, max_h: float = 34.0) -> bool:
    for fname in ("logo_1991_wide.png", "logo_1991_icon.png"):
        p = BASE_DIR / "static" / fname
        if p.exists():
            try:
                with Image.open(p) as im:
                    iw, ih = im.size
                    scale = min(max_w / iw, max_h / ih)
                    nw, nh = iw * scale, ih * scale
                    c.drawImage(str(p), x, y, width=nw, height=nh, mask="auto")
                    return True
            except Exception:
                pass
    return False


def generate_weekly_report_pdf_bytes(
    weekly_data: dict[str, Any],
    prepared_by: str = "حازم",
    custom_lost_line: str = "",
    custom_refix_line: str = "",
    uploads_dir: Path | None = None,
) -> bytes:
    _ensure_pdf_fonts()
    buf = io.BytesIO()
    page_w, page_h = A4  # Portrait 595 x 842
    margin = 36.0
    usable_w = page_w - 2 * margin

    d_from_dmy = weekly_data.get("date_from_dmy", "")
    d_to_dmy = weekly_data.get("date_to_dmy", "")
    start_day = weekly_data.get("start_weekday_ar", "")
    end_day = weekly_data.get("end_weekday_ar", "")
    footer_text = f"التقرير الأسبوعي للعمليات وخدمة العملاء ({d_from_dmy} – {d_to_dmy})"

    c = NumberedCanvas(buf, pagesize=(page_w, page_h), footer_rtl=footer_text)

    navy = colors.HexColor("#0D2240")
    brand_blue = colors.HexColor("#1375BC")
    text_dark = colors.HexColor("#0F172A")
    text_muted = colors.HexColor("#475569")
    row_alt = colors.HexColor("#F4F7FB")
    border_col = colors.HexColor("#CBD5E1")

    def draw_section_heading(cur_y: float, title_text: str) -> float:
        # Blue vertical accent bar on right margin + bold heading
        c.setFillColor(brand_blue)
        c.rect(page_w - margin - 3.5, cur_y - 13, 3.5, 16, stroke=0, fill=1)
        c.setFillColor(navy)
        c.setFont(FONT_BOLD, 12)
        c.drawRightString(page_w - margin - 10, cur_y - 10, shape_rtl_single(title_text))
        return cur_y - 26

    def draw_bullet(cur_y: float, bullet_text: str, font_size: float = 9.5) -> float:
        lines = shape_rtl_lines(bullet_text, FONT_REG, font_size, usable_w - 18)
        c.setFillColor(text_dark)
        c.setFont(FONT_REG, font_size)
        for idx_l, ln in enumerate(lines):
            if idx_l == 0:
                c.drawRightString(page_w - margin - 6, cur_y, "•")
            c.drawRightString(page_w - margin - 16, cur_y, ln)
            cur_y -= 14.5
        return cur_y - 2

    # --- Top Executive Header ---
    y = page_h - 38.0
    _draw_1991_logo(c, margin, y - 16, max_w=68, max_h=34)

    c.setFillColor(navy)
    c.setFont(FONT_BOLD, 16)
    c.drawRightString(page_w - margin, y, shape_rtl_single("التقرير الأسبوعي للعمليات وخدمة العملاء"))

    c.setFillColor(text_muted)
    c.setFont(FONT_REG, 9.5)
    period_str = f"الفترة: من {start_day} {d_from_dmy} إلى {end_day} {d_to_dmy}"
    c.drawRightString(page_w - margin, y - 18, shape_rtl_single(period_str))

    c.setFillColor(text_dark)
    c.setFont(FONT_BOLD, 9.5)
    c.drawString(margin + 74, y - 18, shape_rtl_single(f"إعداد: {prepared_by or 'حازم'}"))

    y -= 30
    c.setStrokeColor(navy)
    c.setLineWidth(1.6)
    c.line(margin, y, page_w - margin, y)
    c.setLineWidth(0.7)
    y -= 18

    # --- Section 1: Damage & Loss Report ---
    y = draw_section_heading(y, "القسم الأول: تقرير التلف والفقدان (Damage & Loss Report)")
    lost_line = (custom_lost_line or "").strip() or weekly_data.get("default_lost_line", "")
    refix_line = (custom_refix_line or "").strip() or weekly_data.get("default_refix_line", "")
    y = draw_bullet(y, lost_line)
    y = draw_bullet(y, refix_line)
    y -= 6

    # 2-Column Case Documentation Cards
    doc_cases = weekly_data.get("doc_cases") or []
    if doc_cases:
        card_gap = 12.0
        card_w = (usable_w - card_gap) / 2
        card_h = 248.0
        header_h = 24.0
        photo_h = 166.0

        for pair_idx in range(0, len(doc_cases), 2):
            if y - card_h < 56:
                c.showPage()
                y = page_h - 46.0

            pair = doc_cases[pair_idx : pair_idx + 2]
            for side_i, cs in enumerate(pair):
                # Right card first (side_i == 0 -> right column)
                cx = page_w - margin - card_w if side_i == 0 else margin
                c.setStrokeColor(border_col)
                c.setFillColor(colors.white)
                c.rect(cx, y - card_h, card_w, card_h, stroke=1, fill=1)

                # Navy card title bar
                c.setFillColor(navy)
                c.rect(cx, y - header_h, card_w, header_h, stroke=0, fill=1)
                kind_ar = "توثيق حالة الفقدان" if cs.get("issue_type") == "loss" else "توثيق حالة الإصلاح"
                card_title = f"{kind_ar} — {cs.get('case_number', '')}"
                c.setFillColor(colors.white)
                c.setFont(FONT_BOLD, 9.5)
                c.drawCentredString(cx + card_w / 2, y - 16, shape_rtl_single(card_title))

                # Photo box (prefer after_image, fallback before_image)
                img_rel = cs.get("after_image") or cs.get("before_image") or ""
                img_path = _resolve_image_path(img_rel, uploads_dir)
                px, py = cx + 8, y - header_h - photo_h - 6
                if img_path:
                    _draw_fitted_image(c, img_path, px, py, card_w - 16, photo_h)
                else:
                    c.setFillColor(colors.HexColor("#F8FAFC"))
                    c.rect(px, py, card_w - 16, photo_h, stroke=1, fill=1)
                    c.setFillColor(text_muted)
                    c.setFont(FONT_REG, 9)
                    c.drawCentredString(cx + card_w / 2, py + photo_h / 2, shape_rtl_single("لا توجد صورة مرفقة"))

                # Caption lines centered underneath
                cap_y = py - 14
                c.setFillColor(text_dark)
                c.setFont(FONT_BOLD, 8.5)
                line1 = f"رقم الحالة: {cs.get('case_number', '')} — {cs.get('customer_name', '')}"
                c.drawCentredString(cx + card_w / 2, cap_y, shape_rtl_single(line1))
                c.setFont(FONT_REG, 8.5)
                line2 = f"رقم التواصل: {cs.get('customer_phone') or '—'}"
                c.drawCentredString(cx + card_w / 2, cap_y - 13, shape_rtl_single(line2))
                note_short = (cs.get("item_description") or cs.get("comments") or "—")[:48]
                line3 = f"الملاحظة: {note_short}"
                c.drawCentredString(cx + card_w / 2, cap_y - 26, shape_rtl_single(line3))

            y -= card_h + 16

    # --- Section 2: Complaint Report ---
    if y < 175:
        c.showPage()
        y = page_h - 46.0

    y = draw_section_heading(y, "القسم الثاني: تقرير الشكاوى وإعادة الخدمة (Complaint Report)")
    s = weekly_data.get("summary", {})
    y = draw_bullet(y, f"إجمالي الطلبات (الأونلاين / التوصيل): {s.get('total_orders', 0):,} طلب")
    y = draw_bullet(y, f"إجمالي المحادثات: {s.get('total_conversations', 0):,} محادثة")
    y = draw_bullet(y, f"إجمالي الشكاوى: {s.get('total_complaints', 0)} شكاوى")
    y = draw_bullet(
        y,
        f"إعادة الخدمة (Reservice): {s.get('total_reservice', 0)} حالات ({s.get('reservice_pct', 0)}% من الشكاوى)",
    )
    y = draw_bullet(
        y,
        f"إصلاح / إعادة معالجة (Refix): {s.get('total_refix', 0)} حالات ({s.get('refix_pct', 0)}% من الشكاوى)",
    )
    if s.get("total_other", 0) > 0:
        y = draw_bullet(
            y,
            f"شكاوى أخرى: {s.get('total_other', 0)} حالات ({s.get('other_pct', 0)}% من الشكاوى)",
        )
    y -= 8

    # Daily Breakdown Table (8 columns RTL)
    daily_rows = weekly_data.get("daily_rows") or []
    daily_cols = [
        ("التاريخ", 68),
        ("اليوم", 58),
        ("الطلبات", 50),
        ("المحادثات", 56),
        ("إعادة خدمة (Reservice)", 94),
        ("إصلاح (Refix)", 88),
        ("أخرى", 42),
        ("إجمالي الشكاوى", usable_w - (68 + 58 + 50 + 56 + 94 + 88 + 42)),
    ]

    def draw_daily_header(cur_y: float) -> float:
        hh = 24.0
        c.setFillColor(navy)
        c.rect(margin, cur_y - hh, usable_w, hh, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont(FONT_BOLD, 8.5)
        rx = page_w - margin
        for title_c, cw in daily_cols:
            c.drawCentredString(rx - cw / 2, cur_y - 15, shape_rtl_single(title_c))
            rx -= cw
        return cur_y - hh

    needed_table_h = 24 + (len(daily_rows) + 1) * 21
    if y - min(needed_table_h, 140) < 56:
        c.showPage()
        y = page_h - 46.0

    y = draw_daily_header(y)
    row_h = 21.0
    for idx_r, dr in enumerate(daily_rows):
        if y - row_h < 50:
            c.showPage()
            y = page_h - 46.0
            y = draw_daily_header(y)

        if idx_r % 2 == 1:
            c.setFillColor(row_alt)
            c.rect(margin, y - row_h, usable_w, row_h, stroke=0, fill=1)
        c.setStrokeColor(border_col)
        c.rect(margin, y - row_h, usable_w, row_h, stroke=1, fill=0)

        refix_disp = (
            f"{dr['refix_count']} (Old Refix)" if (dr["refix_count"] > 0 and dr.get("refix_is_old")) else str(dr["refix_count"])
        )
        other_disp = str(dr["other_complaints"]) if dr.get("other_complaints", 0) > 0 else "—"
        vals = [
            dr.get("date_dmy", dr["report_date"]),
            dr.get("weekday_ar", ""),
            str(dr.get("orders_count", 0)),
            f"{dr.get('conversations_count', 0):,}",
            str(dr.get("reservice_count", 0)),
            refix_disp,
            other_disp,
            str(dr.get("total_complaints", 0)),
        ]
        c.setFillColor(text_dark)
        c.setFont(FONT_REG, 8.5)
        rx = page_w - margin
        for ci, val in enumerate(vals):
            cw = daily_cols[ci][1]
            c.drawCentredString(rx - cw / 2, y - 14, shape_rtl_single(val))
            rx -= cw
        y -= row_h

    # Totals row
    if y - 24 < 50:
        c.showPage()
        y = page_h - 46.0
        y = draw_daily_header(y)
    tot_h = 23.0
    c.setFillColor(colors.HexColor("#E8EFF7"))
    c.rect(margin, y - tot_h, usable_w, tot_h, stroke=0, fill=1)
    c.setStrokeColor(navy)
    c.setLineWidth(1.2)
    c.line(margin, y, page_w - margin, y)
    c.line(margin, y - tot_h, page_w - margin, y - tot_h)
    c.setLineWidth(0.7)

    tot_vals = [
        "الإجمالي",
        f"{s.get('days_count', 0)} أيام",
        f"{s.get('total_orders', 0):,}",
        f"{s.get('total_conversations', 0):,}",
        str(s.get("total_reservice", 0)),
        str(s.get("total_refix", 0)),
        str(s.get("total_other", 0)) if s.get("total_other", 0) > 0 else "—",
        str(s.get("total_complaints", 0)),
    ]
    c.setFillColor(navy)
    c.setFont(FONT_BOLD, 9)
    rx = page_w - margin
    for ci, val in enumerate(tot_vals):
        cw = daily_cols[ci][1]
        c.drawCentredString(rx - cw / 2, y - 15, shape_rtl_single(val))
        rx -= cw
    y -= tot_h + 20

    # --- Section 3: Customer Follow-up Report ---
    if y < 120:
        c.showPage()
        y = page_h - 46.0

    y = draw_section_heading(y, "القسم الثالث: تقرير متابعة العملاء والتقييمات (Customer Follow-up Report)")
    followups = weekly_data.get("followups") or []
    fup_cols = [
        ("#", 34),
        ("رقم الهاتف", 122),
        ("حالة الرد / ملاحظة العميل", usable_w - 156),
    ]

    def draw_fup_header(cur_y: float) -> float:
        hh = 24.0
        c.setFillColor(navy)
        c.rect(margin, cur_y - hh, usable_w, hh, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont(FONT_BOLD, 9)
        rx = page_w - margin
        c.drawCentredString(rx - fup_cols[0][1] / 2, cur_y - 15, "#")
        rx -= fup_cols[0][1]
        c.drawCentredString(rx - fup_cols[1][1] / 2, cur_y - 15, shape_rtl_single(fup_cols[1][0]))
        rx -= fup_cols[1][1]
        c.drawRightString(rx - 8, cur_y - 15, shape_rtl_single(fup_cols[2][0]))
        return cur_y - hh

    y = draw_fup_header(y)
    if not followups:
        c.setFillColor(text_muted)
        c.setFont(FONT_REG, 9.5)
        c.drawCentredString(page_w / 2, y - 22, shape_rtl_single("لا توجد مكالمات متابعة مسجلة لهذه الفترة."))
    else:
        for idx_f, fup in enumerate(followups, start=1):
            fb_lines = shape_rtl_lines(fup.get("feedback_text", ""), FONT_REG, 8.8, fup_cols[2][1] - 16)
            rh = max(21.0, len(fb_lines) * 12.5 + 8.0)
            if y - rh < 50:
                c.showPage()
                y = page_h - 46.0
                y = draw_fup_header(y)

            if idx_f % 2 == 0:
                c.setFillColor(row_alt)
                c.rect(margin, y - rh, usable_w, rh, stroke=0, fill=1)
            c.setStrokeColor(border_col)
            c.rect(margin, y - rh, usable_w, rh, stroke=1, fill=0)

            c.setFillColor(text_dark)
            c.setFont(FONT_REG, 8.8)
            rx = page_w - margin
            c.drawCentredString(rx - fup_cols[0][1] / 2, y - 14, str(idx_f))
            rx -= fup_cols[0][1]
            c.drawCentredString(rx - fup_cols[1][1] / 2, y - 14, str(fup.get("customer_phone") or "—"))
            rx -= fup_cols[1][1]
            ty = y - 13.5
            for ln in fb_lines:
                c.drawRightString(rx - 8, ty, ln)
                ty -= 12.5
            y -= rh

    c.save()
    return buf.getvalue()


def generate_weekly_report_excel_bytes(
    weekly_data: dict[str, Any],
    prepared_by: str = "حازم",
) -> bytes:
    wb = Workbook()
    navy_fill = PatternFill("solid", fgColor="0D2240")
    blue_fill = PatternFill("solid", fgColor="1375BC")
    zebra_fill = PatternFill("solid", fgColor="F4F7FB")
    tot_fill = PatternFill("solid", fgColor="DBEAFE")
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    f_title = Font(name="Arial", size=14, bold=True, color="FFFFFF")
    f_hdr = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    f_body = Font(name="Arial", size=10, color="0F172A")
    f_bold = Font(name="Arial", size=10, bold=True, color="0D2240")

    # Sheet 1: Daily Breakdown
    ws1 = wb.active
    ws1.title = "Daily Breakdown - اليومي"
    ws1.views.sheetView[0].rightToLeft = True

    ws1.merge_cells("A1:H1")
    ws1["A1"] = f"التقرير الأسبوعي للعمليات وخدمة العملاء ({weekly_data['date_from_dmy']} – {weekly_data['date_to_dmy']}) | إعداد: {prepared_by}"
    ws1["A1"].font = f_title
    ws1["A1"].fill = navy_fill
    ws1["A1"].alignment = Alignment(horizontal="right", vertical="center")
    ws1.row_dimensions[1].height = 30

    headers1 = [
        ("التاريخ", 14),
        ("اليوم", 14),
        ("الطلبات", 13),
        ("المحادثات", 14),
        ("إعادة خدمة (Reservice)", 22),
        ("إصلاح (Refix)", 18),
        ("أخرى", 12),
        ("إجمالي الشكاوى", 16),
    ]
    ws1.row_dimensions[3].height = 24
    for idx, (lbl, w) in enumerate(headers1, start=1):
        cell = ws1.cell(row=3, column=idx, value=lbl)
        cell.font = f_hdr
        cell.fill = blue_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
        ws1.column_dimensions[get_column_letter(idx)].width = w

    for r_i, dr in enumerate(weekly_data.get("daily_rows", []), start=4):
        ws1.row_dimensions[r_i].height = 22
        refix_val = f"{dr['refix_count']} (Old Refix)" if (dr["refix_count"] > 0 and dr.get("refix_is_old")) else dr["refix_count"]
        vals = [
            dr["date_dmy"],
            dr["weekday_ar"],
            dr["orders_count"],
            dr["conversations_count"],
            dr["reservice_count"],
            refix_val,
            dr["other_complaints"],
            dr["total_complaints"],
        ]
        for ci, v in enumerate(vals, start=1):
            c = ws1.cell(row=r_i, column=ci, value=v)
            c.font = f_body
            c.border = border
            c.alignment = Alignment(horizontal="center", vertical="center")
            if r_i % 2 == 1:
                c.fill = zebra_fill

    s = weekly_data["summary"]
    tr = 4 + len(weekly_data.get("daily_rows", []))
    ws1.row_dimensions[tr].height = 24
    tvals = [
        "الإجمالي",
        f"{s['days_count']} أيام",
        s["total_orders"],
        s["total_conversations"],
        s["total_reservice"],
        s["total_refix"],
        s["total_other"],
        s["total_complaints"],
    ]
    for ci, v in enumerate(tvals, start=1):
        c = ws1.cell(row=tr, column=ci, value=v)
        c.font = f_bold
        c.fill = tot_fill
        c.border = border
        c.alignment = Alignment(horizontal="center", vertical="center")

    # Sheet 2: Customer Follow-up
    ws2 = wb.create_sheet(title="Customer Follow-up - التقييمات")
    ws2.views.sheetView[0].rightToLeft = True
    ws2.merge_cells("A1:D1")
    ws2["A1"] = "تقرير متابعة العملاء والتقييمات (Customer Follow-up Report)"
    ws2["A1"].font = f_title
    ws2["A1"].fill = navy_fill
    ws2["A1"].alignment = Alignment(horizontal="right", vertical="center")
    ws2.row_dimensions[1].height = 28

    for idx, (lbl, w) in enumerate([("#", 8), ("التاريخ", 14), ("رقم الهاتف", 18), ("حالة الرد / ملاحظة العميل", 58)], start=1):
        cell = ws2.cell(row=3, column=idx, value=lbl)
        cell.font = f_hdr
        cell.fill = blue_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
        ws2.column_dimensions[get_column_letter(idx)].width = w

    for idx_f, fup in enumerate(weekly_data.get("followups", []), start=1):
        r = idx_f + 3
        ws2.row_dimensions[r].height = 22
        for ci, val in enumerate([idx_f, fup["call_date"], fup["customer_phone"], fup["feedback_text"]], start=1):
            c = ws2.cell(row=r, column=ci, value=val)
            c.font = f_body
            c.border = border
            c.alignment = Alignment(horizontal="right" if ci == 4 else "center", vertical="center", wrap_text=True)
            if r % 2 == 1:
                c.fill = zebra_fill

    # Sheet 3: Damage & Loss Cases
    ws3 = wb.create_sheet(title="Damage & Loss - التلف")
    ws3.views.sheetView[0].rightToLeft = True
    ws3.merge_cells("A1:G1")
    ws3["A1"] = "حالات التلف والفقدان الموثقة (Damage & Loss Cases)"
    ws3["A1"].font = f_title
    ws3["A1"].fill = navy_fill
    ws3["A1"].alignment = Alignment(horizontal="right", vertical="center")
    ws3.row_dimensions[1].height = 28

    for idx, (lbl, w) in enumerate(
        [("Case #", 14), ("العميل", 20), ("التلفون", 16), ("القطعة", 24), ("المشكلة", 14), ("الحالة", 16), ("الملاحظات", 40)],
        start=1,
    ):
        cell = ws3.cell(row=3, column=idx, value=lbl)
        cell.font = f_hdr
        cell.fill = blue_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
        ws3.column_dimensions[get_column_letter(idx)].width = w

    for idx_c, cs in enumerate(weekly_data.get("doc_cases", []), start=1):
        r = idx_c + 3
        ws3.row_dimensions[r].height = 22
        for ci, val in enumerate(
            [
                cs["case_number"],
                cs["customer_name"],
                cs["customer_phone"],
                cs["item_description"],
                cs["issue_label"],
                cs["status_label"],
                cs["comments"],
            ],
            start=1,
        ):
            c = ws3.cell(row=r, column=ci, value=val)
            c.font = f_body
            c.border = border
            c.alignment = Alignment(horizontal="right" if ci in (2, 4, 7) else "center", vertical="center", wrap_text=True)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
