"""CLI interface for the Bahraini Laundry Damage & Loss AI Agent (Task 1)."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

from backend.db import (
    UPLOADS_DIR,
    add_case_comment,
    bulk_add_customer_followups,
    clear_sample_data,
    create_case,
    format_bhd,
    get_case,
    get_weekly_report_data,
    init_db,
    list_cases,
    list_daily_reports,
    seed_reports_sample_if_empty,
    seed_sample_data_if_empty,
    update_case,
    upsert_daily_report,
)
from backend.erp_sync import get_sync_status, save_erp_snapshot
from backend.exporter import (
    generate_excel_bytes,
    generate_pdf_bytes,
    generate_weekly_report_excel_bytes,
    generate_weekly_report_pdf_bytes,
)
from backend.parser import (
    parse_bulk_followups,
    parse_daily_report_text,
    parse_random_complaint,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _copy_image_arg(src_str: str | None) -> str:
    if not src_str:
        return ""
    src = Path(src_str)
    if not src.exists():
        raise FileNotFoundError(f"Image not found: {src}")
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    ext = src.suffix.lower() or ".png"
    fname = f"cli_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}{ext}"
    dest = UPLOADS_DIR / fname
    shutil.copy2(src, dest)
    return f"uploads/{fname}"


def main() -> None:
    init_db()
    seed_sample_data_if_empty()
    seed_reports_sample_if_empty()

    parser = argparse.ArgumentParser(description="Bahraini Laundry Damage & Loss CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_stats = sub.add_parser("stats", help="Show KPIs summary")
    p_stats.add_argument("--month", default="", help="Filter by YYYY-MM")
    p_stats.add_argument("--json", action="store_true", dest="as_json")

    p_list = sub.add_parser("list", help="List cases with optional filters")
    p_list.add_argument("--status", default="all", help="all | open | pending | under_repair | awaiting_compensation | closed | rejected")
    p_list.add_argument("--month", default="")
    p_list.add_argument("--urgent", action="store_true", help="Only SLA <= 7d / overdue")
    p_list.add_argument("--angry", action="store_true", help="Only angry customers")

    p_add = sub.add_parser("add-raw", help="Parse random Arabic/English complaint text and add case")
    p_add.add_argument("text", help="Unstructured complaint message")
    p_add.add_argument("--before", default="", help="Path to Before Wash photo")
    p_add.add_argument("--after", default="", help="Path to After Wash photo")

    p_upd = sub.add_parser("update", help="Update an existing case")
    p_upd.add_argument("case_ref", help="Case ID or Case Number (e.g. CASE-001)")
    p_upd.add_argument("--status", default="")
    p_upd.add_argument("--resolution", default="")
    p_upd.add_argument("--cost", type=float, default=None, help="Cost in BHD (e.g. 4.500)")
    p_upd.add_argument("--angry", type=int, choices=[0, 1], default=None)
    p_upd.add_argument("--followup", type=int, choices=[0, 1], default=None)
    p_upd.add_argument("--comment", default="")

    p_close = sub.add_parser("close", help="Close a case with resolution and BHD cost")
    p_close.add_argument("case_ref", help="Case ID or Case Number (e.g. CASE-001)")
    p_close.add_argument("--resolution", default="repaired", choices=["repaired", "compensated", "found", "rejected_preexisting"])
    p_close.add_argument("--cost", type=float, default=0.0, help="Cost in BHD")
    p_close.add_argument("--comment", default="")

    p_exp = sub.add_parser("export", help="Export filtered cases to Excel (.xlsx) or PDF (.pdf)")
    p_exp.add_argument("--format", required=True, choices=["excel", "pdf"])
    p_exp.add_argument("--out", required=True, help="Output file path")
    p_exp.add_argument("--month", default="")
    p_exp.add_argument("--from", dest="date_from", default="")
    p_exp.add_argument("--to", dest="date_to", default="")
    p_exp.add_argument("--statuses", default="all")
    p_exp.add_argument("--photos", action="store_true", help="Include Before/After photos in PDF")

    sub.add_parser("clear-samples", help="Remove demo sample records")

    p_dadd = sub.add_parser("daily-add", help="Log a daily report and print WhatsApp message")
    p_dadd.add_argument("--raw", default="", help="Unstructured daily report text")
    p_dadd.add_argument("--date", default="", help="Report date YYYY-MM-DD")
    p_dadd.add_argument("--orders", type=int, default=None)
    p_dadd.add_argument("--conversations", type=int, default=None)
    p_dadd.add_argument("--reservice", type=int, default=None)
    p_dadd.add_argument("--refix", type=int, default=None)
    p_dadd.add_argument("--old-refix", action="store_true")
    p_dadd.add_argument("--other", type=int, default=None)
    p_dadd.add_argument("--wipes", type=int, default=None)
    p_dadd.add_argument("--offers", type=int, default=None)
    p_dadd.add_argument("--numbers", default=None)
    p_dadd.add_argument(
        "--extra",
        action="append",
        default=[],
        help='Extra custom WhatsApp field as "Label=Value" or "bottom:Label=Value"',
    )

    p_dlist = sub.add_parser("daily-list", help="List saved daily reports")
    p_dlist.add_argument("--from", dest="date_from", default="")
    p_dlist.add_argument("--to", dest="date_to", default="")

    p_fbulk = sub.add_parser("followup-bulk", help="Bulk-add customer follow-up calls")
    p_fbulk.add_argument("--date", required=True, help="Call date YYYY-MM-DD")
    p_fbulk.add_argument("--raw", required=True, help="Multiline phone + feedback notes")

    p_wexp = sub.add_parser("weekly-export", help="Export official Weekly Report PDF or Excel")
    p_wexp.add_argument("--from", dest="date_from", required=True, help="Start date YYYY-MM-DD")
    p_wexp.add_argument("--to", dest="date_to", required=True, help="End date YYYY-MM-DD")
    p_wexp.add_argument("--format", required=True, choices=["pdf", "excel"])
    p_wexp.add_argument("--out", required=True, help="Output file path")
    p_wexp.add_argument("--author", default="حازم")
    p_wexp.add_argument("--lost-line", default="")
    p_wexp.add_argument("--refix-line", default="")

    sub.add_parser("sync-status", help="Show current local + Dilmun ERP sync status")

    p_srec = sub.add_parser("sync-record", help="Record latest Dilmun ERP snapshot pulled by Browser Agent")
    p_srec.add_argument("--conversations", type=int, default=None)
    p_srec.add_argument("--conversations-7d", type=int, default=None)
    p_srec.add_argument("--delivery-rate-7d", type=float, default=None)
    p_srec.add_argument("--untagged", type=int, default=None)
    p_srec.add_argument("--latest-tag", default=None)
    p_srec.add_argument("--latest-campaign", default=None)
    p_srec.add_argument("--orders", type=int, default=None)
    p_srec.add_argument("--notes", default=None)

    args = parser.parse_args()

    if args.cmd == "stats":
        filters = {"date_mode": "month", "month": args.month} if args.month else {}
        res = list_cases(filters)
        if args.as_json:
            print(json.dumps(res["kpis"], ensure_ascii=False, indent=2))
            return
        k = res["kpis"]
        print(f"=== ملخص حالات التلف والفقدان ({res['filter_summary']}) ===")
        print(f"Total Cases: {k['total']} | Open: {k['open_total']} (Pending: {k['pending']}, Repair: {k['under_repair']}, Comp: {k['awaiting_compensation']})")
        print(f"Closed: {k['closed']} | Rejected: {k['rejected']} | SLA Compliance: {k['sla_compliance_pct']}%")
        print(f"Overdue (>21d): {k['sla_overdue_open']} | Angry Open: {k['angry_open']} | Needs Call: {k['followup_open']}")
        print(f"Repair Cost: {k['repair_cost_formatted']} | Compensation: {k['compensation_cost_formatted']} | Total: {k['total_cost_formatted']}")
        return

    if args.cmd == "list":
        filters = {
            "statuses": args.status,
            "date_mode": "month" if args.month else "all",
            "month": args.month,
            "alert_filter": "sla_urgent" if args.urgent else ("angry" if args.angry else "all"),
        }
        res = list_cases(filters)
        for c in res["cases"]:
            flags = []
            if c["is_angry"]:
                flags.append("ANGRY")
            if c["needs_followup"]:
                flags.append("CALL")
            flag_str = f" [{'/'.join(flags)}]" if flags else ""
            print(
                f"{c['case_number']} | {c['customer_name']} ({c['customer_phone']}) | "
                f"{c['item_description']} | {c['status']} | {c['sla_label']} | {c['cost_bhd_formatted']}{flag_str}"
            )
        print(f"--- Total shown: {len(res['cases'])} ---")
        return

    if args.cmd == "add-raw":
        parsed = parse_random_complaint(args.text)
        if args.before:
            parsed["before_image"] = _copy_image_arg(args.before)
        if args.after:
            parsed["after_image"] = _copy_image_arg(args.after)
        created = create_case(parsed)
        print(json.dumps(created, ensure_ascii=False, indent=2))
        return

    if args.cmd == "update":
        updates = {}
        if args.status:
            updates["status"] = args.status
        if args.resolution:
            updates["resolution_type"] = args.resolution
        if args.cost is not None:
            updates["cost_bhd"] = args.cost
        if args.angry is not None:
            updates["is_angry"] = args.angry
        if args.followup is not None:
            updates["needs_followup"] = args.followup
        if args.comment:
            updates["comment_note"] = args.comment
        updated = update_case(args.case_ref, updates)
        if not updated:
            print(f"Case not found: {args.case_ref}", file=sys.stderr)
            sys.exit(1)
        print(f"Updated {updated['case_number']}: status={updated['status']}, cost={updated['cost_bhd_formatted']}, sla={updated['sla_label']}")
        return

    if args.cmd == "close":
        status = "rejected" if args.resolution == "rejected_preexisting" else "closed"
        updated = update_case(
            args.case_ref,
            {
                "status": status,
                "resolution_type": args.resolution,
                "cost_bhd": args.cost,
                "comment_note": args.comment or f"Closed ({args.resolution}) - {format_bhd(args.cost)}",
            },
        )
        if not updated:
            print(f"Case not found: {args.case_ref}", file=sys.stderr)
            sys.exit(1)
        print(f"Closed {updated['case_number']}: {updated['resolution_label']} | {updated['cost_bhd_formatted']}")
        return

    if args.cmd == "export":
        date_mode = "all"
        if args.month:
            date_mode = "month"
        elif args.date_from or args.date_to:
            date_mode = "custom"
        filters = {
            "date_mode": date_mode,
            "month": args.month,
            "date_from": args.date_from,
            "date_to": args.date_to,
            "statuses": args.statuses,
        }
        res = list_cases(filters)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if args.format == "excel":
            data = generate_excel_bytes(res["cases"], res["kpis"], res["filter_summary"])
        else:
            data = generate_pdf_bytes(
                res["cases"],
                res["kpis"],
                res["filter_summary"],
                include_photos=args.photos,
            )
        out_path.write_bytes(data)
        print(f"Exported {len(res['cases'])} cases to {out_path}")
        return

    if args.cmd == "clear-samples":
        deleted = clear_sample_data()
        print(f"Cleared {deleted} sample records.")
        return

    if args.cmd == "daily-add":
        payload = parse_daily_report_text(args.raw) if args.raw else {}
        if args.date:
            payload["report_date"] = args.date
        if args.orders is not None:
            payload["orders_count"] = args.orders
        if args.conversations is not None:
            payload["conversations_count"] = args.conversations
        if args.reservice is not None:
            payload["reservice_count"] = args.reservice
        if args.refix is not None:
            payload["refix_count"] = args.refix
        if args.old_refix:
            payload["refix_is_old"] = 1
        if args.other is not None:
            payload["other_complaints"] = args.other
        if args.wipes is not None:
            payload["wipes_inquiries"] = args.wipes
        if args.offers is not None:
            payload["offers_inquiries"] = args.offers
        if args.numbers is not None:
            payload["contact_numbers"] = args.numbers
        if args.extra:
            extras = list(payload.get("custom_fields") or [])
            for raw_item in args.extra:
                section = "top"
                entry = raw_item.strip()
                if entry.lower().startswith("bottom:"):
                    section = "bottom"
                    entry = entry[7:].strip()
                elif entry.lower().startswith("top:"):
                    entry = entry[4:].strip()
                if "=" in entry:
                    lbl, val = entry.split("=", 1)
                elif ":" in entry:
                    lbl, val = entry.split(":", 1)
                else:
                    continue
                extras.append({"label": lbl.strip(), "value": val.strip(), "section": section})
            payload["custom_fields"] = extras
        saved = upsert_daily_report(payload)
        print(f"Saved Daily Report for {saved['report_date']} ({saved['weekday_ar']}):")
        print("--- WHATSAPP MESSAGE ---")
        print(saved["whatsapp_text"])
        return

    if args.cmd == "daily-list":
        rows = list_daily_reports(date_from=args.date_from or None, date_to=args.date_to or None, ascending=True)
        for r in rows:
            print(
                f"{r['date_dmy']} ({r['weekday_ar']}) | Orders: {r['orders_count']} | "
                f"Conv: {r['conversations_count']} | Reservice: {r['reservice_count']} | "
                f"Refix: {r['refix_count']} | Total Complaints: {r['total_complaints']}"
            )
        return

    if args.cmd == "followup-bulk":
        items = parse_bulk_followups(args.raw, args.date)
        added = bulk_add_customer_followups(items)
        print(f"Added {len(added)} customer follow-up calls for {args.date}.")
        return

    if args.cmd == "weekly-export":
        weekly = get_weekly_report_data(args.date_from, args.date_to)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if args.format == "pdf":
            data = generate_weekly_report_pdf_bytes(
                weekly,
                prepared_by=args.author,
                custom_lost_line=args.lost_line,
                custom_refix_line=args.refix_line,
            )
        else:
            data = generate_weekly_report_excel_bytes(weekly, prepared_by=args.author)
        out_path.write_bytes(data)
        print(f"Exported Weekly Report ({args.format.upper()}) to {out_path}")
        return

    if args.cmd == "sync-status":
        print(json.dumps(get_sync_status(), ensure_ascii=False, indent=2))
        return

    if args.cmd == "sync-record":
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        updates = {
            "snapshot_date": datetime.now().strftime("%Y-%m-%d"),
            "last_erp_sync_at": now_str,
            "source": "antigravity_browser_agent",
        }
        if args.conversations is not None:
            updates["whatsapp_conversations_1d"] = args.conversations
            updates["whatsapp_connected"] = True
        if args.conversations_7d is not None:
            updates["whatsapp_conversations_7d"] = args.conversations_7d
            updates["whatsapp_connected"] = True
        if args.delivery_rate_7d is not None:
            updates["whatsapp_delivery_rate_7d"] = args.delivery_rate_7d
        if args.untagged is not None:
            updates["whatsapp_untagged_count"] = args.untagged
        if args.latest_tag is not None:
            updates["latest_tag"] = args.latest_tag
        if args.latest_campaign is not None:
            updates["latest_campaign"] = args.latest_campaign
        if args.orders is not None:
            updates["dms_orders_1d"] = args.orders
            updates["dms_connected"] = True
        if args.notes is not None:
            updates["notes"] = args.notes
        snap = save_erp_snapshot(updates)
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return


if __name__ == "__main__":
    main()
