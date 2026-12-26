"""SQLite persistence, 21-day SLA engine, filtering, KPIs, and Bahraini sample data."""
from __future__ import annotations

import calendar
from contextlib import contextmanager
import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
INBOX_DIR = BASE_DIR / "inbox"
DEFAULT_DB_PATH = DATA_DIR / "laundry_hub.db"

SLA_DAYS = 21

ACTIVE_STATUSES = ("pending", "under_repair", "awaiting_compensation")
TERMINAL_STATUSES = ("closed", "rejected")
ALL_STATUSES = ACTIVE_STATUSES + TERMINAL_STATUSES

STATUS_LABELS = {
    "pending": "Pending",
    "under_repair": "Under Repair",
    "awaiting_compensation": "Compensation",
    "closed": "Closed",
    "rejected": "Rejected",
}

ISSUE_LABELS = {
    "damage": "Damage",
    "loss": "Loss",
}

CATEGORY_LABELS = {
    "shoes": "Shoes",
    "clothes": "Clothes",
}

RESOLUTION_LABELS = {
    "none": "—",
    "repaired": "Repaired",
    "compensated": "Compensated",
    "found": "Found",
    "rejected_preexisting": "Not Laundry Fault",
}


def format_bhd(amount: float | int | None) -> str:
    try:
        val = float(amount or 0.0)
    except (TypeError, ValueError):
        val = 0.0
    return f"{val:.3f} BHD"


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    (INBOX_DIR / "processed").mkdir(parents=True, exist_ok=True)


@contextmanager
def get_connection(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    ensure_dirs()
    path = db_path or DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_number TEXT UNIQUE NOT NULL,
                order_number TEXT DEFAULT '',
                customer_name TEXT NOT NULL,
                customer_phone TEXT DEFAULT '',
                complaint_date TEXT NOT NULL,
                due_date TEXT NOT NULL,
                closed_date TEXT DEFAULT NULL,
                item_category TEXT NOT NULL DEFAULT 'shoes',
                item_description TEXT DEFAULT '',
                issue_type TEXT NOT NULL DEFAULT 'damage',
                fault_source TEXT NOT NULL DEFAULT 'pending_check',
                status TEXT NOT NULL DEFAULT 'pending',
                resolution_type TEXT NOT NULL DEFAULT 'none',
                cost_bhd REAL NOT NULL DEFAULT 0.0,
                is_angry INTEGER NOT NULL DEFAULT 0,
                needs_followup INTEGER NOT NULL DEFAULT 0,
                followup_note TEXT DEFAULT '',
                before_image TEXT DEFAULT '',
                after_image TEXT DEFAULT '',
                comments TEXT DEFAULT '',
                raw_input TEXT DEFAULT '',
                is_sample INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS case_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                author TEXT DEFAULT 'الموظف',
                note TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
            CREATE INDEX IF NOT EXISTS idx_cases_complaint_date ON cases(complaint_date);
            CREATE INDEX IF NOT EXISTS idx_cases_closed_date ON cases(closed_date);
            CREATE INDEX IF NOT EXISTS idx_comments_case_id ON case_comments(case_id);

            CREATE TABLE IF NOT EXISTS daily_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_date TEXT UNIQUE NOT NULL,
                orders_count INTEGER NOT NULL DEFAULT 0,
                conversations_count INTEGER NOT NULL DEFAULT 0,
                reservice_count INTEGER NOT NULL DEFAULT 0,
                refix_count INTEGER NOT NULL DEFAULT 0,
                refix_is_old INTEGER NOT NULL DEFAULT 0,
                other_complaints INTEGER NOT NULL DEFAULT 0,
                total_complaints INTEGER NOT NULL DEFAULT 0,
                wipes_inquiries INTEGER NOT NULL DEFAULT 0,
                offers_inquiries INTEGER NOT NULL DEFAULT 0,
                contact_numbers TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                custom_fields_json TEXT DEFAULT '[]',
                complaint_summary TEXT DEFAULT '',
                details_json TEXT DEFAULT '{}',
                is_sample INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS customer_followups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                call_date TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                feedback_text TEXT NOT NULL,
                is_sample INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_daily_report_date ON daily_reports(report_date);
            CREATE INDEX IF NOT EXISTS idx_followups_call_date ON customer_followups(call_date);
            """
        )
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(daily_reports)").fetchall()}
        if "custom_fields_json" not in cols:
            conn.execute("ALTER TABLE daily_reports ADD COLUMN custom_fields_json TEXT DEFAULT '[]'")
        if "complaint_summary" not in cols:
            conn.execute("ALTER TABLE daily_reports ADD COLUMN complaint_summary TEXT DEFAULT ''")
        if "details_json" not in cols:
            conn.execute("ALTER TABLE daily_reports ADD COLUMN details_json TEXT DEFAULT '{}'")


def _parse_iso_date(value: str | None, fallback: date | None = None) -> date:
    if value:
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            pass
    return fallback or date.today()


def compute_due_date(complaint_date_str: str) -> str:
    start = _parse_iso_date(complaint_date_str)
    return (start + timedelta(days=SLA_DAYS)).isoformat()


def enrich_case_sla(case_dict: dict[str, Any], today_date: date | None = None) -> dict[str, Any]:
    today = today_date or date.today()
    row = dict(case_dict)
    comp_dt = _parse_iso_date(row.get("complaint_date"), today)
    due_dt = comp_dt + timedelta(days=SLA_DAYS)
    row["due_date"] = due_dt.isoformat()

    status = row.get("status", "pending")
    cost = float(row.get("cost_bhd") or 0.0)
    row["cost_bhd"] = round(cost, 3)
    row["cost_bhd_formatted"] = format_bhd(row["cost_bhd"])
    row["status_label"] = STATUS_LABELS.get(status, status)
    row["issue_label"] = ISSUE_LABELS.get(row.get("issue_type", "damage"), row.get("issue_type", ""))
    row["category_label"] = CATEGORY_LABELS.get(row.get("item_category", "shoes"), row.get("item_category", ""))
    row["resolution_label"] = RESOLUTION_LABELS.get(row.get("resolution_type", "none"), "—")
    row["is_active"] = status in ACTIVE_STATUSES

    if status in ACTIVE_STATUSES:
        elapsed = max(0, (today - comp_dt).days)
        remaining = SLA_DAYS - elapsed
        progress = min(100, round((elapsed / SLA_DAYS) * 100))
        row["elapsed_days"] = elapsed
        row["remaining_days"] = remaining
        row["resolution_days"] = None
        row["sla_progress_pct"] = progress
        row["sla_met"] = remaining >= 0

        if remaining < 0:
            late_by = abs(remaining)
            row["sla_level"] = "overdue"
            row["sla_label"] = f"Overdue by {late_by}d (متأخر {late_by} يوم)"
        elif remaining <= 3:
            row["sla_level"] = "critical"
            if remaining == 0:
                row["sla_label"] = "Due Today! (آخر يوم)"
            else:
                row["sla_label"] = f"{remaining}d left (باقي {remaining} يوم)"
        elif remaining <= 7:
            row["sla_level"] = "warning"
            row["sla_label"] = f"{remaining}d left (باقي {remaining} أيام)"
        else:
            row["sla_level"] = "ok"
            row["sla_label"] = f"{remaining}d left (باقي {remaining} يوم)"
    else:
        closed_dt = _parse_iso_date(row.get("closed_date"), today)
        res_days = max(0, (closed_dt - comp_dt).days)
        met = res_days <= SLA_DAYS
        row["elapsed_days"] = res_days
        row["remaining_days"] = None
        row["resolution_days"] = res_days
        row["sla_progress_pct"] = 100
        row["sla_met"] = met
        row["sla_level"] = "closed_ok" if met else "closed_late"
        if met:
            row["sla_label"] = f"Closed in {res_days}d ✓"
        else:
            row["sla_label"] = f"Closed in {res_days}d (>21d)"

    return row


def _next_case_number(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT case_number FROM cases").fetchall()
    max_num = 0
    for r in rows:
        cn = str(r["case_number"] or "")
        if cn.upper().startswith("CASE-"):
            part = cn[5:]
            if part.isdigit():
                max_num = max(max_num, int(part))
    return f"CASE-{max_num + 1:03d}"


def create_case(payload: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today_str = date.today().isoformat()
    complaint_date = _parse_iso_date(payload.get("complaint_date"), date.today()).isoformat()
    due_date = compute_due_date(complaint_date)

    status = payload.get("status") or "pending"
    if status not in ALL_STATUSES:
        status = "pending"

    closed_date = payload.get("closed_date")
    if status in TERMINAL_STATUSES and not closed_date:
        closed_date = today_str
    elif status in ACTIVE_STATUSES:
        closed_date = None

    item_category = payload.get("item_category") or "shoes"
    if item_category not in ("shoes", "clothes"):
        item_category = "shoes"

    issue_type = payload.get("issue_type") or "damage"
    if issue_type not in ("damage", "loss"):
        issue_type = "damage"

    fault_source = payload.get("fault_source") or "pending_check"
    if fault_source not in ("pending_check", "our_fault", "pre_existing"):
        fault_source = "pending_check"

    resolution_type = payload.get("resolution_type") or "none"
    if resolution_type not in ("none", "repaired", "compensated", "found", "rejected_preexisting"):
        resolution_type = "none"

    try:
        cost_bhd = round(max(0.0, float(payload.get("cost_bhd") or 0.0)), 3)
    except (TypeError, ValueError):
        cost_bhd = 0.0

    is_angry = 1 if payload.get("is_angry") in (1, True, "1", "true", "True") else 0
    needs_followup = 1 if (payload.get("needs_followup") in (1, True, "1", "true", "True") or is_angry == 1) else 0
    if "needs_followup" in payload and payload["needs_followup"] in (0, False, "0", "false", "False"):
        needs_followup = 0

    is_sample = 1 if payload.get("is_sample") in (1, True, "1") else 0

    with get_connection(db_path) as conn:
        case_number = (payload.get("case_number") or "").strip() or _next_case_number(conn)
        cur = conn.execute(
            """
            INSERT INTO cases (
                case_number, order_number, customer_name, customer_phone,
                complaint_date, due_date, closed_date,
                item_category, item_description, issue_type, fault_source,
                status, resolution_type, cost_bhd,
                is_angry, needs_followup, followup_note,
                before_image, after_image, comments, raw_input,
                is_sample, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_number,
                str(payload.get("order_number") or "").strip(),
                str(payload.get("customer_name") or "زبون غير محدد").strip() or "زبون غير محدد",
                str(payload.get("customer_phone") or "").strip(),
                complaint_date,
                due_date,
                closed_date,
                item_category,
                str(payload.get("item_description") or "").strip(),
                issue_type,
                fault_source,
                status,
                resolution_type,
                cost_bhd,
                is_angry,
                needs_followup,
                str(payload.get("followup_note") or "").strip(),
                str(payload.get("before_image") or "").strip(),
                str(payload.get("after_image") or "").strip(),
                str(payload.get("comments") or "").strip(),
                str(payload.get("raw_input") or "").strip(),
                is_sample,
                now_str,
                now_str,
            ),
        )
        new_id = cur.lastrowid
        row = conn.execute("SELECT * FROM cases WHERE id = ?", (new_id,)).fetchone()
        return enrich_case_sla(dict(row))


def get_case(case_ref: int | str, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_connection(db_path) as conn:
        if isinstance(case_ref, int) or str(case_ref).isdigit():
            row = conn.execute("SELECT * FROM cases WHERE id = ?", (int(case_ref),)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM cases WHERE UPPER(case_number) = UPPER(?)",
                (str(case_ref).strip(),),
            ).fetchone()
        if not row:
            return None
        return enrich_case_sla(dict(row))


def get_case_comments(case_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM case_comments WHERE case_id = ? ORDER BY id DESC",
            (case_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def add_case_comment(
    case_id: int,
    note: str,
    author: str = "الموظف",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_note = str(note or "").strip()
    if not clean_note:
        raise ValueError("Comment note cannot be empty.")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO case_comments (case_id, author, note, created_at) VALUES (?, ?, ?, ?)",
            (case_id, author, clean_note, now_str),
        )
        conn.execute("UPDATE cases SET updated_at = ? WHERE id = ?", (now_str, case_id))
        row = conn.execute("SELECT * FROM case_comments WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_case(
    case_ref: int | str,
    updates: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    existing = get_case(case_ref, db_path=db_path)
    if not existing:
        return None
    case_id = existing["id"]

    allowed_fields = {
        "order_number",
        "customer_name",
        "customer_phone",
        "complaint_date",
        "closed_date",
        "item_category",
        "item_description",
        "issue_type",
        "fault_source",
        "status",
        "resolution_type",
        "cost_bhd",
        "is_angry",
        "needs_followup",
        "followup_note",
        "before_image",
        "after_image",
        "comments",
    }

    fields_to_set: dict[str, Any] = {}
    for key, val in updates.items():
        if key not in allowed_fields:
            continue
        if key == "cost_bhd":
            try:
                fields_to_set[key] = round(max(0.0, float(val or 0.0)), 3)
            except (TypeError, ValueError):
                fields_to_set[key] = 0.0
        elif key in ("is_angry", "needs_followup"):
            fields_to_set[key] = 1 if val in (1, True, "1", "true", "True") else 0
        elif key == "complaint_date":
            iso = _parse_iso_date(str(val), date.today()).isoformat()
            fields_to_set["complaint_date"] = iso
            fields_to_set["due_date"] = compute_due_date(iso)
        elif key == "closed_date":
            fields_to_set["closed_date"] = str(val)[:10] if val else None
        else:
            fields_to_set[key] = str(val).strip() if val is not None else ""

    new_status = fields_to_set.get("status", existing["status"])
    if "status" in fields_to_set:
        if new_status in TERMINAL_STATUSES:
            if not fields_to_set.get("closed_date") and not existing.get("closed_date"):
                fields_to_set["closed_date"] = date.today().isoformat()
            if new_status == "rejected" and "resolution_type" not in fields_to_set:
                fields_to_set["resolution_type"] = "rejected_preexisting"
                fields_to_set["fault_source"] = "pre_existing"
            # Closing clears follow-up unless explicitly requested
            if "needs_followup" not in fields_to_set:
                fields_to_set["needs_followup"] = 0
        elif new_status in ACTIVE_STATUSES:
            fields_to_set["closed_date"] = None

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    fields_to_set["updated_at"] = now_str

    with get_connection(db_path) as conn:
        if fields_to_set:
            set_clause = ", ".join(f"{k} = ?" for k in fields_to_set)
            params = list(fields_to_set.values()) + [case_id]
            conn.execute(f"UPDATE cases SET {set_clause} WHERE id = ?", params)

        comment_note = str(updates.get("comment_note") or "").strip()
        if comment_note:
            conn.execute(
                "INSERT INTO case_comments (case_id, author, note, created_at) VALUES (?, ?, ?, ?)",
                (case_id, "الموظف", comment_note, now_str),
            )

        row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        return enrich_case_sla(dict(row))


def delete_case(case_ref: int | str, db_path: Path | None = None) -> bool:
    existing = get_case(case_ref, db_path=db_path)
    if not existing:
        return False
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM cases WHERE id = ?", (existing["id"],))
    return True


def clear_sample_data(db_path: Path | None = None) -> int:
    with get_connection(db_path) as conn:
        c1 = conn.execute("DELETE FROM cases WHERE is_sample = 1").rowcount
        c2 = conn.execute("DELETE FROM daily_reports WHERE is_sample = 1").rowcount
        c3 = conn.execute("DELETE FROM customer_followups WHERE is_sample = 1").rowcount
        return c1 + c2 + c3


def _resolve_date_bounds(filters: dict[str, Any], today: date) -> tuple[date | None, date | None]:
    mode = (filters.get("date_mode") or "all").strip()
    if mode == "this_month":
        start = date(today.year, today.month, 1)
        last_day = calendar.monthrange(today.year, today.month)[1]
        end = date(today.year, today.month, last_day)
        return start, end
    if mode == "month":
        month_str = (filters.get("month") or "").strip()
        if len(month_str) == 7 and month_str[4] == "-":
            try:
                y, m = int(month_str[:4]), int(month_str[5:7])
                start = date(y, m, 1)
                end = date(y, m, calendar.monthrange(y, m)[1])
                return start, end
            except ValueError:
                pass
        return None, None
    if mode == "last_7":
        return today - timedelta(days=6), today
    if mode == "last_30":
        return today - timedelta(days=29), today
    if mode == "custom":
        d_from = (filters.get("date_from") or "").strip()
        d_to = (filters.get("date_to") or "").strip()
        start = _parse_iso_date(d_from) if d_from else None
        end = _parse_iso_date(d_to) if d_to else None
        return start, end
    return None, None


def build_period_label(filters: dict[str, Any], today: date | None = None) -> str:
    today = today or date.today()
    mode = (filters.get("date_mode") or "all").strip()
    if mode == "this_month":
        return f"This Month ({today.strftime('%Y-%m')})"
    if mode == "month" and filters.get("month"):
        return f"Month: {filters['month']}"
    if mode == "last_7":
        return "Last 7 Days"
    if mode == "last_30":
        return "Last 30 Days"
    if mode == "custom":
        df = filters.get("date_from") or "..."
        dt = filters.get("date_to") or "..."
        return f"{df} → {dt}"
    return "All Dates"


def build_filter_summary(filters: dict[str, Any], today: date | None = None) -> str:
    today = today or date.today()
    parts: list[str] = []

    date_field_label = "Closed Date" if filters.get("date_field") == "closed_date" else "Complaint Date"
    parts.append(f"{date_field_label}: {build_period_label(filters, today)}")

    statuses_raw = (filters.get("statuses") or "").strip()
    if statuses_raw and statuses_raw != "all":
        st_list = [s.strip() for s in statuses_raw.split(",") if s.strip()]
        if set(st_list) == set(ACTIVE_STATUSES):
            parts.append("Status: All Open")
        else:
            parts.append("Status: " + ", ".join(STATUS_LABELS.get(s, s) for s in st_list))

    issue_type = (filters.get("issue_type") or "all").strip()
    if issue_type in ISSUE_LABELS:
        parts.append(f"Issue: {ISSUE_LABELS[issue_type]}")

    cat = (filters.get("item_category") or "all").strip()
    if cat in CATEGORY_LABELS:
        parts.append(f"Category: {CATEGORY_LABELS[cat]}")

    alert = (filters.get("alert_filter") or "all").strip()
    alert_map = {
        "angry": "Angry Customers",
        "followup": "Needs Follow-up Call",
        "sla_urgent": "Due ≤ 7 Days / Overdue",
        "overdue": "Overdue (> 21 Days)",
    }
    if alert in alert_map:
        parts.append(f"Priority: {alert_map[alert]}")

    if filters.get("angry_only") in (1, True, "1", "true"):
        parts.append("Angry Only")
    if filters.get("sla_urgent_only") in (1, True, "1", "true"):
        parts.append("Due ≤ 7d / Overdue Only")

    search = (filters.get("search") or "").strip()
    if search:
        parts.append(f"Search: '{search}'")

    return " | ".join(parts)


def list_cases(
    filters: dict[str, Any] | None = None,
    db_path: Path | None = None,
    today_date: date | None = None,
) -> dict[str, Any]:
    filters = filters or {}
    today = today_date or date.today()

    with get_connection(db_path) as conn:
        all_rows = conn.execute("SELECT * FROM cases ORDER BY id DESC").fetchall()

    total_all = len(all_rows)
    has_samples = any(r["is_sample"] == 1 for r in all_rows)
    enriched = [enrich_case_sla(dict(r), today_date=today) for r in all_rows]

    # Apply filters
    date_field = "closed_date" if filters.get("date_field") == "closed_date" else "complaint_date"
    start_dt, end_dt = _resolve_date_bounds(filters, today)

    statuses_raw = (filters.get("statuses") or "").strip()
    allowed_statuses: set[str] | None = None
    if statuses_raw and statuses_raw != "all":
        if statuses_raw == "open":
            allowed_statuses = set(ACTIVE_STATUSES)
        else:
            allowed_statuses = {s.strip() for s in statuses_raw.split(",") if s.strip()}

    issue_type = (filters.get("issue_type") or "all").strip()
    item_category = (filters.get("item_category") or "all").strip()
    alert_filter = (filters.get("alert_filter") or "all").strip()
    angry_only = filters.get("angry_only") in (1, True, "1", "true")
    sla_urgent_only = filters.get("sla_urgent_only") in (1, True, "1", "true")
    search = (filters.get("search") or "").strip().lower()

    filtered: list[dict[str, Any]] = []
    for c in enriched:
        if start_dt or end_dt:
            raw_d = c.get(date_field)
            if not raw_d:
                continue
            d_val = _parse_iso_date(raw_d)
            if start_dt and d_val < start_dt:
                continue
            if end_dt and d_val > end_dt:
                continue

        if allowed_statuses is not None and c["status"] not in allowed_statuses:
            continue
        if issue_type in ("damage", "loss") and c["issue_type"] != issue_type:
            continue
        if item_category in ("shoes", "clothes") and c["item_category"] != item_category:
            continue

        if alert_filter == "angry" and not c["is_angry"]:
            continue
        elif alert_filter == "followup" and not c["needs_followup"]:
            continue
        elif alert_filter == "sla_urgent":
            if not c["is_active"] or (c["remaining_days"] is not None and c["remaining_days"] > 7):
                continue
        elif alert_filter == "overdue":
            if not c["is_active"] or (c["remaining_days"] is not None and c["remaining_days"] >= 0):
                continue

        if angry_only and not c["is_angry"]:
            continue
        if sla_urgent_only:
            if not c["is_active"] or (c["remaining_days"] is not None and c["remaining_days"] > 7):
                continue

        if search:
            haystack = " ".join(
                str(c.get(k) or "")
                for k in (
                    "case_number",
                    "order_number",
                    "customer_name",
                    "customer_phone",
                    "item_description",
                    "comments",
                    "followup_note",
                )
            ).lower()
            if search not in haystack:
                continue

        filtered.append(c)

    # Sort
    sort_by = (filters.get("sort_by") or "sla_urgency").strip()
    if sort_by == "newest":
        filtered.sort(key=lambda x: (x["complaint_date"], x["id"]), reverse=True)
    elif sort_by == "oldest":
        filtered.sort(key=lambda x: (x["complaint_date"], x["id"]))
    elif sort_by == "cost_desc":
        filtered.sort(key=lambda x: (x["cost_bhd"], x["id"]), reverse=True)
    else:
        # sla_urgency: active cases first by lowest remaining_days (most urgent first),
        # then closed/rejected cases newest first
        def _urgency_key(x: dict[str, Any]) -> tuple[int, int, int]:
            if x["is_active"]:
                rem = x["remaining_days"] if x["remaining_days"] is not None else 999
                return (0, rem, -x["id"])
            return (1, 0, -x["id"])

        filtered.sort(key=_urgency_key)

    return {
        "cases": filtered,
        "kpis": compute_kpis(filtered),
        "global_kpis": compute_kpis(enriched),
        "total_all": total_all,
        "has_samples": has_samples,
        "filter_summary": build_filter_summary(filters, today=today),
        "period_label": build_period_label(filters, today=today),
    }


def compute_kpis(cases: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(cases)
    pending = sum(1 for c in cases if c["status"] == "pending")
    under_repair = sum(1 for c in cases if c["status"] == "under_repair")
    awaiting_comp = sum(1 for c in cases if c["status"] == "awaiting_compensation")
    closed = sum(1 for c in cases if c["status"] == "closed")
    rejected = sum(1 for c in cases if c["status"] == "rejected")
    open_total = pending + under_repair + awaiting_comp

    shoes_count = sum(1 for c in cases if c["item_category"] == "shoes")
    clothes_count = sum(1 for c in cases if c["item_category"] == "clothes")
    damage_count = sum(1 for c in cases if c["issue_type"] == "damage")
    loss_count = sum(1 for c in cases if c["issue_type"] == "loss")

    angry_open = sum(1 for c in cases if c["is_active"] and c["is_angry"])
    followup_open = sum(1 for c in cases if c["is_active"] and c["needs_followup"])
    sla_overdue_open = sum(1 for c in cases if c["is_active"] and c["sla_level"] == "overdue")
    sla_critical_open = sum(1 for c in cases if c["is_active"] and c["sla_level"] == "critical")
    sla_warning_open = sum(
        1 for c in cases if c["is_active"] and c["sla_level"] in ("warning", "critical", "overdue")
    )

    terminal_cases = [c for c in cases if not c["is_active"]]
    if terminal_cases:
        met_count = sum(1 for c in terminal_cases if c.get("sla_met"))
        sla_compliance_pct = round((met_count / len(terminal_cases)) * 100, 1)
        avg_res_days = round(
            sum(c.get("resolution_days") or 0 for c in terminal_cases) / len(terminal_cases),
            1,
        )
    else:
        sla_compliance_pct = 100.0
        avg_res_days = 0.0

    repair_cases = [
        c
        for c in cases
        if c.get("resolution_type") == "repaired"
        or (c.get("resolution_type") == "none" and c.get("status") == "under_repair" and float(c.get("cost_bhd") or 0.0) > 0)
    ]
    comp_cases = [
        c
        for c in cases
        if c.get("resolution_type") == "compensated"
        or (c.get("resolution_type") == "none" and c.get("status") == "awaiting_compensation" and float(c.get("cost_bhd") or 0.0) > 0)
    ]
    repair_cost = round(sum(float(c.get("cost_bhd") or 0.0) for c in repair_cases), 3)
    comp_cost = round(sum(float(c.get("cost_bhd") or 0.0) for c in comp_cases), 3)
    total_cost = round(sum(float(c.get("cost_bhd") or 0.0) for c in cases), 3)
    repair_paid_count = sum(1 for c in repair_cases if float(c.get("cost_bhd") or 0.0) > 0 or c.get("resolution_type") == "repaired")
    comp_paid_count = sum(1 for c in comp_cases if float(c.get("cost_bhd") or 0.0) > 0 or c.get("resolution_type") == "compensated")

    return {
        "total": total,
        "open_total": open_total,
        "pending": pending,
        "under_repair": under_repair,
        "awaiting_compensation": awaiting_comp,
        "closed": closed,
        "rejected": rejected,
        "shoes_count": shoes_count,
        "clothes_count": clothes_count,
        "damage_count": damage_count,
        "loss_count": loss_count,
        "angry_open": angry_open,
        "followup_open": followup_open,
        "sla_overdue_open": sla_overdue_open,
        "sla_critical_open": sla_critical_open,
        "sla_warning_open": sla_warning_open,
        "sla_compliance_pct": sla_compliance_pct,
        "avg_resolution_days": avg_res_days,
        "repair_cost_bhd": repair_cost,
        "compensation_cost_bhd": comp_cost,
        "total_cost_bhd": total_cost,
        "repair_paid_count": repair_paid_count,
        "comp_paid_count": comp_paid_count,
        "repair_cost_formatted": format_bhd(repair_cost),
        "compensation_cost_formatted": format_bhd(comp_cost),
        "total_cost_formatted": format_bhd(total_cost),
    }


def _create_demo_shoe_image(path: Path, title: str, subtitle: str, is_after: bool, accent: tuple[int, int, int]) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 640, 420
    bg = (245, 248, 252) if not is_after else (254, 245, 245)
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    # Top badge bar
    bar_color = (15, 118, 110) if not is_after else (185, 28, 28)
    draw.rectangle([0, 0, w, 58], fill=bar_color)

    try:
        font_lg = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 24)
        font_sm = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 18)
    except OSError:
        font_lg = ImageFont.load_default()
        font_sm = ImageFont.load_default()

    draw.text((24, 15), title, fill=(255, 255, 255), font=font_lg)
    draw.text((24, 74), subtitle, fill=(51, 65, 85), font=font_sm)

    # Simple stylized sneaker illustration
    # Sole
    draw.rounded_rectangle([110, 275, 530, 325], radius=18, fill=(226, 232, 240), outline=(71, 85, 105), width=3)
    # Upper shoe body
    draw.polygon(
        [(130, 275), (155, 165), (255, 165), (330, 210), (495, 225), (520, 275)],
        fill=accent,
        outline=(51, 65, 85),
    )
    # Laces area
    for i in range(4):
        x = 265 + i * 24
        y = 185 + i * 10
        draw.line([(x, y), (x + 18, y + 8)], fill=(255, 255, 255), width=4)

    if is_after:
        # Highlighted damage callout circle + sole separation / stain
        draw.ellipse([365, 242, 465, 320], outline=(220, 38, 38), width=5)
        draw.ellipse([392, 260, 440, 292], fill=(239, 68, 68))
        draw.line([(375, 295), (455, 295)], fill=(153, 27, 27), width=6)
        draw.text((345, 336), "DAMAGE MARKED", fill=(185, 28, 28), font=font_sm)
    else:
        draw.text((225, 342), "CLEAN CONDITION", fill=(15, 118, 110), font=font_sm)

    img.save(path, format="PNG")


def seed_sample_data_if_empty(db_path: Path | None = None) -> bool:
    init_db(db_path)
    with get_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    if count > 0:
        return False

    samples_dir = UPLOADS_DIR / "samples"
    _create_demo_shoe_image(
        samples_dir / "nike_before.png",
        "BEFORE WASH - Nike Air White",
        "Pre-wash inspection photo (Sample)",
        is_after=False,
        accent=(250, 250, 252),
    )
    _create_demo_shoe_image(
        samples_dir / "nike_after.png",
        "AFTER WASH - Nike Air White",
        "Sole separation & yellowing noticed (Sample)",
        is_after=True,
        accent=(248, 244, 232),
    )
    _create_demo_shoe_image(
        samples_dir / "adidas_before.png",
        "BEFORE WASH - Adidas Ultraboost",
        "Pre-wash inspection photo (Sample)",
        is_after=False,
        accent=(59, 130, 246),
    )
    _create_demo_shoe_image(
        samples_dir / "adidas_after.png",
        "AFTER WASH - Adidas Ultraboost",
        "Side mesh tear after wash (Sample)",
        is_after=True,
        accent=(96, 165, 250),
    )
    _create_demo_shoe_image(
        samples_dir / "gucci_before.png",
        "BEFORE WASH - Gucci Leather Loafer",
        "Pre-wash inspection photo (Sample)",
        is_after=False,
        accent=(120, 82, 56),
    )
    _create_demo_shoe_image(
        samples_dir / "gucci_after.png",
        "AFTER WASH - Gucci Leather Loafer",
        "Leather discoloration - unrepairable (Sample)",
        is_after=True,
        accent=(168, 130, 102),
    )

    today = date.today()
    demo_cases = [
        {
            "case_number": "CASE-001",
            "order_number": "ORD-8841",
            "customer_name": "علي بوحمد",
            "customer_phone": "39445566",
            "complaint_date": (today - timedelta(days=16)).isoformat(),
            "item_category": "shoes",
            "item_description": "جوتي نايك أبيض (Nike Air)",
            "issue_type": "damage",
            "fault_source": "pending_check",
            "status": "pending",
            "resolution_type": "none",
            "cost_bhd": 0.0,
            "is_angry": 1,
            "needs_followup": 1,
            "followup_note": "لازم نتصل فيه اليوم نبلغه بقرار الفحص",
            "before_image": "uploads/samples/nike_before.png",
            "after_image": "uploads/samples/nike_after.png",
            "comments": "الزبون اشتكى إن النعل فك وصار اصفرار عقب الغسيل. الزبون متضايق وايد - Needs urgent check.",
            "is_sample": 1,
        },
        {
            "case_number": "CASE-002",
            "order_number": "ORD-8790",
            "customer_name": "فاطمة الدوسري",
            "customer_phone": "33112244",
            "complaint_date": (today - timedelta(days=19)).isoformat(),
            "item_category": "shoes",
            "item_description": "جوتي أديداس ألترابوست أزرق",
            "issue_type": "damage",
            "fault_source": "our_fault",
            "status": "under_repair",
            "resolution_type": "none",
            "cost_bhd": 0.0,
            "is_angry": 1,
            "needs_followup": 1,
            "followup_note": "متابعة محل التصليح لتسليم الحذاء قبل انتهاء مهلة 21 يوم",
            "before_image": "uploads/samples/adidas_before.png",
            "after_image": "uploads/samples/adidas_after.png",
            "comments": "انشق الشبك الجانبي وقت الغسيل، وديناه محل التصليح - Sent to shoe repair shop.",
            "is_sample": 1,
        },
        {
            "case_number": "CASE-003",
            "order_number": "ORD-8912",
            "customer_name": "خالد المحمود",
            "customer_phone": "36778899",
            "complaint_date": (today - timedelta(days=8)).isoformat(),
            "item_category": "shoes",
            "item_description": "جوتي قوتشي جلد بني (Gucci)",
            "issue_type": "damage",
            "fault_source": "our_fault",
            "status": "awaiting_compensation",
            "resolution_type": "none",
            "cost_bhd": 0.0,
            "is_angry": 1,
            "needs_followup": 1,
            "followup_note": "بانتظار موافقة الإدارة على التعويض",
            "before_image": "uploads/samples/gucci_before.png",
            "after_image": "uploads/samples/gucci_after.png",
            "comments": "تغير لون الجلد وما يتصلح. الزبون طالب تعويض - Unrepairable leather color fade.",
            "is_sample": 1,
        },
        {
            "case_number": "CASE-004",
            "order_number": "ORD-8705",
            "customer_name": "محمد السبيعي",
            "customer_phone": "39001122",
            "complaint_date": (today - timedelta(days=23)).isoformat(),
            "item_category": "shoes",
            "item_description": "جوتي نيو بالانس رمادي (New Balance)",
            "issue_type": "loss",
            "fault_source": "our_fault",
            "status": "pending",
            "resolution_type": "none",
            "cost_bhd": 0.0,
            "is_angry": 1,
            "needs_followup": 1,
            "followup_note": "طاف الموعد! نتصل بالفرع والزبون فوراً عشان نحسم التعويض",
            "before_image": "",
            "after_image": "",
            "comments": "حالة فقدان - الجوتي ما حصلوه في الفرع عقب التوصيل. Overdue SLA!",
            "is_sample": 1,
        },
        {
            "case_number": "CASE-005",
            "order_number": "ORD-8820",
            "customer_name": "نورة الخليفة",
            "customer_phone": "33889900",
            "complaint_date": (today - timedelta(days=12)).isoformat(),
            "closed_date": (today - timedelta(days=6)).isoformat(),
            "item_category": "shoes",
            "item_description": "جوتي نايك إير فورس أبيض",
            "issue_type": "damage",
            "fault_source": "our_fault",
            "status": "closed",
            "resolution_type": "repaired",
            "cost_bhd": 4.500,
            "is_angry": 0,
            "needs_followup": 0,
            "followup_note": "",
            "before_image": "uploads/samples/nike_before.png",
            "after_image": "uploads/samples/nike_after.png",
            "comments": "تم تصليح النعل وتسليم الجوتي للزبونة ورضت عنه. Customer satisfied.",
            "is_sample": 1,
        },
        {
            "case_number": "CASE-006",
            "order_number": "ORD-8801",
            "customer_name": "سارة العلي",
            "customer_phone": "39554433",
            "complaint_date": (today - timedelta(days=15)).isoformat(),
            "closed_date": (today - timedelta(days=4)).isoformat(),
            "item_category": "clothes",
            "item_description": "عباية حرير سوداء مطرزة",
            "issue_type": "damage",
            "fault_source": "our_fault",
            "status": "closed",
            "resolution_type": "compensated",
            "cost_bhd": 18.000,
            "is_angry": 0,
            "needs_followup": 0,
            "followup_note": "",
            "before_image": "",
            "after_image": "",
            "comments": "تضرر التطريز وما تصلحت، تم تعويض الزبونة 18.000 BHD عبر BenefitPay.",
            "is_sample": 1,
        },
    ]

    for item in demo_cases:
        created = create_case(item, db_path=db_path)
        if item["case_number"] == "CASE-001":
            add_case_comment(
                created["id"],
                "استلمنا صور قبل وبعد من الفرع وجاري المقارنة.",
                author="الموظف",
                db_path=db_path,
            )
        elif item["case_number"] == "CASE-005":
            add_case_comment(
                created["id"],
                "Closed after sole repair (4.500 BHD) - تم التسليم للزبونة.",
                author="الموظف",
                db_path=db_path,
            )

    seed_reports_sample_if_empty(db_path=db_path)
    return True


# ---------------------------------------------------------------------------
# Daily Reports & Customer Follow-ups (Weekly Operations Report)
# ---------------------------------------------------------------------------
ARABIC_WEEKDAYS = ("الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")


def arabic_weekday_name(iso_date_str: str) -> str:
    dt = _parse_iso_date(iso_date_str)
    return ARABIC_WEEKDAYS[dt.weekday()]


def format_dmy(iso_date_str: str) -> str:
    dt = _parse_iso_date(iso_date_str)
    return dt.strftime("%d/%m/%Y")


def _format_daily_whatsapp_from_row(row: dict[str, Any]) -> str:
    from backend.parser import format_daily_whatsapp

    return format_daily_whatsapp(row)


def _clean_custom_fields(raw_cf: Any) -> list[dict[str, str]]:
    if isinstance(raw_cf, str):
        try:
            raw_cf = json.loads(raw_cf)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw_cf, list):
        return []
    cleaned: list[dict[str, str]] = []
    for item in raw_cf:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        value = str(item.get("value") or "").strip()
        if not label and not value:
            continue
        section = "bottom" if item.get("section") == "bottom" else "top"
        cleaned.append({"label": label, "value": value, "section": section})
    return cleaned


def get_pinned_daily_fields(db_path: Path | None = None) -> list[dict[str, str]]:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", ("pinned_daily_fields",)
        ).fetchone()
    if not row:
        return []
    try:
        raw = json.loads(row["value"])
    except (TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        section = "bottom" if item.get("section") == "bottom" else "top"
        key = (label.lower(), section)
        if key in seen:
            continue
        seen.add(key)
        out.append({"label": label, "section": section})
    return out


def save_pinned_daily_fields(
    fields: list[dict[str, Any]], db_path: Path | None = None
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in fields or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        section = "bottom" if item.get("section") == "bottom" else "top"
        key = (label.lower(), section)
        if key in seen:
            continue
        seen.add(key)
        out.append({"label": label, "section": section})
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            ("pinned_daily_fields", json.dumps(out, ensure_ascii=False)),
        )
    return out


def _clean_details(raw_det: Any) -> dict[str, Any]:
    if isinstance(raw_det, str):
        try:
            raw_det = json.loads(raw_det)
        except (TypeError, ValueError):
            raw_det = {}
    if not isinstance(raw_det, dict):
        return {"signal_details": [], "campaign_breakdown": []}
    sig = raw_det.get("signal_details")
    cb = raw_det.get("campaign_breakdown")
    return {
        "signal_details": sig if isinstance(sig, list) else [],
        "campaign_breakdown": cb if isinstance(cb, list) else [],
    }


def _enrich_daily_row(row: dict[str, Any]) -> dict[str, Any]:
    from backend.parser import format_daily_detailed_report, format_daily_whatsapp

    out = dict(row)
    out["custom_fields"] = _clean_custom_fields(out.get("custom_fields_json"))
    out["complaint_summary"] = str(out.get("complaint_summary") or "").strip()
    out["details"] = _clean_details(out.get("details_json"))
    out["weekday_ar"] = arabic_weekday_name(out["report_date"])
    out["date_dmy"] = format_dmy(out["report_date"])
    out["whatsapp_text"] = format_daily_whatsapp(out)
    out["detailed_text"] = format_daily_detailed_report(out)
    return out


def upsert_daily_report(payload: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    report_date = _parse_iso_date(payload.get("report_date"), date.today()).isoformat()

    def _to_int(val: Any) -> int:
        try:
            return max(0, int(float(val or 0)))
        except (TypeError, ValueError):
            return 0

    orders_count = _to_int(payload.get("orders_count"))
    conversations_count = _to_int(payload.get("conversations_count"))
    reservice_count = _to_int(payload.get("reservice_count"))
    refix_count = _to_int(payload.get("refix_count"))
    refix_is_old = 1 if payload.get("refix_is_old") in (1, True, "1", "true", "True") else 0
    other_complaints = _to_int(payload.get("other_complaints"))
    computed_sum = reservice_count + refix_count + other_complaints
    raw_total = payload.get("total_complaints")
    if raw_total is None or raw_total == "":
        total_complaints = computed_sum
    else:
        total_complaints = max(computed_sum, _to_int(raw_total)) if payload.get("auto_sum", True) else _to_int(raw_total)

    wipes_inquiries = _to_int(payload.get("wipes_inquiries"))
    offers_inquiries = _to_int(payload.get("offers_inquiries"))
    contact_numbers = str(payload.get("contact_numbers") or "").strip()
    notes = str(payload.get("notes") or "").strip()
    has_custom_fields = "custom_fields" in payload
    custom_fields = _clean_custom_fields(payload.get("custom_fields")) if has_custom_fields else []
    custom_fields_json = json.dumps(custom_fields, ensure_ascii=False)
    has_complaint_summary = "complaint_summary" in payload
    complaint_summary = str(payload.get("complaint_summary") or "").strip() if has_complaint_summary else ""
    has_details = "details" in payload or "details_json" in payload
    details_clean = (
        _clean_details(payload.get("details") if "details" in payload else payload.get("details_json"))
        if has_details
        else {"signal_details": [], "campaign_breakdown": []}
    )
    details_json = json.dumps(details_clean, ensure_ascii=False)
    is_sample = 1 if payload.get("is_sample") in (1, True, "1") else 0
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT id, custom_fields_json, complaint_summary, details_json FROM daily_reports WHERE report_date = ?",
            (report_date,),
        ).fetchone()
        if existing:
            cf_json_to_save = custom_fields_json if has_custom_fields else (existing["custom_fields_json"] or "[]")
            cs_to_save = complaint_summary if has_complaint_summary else (existing["complaint_summary"] or "")
            det_to_save = details_json if has_details else (existing["details_json"] or "{}")
            conn.execute(
                """
                UPDATE daily_reports SET
                    orders_count = ?, conversations_count = ?,
                    reservice_count = ?, refix_count = ?, refix_is_old = ?,
                    other_complaints = ?, total_complaints = ?,
                    wipes_inquiries = ?, offers_inquiries = ?,
                    contact_numbers = ?, notes = ?, custom_fields_json = ?,
                    complaint_summary = ?, details_json = ?,
                    is_sample = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    orders_count,
                    conversations_count,
                    reservice_count,
                    refix_count,
                    refix_is_old,
                    other_complaints,
                    total_complaints,
                    wipes_inquiries,
                    offers_inquiries,
                    contact_numbers,
                    notes,
                    cf_json_to_save,
                    cs_to_save,
                    det_to_save,
                    is_sample,
                    now_str,
                    existing["id"],
                ),
            )
            rid = existing["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO daily_reports (
                    report_date, orders_count, conversations_count,
                    reservice_count, refix_count, refix_is_old,
                    other_complaints, total_complaints,
                    wipes_inquiries, offers_inquiries,
                    contact_numbers, notes, custom_fields_json,
                    complaint_summary, details_json,
                    is_sample, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_date,
                    orders_count,
                    conversations_count,
                    reservice_count,
                    refix_count,
                    refix_is_old,
                    other_complaints,
                    total_complaints,
                    wipes_inquiries,
                    offers_inquiries,
                    contact_numbers,
                    notes,
                    custom_fields_json,
                    complaint_summary,
                    details_json,
                    is_sample,
                    now_str,
                    now_str,
                ),
            )
            rid = cur.lastrowid

        row = conn.execute("SELECT * FROM daily_reports WHERE id = ?", (rid,)).fetchone()
        return _enrich_daily_row(dict(row))


def list_daily_reports(
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 90,
    ascending: bool = False,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if date_from:
        clauses.append("report_date >= ?")
        params.append(str(date_from)[:10])
    if date_to:
        clauses.append("report_date <= ?")
        params.append(str(date_to)[:10])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order = "ASC" if ascending else "DESC"
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM daily_reports {where} ORDER BY report_date {order} LIMIT ?",
            params + [limit],
        ).fetchall()
    return [_enrich_daily_row(dict(r)) for r in rows]


def delete_daily_report(report_id: int, db_path: Path | None = None) -> bool:
    with get_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM daily_reports WHERE id = ?", (int(report_id),))
        return cur.rowcount > 0


def add_customer_followup(
    call_date: str,
    customer_phone: str,
    feedback_text: str,
    is_sample: int = 0,
    db_path: Path | None = None,
) -> dict[str, Any]:
    iso_date = _parse_iso_date(call_date, date.today()).isoformat()
    phone = str(customer_phone or "").strip()
    fb = str(feedback_text or "").strip()
    if not phone and not fb:
        raise ValueError("Phone or feedback text is required.")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO customer_followups (call_date, customer_phone, feedback_text, is_sample, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (iso_date, phone or "—", fb or "تم التواصل", 1 if is_sample else 0, now_str),
        )
        row = conn.execute("SELECT * FROM customer_followups WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def bulk_add_customer_followups(items: list[dict[str, Any]], db_path: Path | None = None) -> list[dict[str, Any]]:
    added: list[dict[str, Any]] = []
    for it in items:
        added.append(
            add_customer_followup(
                it.get("call_date") or date.today().isoformat(),
                it.get("customer_phone") or "",
                it.get("feedback_text") or "",
                is_sample=int(it.get("is_sample") or 0),
                db_path=db_path,
            )
        )
    return added


def list_customer_followups(
    date_from: str | None = None,
    date_to: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if date_from:
        clauses.append("call_date >= ?")
        params.append(str(date_from)[:10])
    if date_to:
        clauses.append("call_date <= ?")
        params.append(str(date_to)[:10])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM customer_followups {where} ORDER BY call_date ASC, id ASC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def delete_customer_followup(followup_id: int, db_path: Path | None = None) -> bool:
    with get_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM customer_followups WHERE id = ?", (int(followup_id),))
        return cur.rowcount > 0


def get_weekly_report_data(
    date_from: str,
    date_to: str,
    case_ids: list[int] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    start_iso = _parse_iso_date(date_from, date.today() - timedelta(days=7)).isoformat()
    end_iso = _parse_iso_date(date_to, date.today()).isoformat()

    daily_rows = list_daily_reports(
        date_from=start_iso, date_to=end_iso, limit=90, ascending=True, db_path=db_path
    )
    followups = list_customer_followups(date_from=start_iso, date_to=end_iso, db_path=db_path)

    total_orders = sum(r["orders_count"] for r in daily_rows)
    total_conversations = sum(r["conversations_count"] for r in daily_rows)
    total_reservice = sum(r["reservice_count"] for r in daily_rows)
    total_refix = sum(r["refix_count"] for r in daily_rows)
    total_other = sum(r["other_complaints"] for r in daily_rows)
    total_complaints = sum(r["total_complaints"] for r in daily_rows)

    reservice_pct = round((total_reservice / total_complaints) * 100, 1) if total_complaints else 0.0
    refix_pct = round((total_refix / total_complaints) * 100, 1) if total_complaints else 0.0
    other_pct = round((total_other / total_complaints) * 100, 1) if total_complaints else 0.0

    # Pull all cases so UI can pick/document any relevant cases, plus cases in range
    all_cases_res = list_cases({"sort_by": "newest"}, db_path=db_path)
    all_cases = all_cases_res["cases"]

    range_cases = [c for c in all_cases if start_iso <= c["complaint_date"] <= end_iso]
    if case_ids is not None:
        id_set = set(int(x) for x in case_ids)
        doc_cases = [c for c in all_cases if c["id"] in id_set]
    else:
        doc_cases = [c for c in range_cases if c.get("before_image") or c.get("after_image")]
        if not doc_cases:
            doc_cases = [c for c in all_cases if c.get("before_image") or c.get("after_image")][:2]

    lost_count = sum(1 for c in range_cases if c["issue_type"] == "loss")
    refix_dates = [format_dmy(r["report_date"]) for r in daily_rows if r["refix_count"] > 0]
    all_old_refix = bool(refix_dates) and all(r["refix_is_old"] for r in daily_rows if r["refix_count"] > 0)

    default_lost_line = f"حالات الفقدان (Lost): {lost_count} حالات."
    if total_refix > 0:
        old_tag = " — حالات قديمة (Old Refix)" if all_old_refix else ""
        dates_part = f": بتواريخ ({' ، '.join(refix_dates)})" if refix_dates else ""
        default_refix_line = f"حالات الإصلاح / إعادة المعالجة (Refix): {total_refix} حالات{old_tag}{dates_part}."
    else:
        default_refix_line = "حالات الإصلاح / إعادة المعالجة (Refix): 0 حالات."

    has_daily_samples = any(r.get("is_sample") == 1 for r in daily_rows)

    return {
        "date_from": start_iso,
        "date_to": end_iso,
        "date_from_dmy": format_dmy(start_iso),
        "date_to_dmy": format_dmy(end_iso),
        "start_weekday_ar": arabic_weekday_name(start_iso),
        "end_weekday_ar": arabic_weekday_name(end_iso),
        "daily_rows": daily_rows,
        "summary": {
            "days_count": len(daily_rows),
            "total_orders": total_orders,
            "total_conversations": total_conversations,
            "total_reservice": total_reservice,
            "total_refix": total_refix,
            "total_other": total_other,
            "total_complaints": total_complaints,
            "reservice_pct": reservice_pct,
            "refix_pct": refix_pct,
            "other_pct": other_pct,
            "lost_count": lost_count,
        },
        "default_lost_line": default_lost_line,
        "default_refix_line": default_refix_line,
        "doc_cases": doc_cases,
        "all_cases": all_cases,
        "followups": followups,
        "has_samples": has_daily_samples or all_cases_res["has_samples"],
    }


def seed_reports_sample_if_empty(db_path: Path | None = None) -> bool:
    init_db(db_path)
    seeded = False
    with get_connection(db_path) as conn:
        daily_cnt = conn.execute("SELECT COUNT(*) FROM daily_reports").fetchone()[0]
        fup_cnt = conn.execute("SELECT COUNT(*) FROM customer_followups").fetchone()[0]

    if daily_cnt == 0:
        sample_days = [
            {
                "report_date": "2026-12-07",
                "orders_count": 35,
                "conversations_count": 80,
                "reservice_count": 0,
                "refix_count": 1,
                "refix_is_old": 1,
                "other_complaints": 0,
                "total_complaints": 1,
                "wipes_inquiries": 0,
                "offers_inquiries": 1,
                "contact_numbers": "",
                "is_sample": 1,
            },
            {
                "report_date": "2026-12-08",
                "orders_count": 35,
                "conversations_count": 265,
                "reservice_count": 0,
                "refix_count": 0,
                "refix_is_old": 0,
                "other_complaints": 0,
                "total_complaints": 0,
                "wipes_inquiries": 1,
                "offers_inquiries": 0,
                "contact_numbers": "",
                "is_sample": 1,
            },
            {
                "report_date": "2026-12-09",
                "orders_count": 36,
                "conversations_count": 270,
                "reservice_count": 1,
                "refix_count": 1,
                "refix_is_old": 1,
                "other_complaints": 0,
                "total_complaints": 2,
                "wipes_inquiries": 1,
                "offers_inquiries": 1,
                "contact_numbers": "33933782",
                "is_sample": 1,
            },
            {
                "report_date": "2026-12-10",
                "orders_count": 31,
                "conversations_count": 208,
                "reservice_count": 2,
                "refix_count": 0,
                "refix_is_old": 0,
                "other_complaints": 0,
                "total_complaints": 2,
                "wipes_inquiries": 0,
                "offers_inquiries": 2,
                "contact_numbers": "",
                "is_sample": 1,
            },
            {
                "report_date": "2026-12-12",
                "orders_count": 49,
                "conversations_count": 270,
                "reservice_count": 2,
                "refix_count": 0,
                "refix_is_old": 0,
                "other_complaints": 0,
                "total_complaints": 2,
                "wipes_inquiries": 2,
                "offers_inquiries": 1,
                "contact_numbers": "",
                "is_sample": 1,
            },
            {
                "report_date": "2026-12-13",
                "orders_count": 36,
                "conversations_count": 277,
                "reservice_count": 1,
                "refix_count": 0,
                "refix_is_old": 0,
                "other_complaints": 0,
                "total_complaints": 1,
                "wipes_inquiries": 1,
                "offers_inquiries": 0,
                "contact_numbers": "",
                "is_sample": 1,
            },
            {
                "report_date": "2026-12-14",
                "orders_count": 36,
                "conversations_count": 275,
                "reservice_count": 1,
                "refix_count": 0,
                "refix_is_old": 0,
                "other_complaints": 0,
                "total_complaints": 1,
                "wipes_inquiries": 1,
                "offers_inquiries": 1,
                "contact_numbers": "",
                "is_sample": 1,
            },
        ]
        for day in sample_days:
            upsert_daily_report(day, db_path=db_path)
        seeded = True

    if fup_cnt == 0:
        sample_fups = [
            ("2026-12-08", "+97339626226", "صك الخط"),
            ("2026-12-08", "+97333234132", "لم يرد"),
            ("2026-12-09", "+97333376478", "the service is very good"),
            ("2026-12-09", "33434334", "الأمور طيبة من ناحية الخدمة بس الأسعار مرتفعة عن الباقي"),
            ("2026-12-10", "+97335011417", "ما يحتاج للشيخ الخدمة نار على علم وخليت كل الأهل يحولون عندكم وحبيت غسيل الجواتي وتغسيل سجادة الصلاة ببلاش"),
            ("2026-12-10", "39412434", "الخدمة ممتازة"),
            ("2026-12-12", "+97337777916", "الخدمة ممتازة وفي ملاحظة عن الصوف البناطيل الشينو تصغر المفروض يقرون الإنستركشنز"),
            ("2026-12-12", "97333999391", "الخدمة عال العال"),
            ("2026-12-13", "+97333350750", "الخدمة ممتازة والأسعار مرتفعة"),
            ("2026-12-14", "97336666068", "خدمة ممتازة وأنا من سكان الرفاع وأجيكم البحير، والـ packaging ممتاز وريحة الملابس ممتازة"),
        ]
        for d, ph, fb in sample_fups:
            add_customer_followup(d, ph, fb, is_sample=1, db_path=db_path)
        seeded = True

    return seeded
