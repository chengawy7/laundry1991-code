"""Local HTTP server for the Bahraini Laundry Operations Hub (Task 1: Damage & Loss)."""
from __future__ import annotations

import argparse
import base64
import hmac
import io
import json
import mimetypes
import os
import shutil
import socket
import threading
import uuid
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image, ImageOps

from backend.db import (
    BASE_DIR,
    DATA_DIR,
    DEFAULT_DB_PATH,
    INBOX_DIR,
    UPLOADS_DIR,
    add_case_comment,
    add_customer_followup,
    bulk_add_customer_followups,
    clear_sample_data,
    create_case,
    delete_case,
    delete_customer_followup,
    delete_daily_report,
    ensure_dirs,
    get_case,
    get_case_comments,
    get_pinned_daily_fields,
    get_weekly_report_data,
    init_db,
    list_cases,
    list_customer_followups,
    list_daily_reports,
    save_pinned_daily_fields,
    seed_reports_sample_if_empty,
    seed_sample_data_if_empty,
    update_case,
    upsert_daily_report,
)
from backend.exporter import (
    generate_excel_bytes,
    generate_pdf_bytes,
    generate_single_case_pdf_bytes,
    generate_weekly_report_excel_bytes,
    generate_weekly_report_pdf_bytes,
)
from backend.attribution import extract_phones_from_text, match_campaign_orders
from backend.erp_sync import (
    DEFAULT_SYNC_FILE,
    get_sync_status,
    run_local_sync,
    save_erp_snapshot,
)
from backend.parser import (
    parse_bulk_followups,
    parse_daily_report_text,
    parse_random_complaint,
)

STATIC_DIR = BASE_DIR / "static"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def _resolve_dashboard_password(explicit: str = "") -> str:
    if explicit:
        return explicit.strip()
    env_pw = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    cfg_path = DATA_DIR / "telegram_config.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and cfg.get("dashboard_password"):
                return str(cfg["dashboard_password"]).strip()
        except (OSError, ValueError):
            pass
    return ""


class LaundryHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db_path: Path | None = None,
        uploads_dir: Path | None = None,
        inbox_dir: Path | None = None,
        sync_file: Path | None = None,
        dashboard_password: str | None = None,
    ) -> None:
        self.db_path = db_path or DEFAULT_DB_PATH
        self.uploads_dir = uploads_dir or UPLOADS_DIR
        self.inbox_dir = inbox_dir or INBOX_DIR
        self.sync_file = sync_file or DEFAULT_SYNC_FILE
        self.dashboard_password = (
            dashboard_password.strip()
            if dashboard_password is not None
            else _resolve_dashboard_password()
        )
        super().__init__(server_address, LaundryRequestHandler)


def _extract_filters(query: dict[str, list[str]]) -> dict[str, Any]:
    def g(key: str, default: str = "") -> str:
        vals = query.get(key)
        return vals[0] if vals else default

    return {
        "search": g("search"),
        "date_field": g("date_field", "complaint_date"),
        "date_mode": g("date_mode", "all"),
        "month": g("month"),
        "date_from": g("date_from"),
        "date_to": g("date_to"),
        "statuses": g("statuses", "all"),
        "issue_type": g("issue_type", "all"),
        "item_category": g("item_category", "all"),
        "alert_filter": g("alert_filter", "all"),
        "angry_only": g("angry_only", "0"),
        "sla_urgent_only": g("sla_urgent_only", "0"),
        "sort_by": g("sort_by", "sla_urgency"),
    }


def _save_image_bytes(raw_bytes: bytes, uploads_dir: Path, original_name: str = "image.png") -> str:
    uploads_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if max(img.size) > 1800:
            img.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        ext = Path(original_name).suffix.lower()
        if ext in (".jpg", ".jpeg"):
            out_ext = ".jpg"
            img = img.convert("RGB")
            fmt = "JPEG"
            save_kwargs = {"quality": 88, "optimize": True}
        else:
            out_ext = ".png"
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            fmt = "PNG"
            save_kwargs = {"optimize": True}

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"img_{stamp}_{uuid.uuid4().hex[:8]}{out_ext}"
        dest = uploads_dir / fname
        img.save(dest, format=fmt, **save_kwargs)
        return f"uploads/{fname}"


def import_inbox_folder(db_path: Path, uploads_dir: Path, inbox_dir: Path) -> list[dict[str, Any]]:
    inbox_dir.mkdir(parents=True, exist_ok=True)
    processed_dir = inbox_dir / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)

    imported: list[dict[str, Any]] = []
    txt_files = sorted(p for p in inbox_dir.iterdir() if p.is_file() and p.suffix.lower() == ".txt")

    for txt_path in txt_files:
        raw_text = txt_path.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw_text:
            continue
        parsed = parse_random_complaint(raw_text)
        stem = txt_path.stem

        # Look for optional matching <stem>_before.* and <stem>_after.*
        for side, field in (("before", "before_image"), ("after", "after_image")):
            for candidate in inbox_dir.iterdir():
                if (
                    candidate.is_file()
                    and candidate.suffix.lower() in IMAGE_EXTS
                    and candidate.stem.lower() == f"{stem}_{side}".lower()
                ):
                    saved_rel = _save_image_bytes(candidate.read_bytes(), uploads_dir, candidate.name)
                    parsed[field] = saved_rel
                    shutil.move(str(candidate), str(processed_dir / candidate.name))
                    break

        created = create_case(parsed, db_path=db_path)
        imported.append(created)
        shutil.move(str(txt_path), str(processed_dir / txt_path.name))

    return imported


class LaundryRequestHandler(BaseHTTPRequestHandler):
    server: LaundryHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console output clean
        pass

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        download_filename: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if download_filename:
            self.send_header("Content-Disposition", f'attachment; filename="{download_filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file_under(self, root: Path, rel_path: str) -> None:
        clean = unquote(rel_path).lstrip("/\\")
        target = (root / clean).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            self._send_json({"error": "Forbidden path"}, status=HTTPStatus.FORBIDDEN)
            return
        if not target.exists() or not target.is_file():
            self._send_json({"error": "File not found"}, status=HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        self._send_bytes(target.read_bytes(), ctype)

    def _check_auth(self) -> bool:
        parsed_path = urlparse(self.path).path
        if parsed_path == "/healthz":
            return True
        expected = getattr(self.server, "dashboard_password", "") or ""
        if not expected:
            return True
        auth_hdr = self.headers.get("Authorization") or ""
        if auth_hdr.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8", errors="ignore")
                if ":" in decoded:
                    user, pw = decoded.split(":", 1)
                    if user.strip() and hmac.compare_digest(pw, expected):
                        return True
            except Exception:
                pass
        body = json.dumps({"error": "Authentication required"}, ensure_ascii=False).encode("utf-8")
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="1991 Laundry Hub"')
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def do_GET(self) -> None:
        if not self._check_auth():
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        query = parse_qs(parsed_url.query)

        try:
            if path == "/healthz":
                self._send_json({"ok": True})
                return
            if path in ("/", "/index.html"):
                self._serve_file_under(STATIC_DIR, "index.html")
                return
            if path.startswith("/static/"):
                self._serve_file_under(STATIC_DIR, path[len("/static/"):])
                return
            if path.startswith("/uploads/"):
                self._serve_file_under(self.server.uploads_dir, path[len("/uploads/"):])
                return

            if path == "/api/cases":
                filters = _extract_filters(query)
                result = list_cases(filters, db_path=self.server.db_path)
                self._send_json(result)
                return

            if path == "/api/sync/status":
                status = get_sync_status(
                    db_path=self.server.db_path,
                    inbox_dir=self.server.inbox_dir,
                    sync_file=self.server.sync_file,
                )
                self._send_json(status)
                return

            if path == "/api/daily":
                date_from = query.get("date_from", [""])[0] or None
                date_to = query.get("date_to", [""])[0] or None
                reports = list_daily_reports(date_from=date_from, date_to=date_to, db_path=self.server.db_path)
                pinned = get_pinned_daily_fields(db_path=self.server.db_path)
                self._send_json({"reports": reports, "pinned_fields": pinned})
                return

            if path == "/api/followups":
                date_from = query.get("date_from", [""])[0] or None
                date_to = query.get("date_to", [""])[0] or None
                followups = list_customer_followups(date_from=date_from, date_to=date_to, db_path=self.server.db_path)
                self._send_json({"followups": followups})
                return

            if path == "/api/weekly":
                date_from = query.get("date_from", [""])[0]
                date_to = query.get("date_to", [""])[0]
                case_ids_raw = query.get("case_ids", [""])[0].strip()
                case_ids = [int(x) for x in case_ids_raw.split(",") if x.strip().isdigit()] if case_ids_raw else None
                data = get_weekly_report_data(date_from, date_to, case_ids=case_ids, db_path=self.server.db_path)
                self._send_json(data)
                return

            if path == "/api/weekly/export/pdf":
                date_from = query.get("date_from", [""])[0]
                date_to = query.get("date_to", [""])[0]
                prepared_by = query.get("prepared_by", ["حازم"])[0]
                lost_line = query.get("lost_line", [""])[0]
                refix_line = query.get("refix_line", [""])[0]
                case_ids_raw = query.get("case_ids", [""])[0].strip()
                case_ids = [int(x) for x in case_ids_raw.split(",") if x.strip().isdigit()] if case_ids_raw else None
                weekly_data = get_weekly_report_data(date_from, date_to, case_ids=case_ids, db_path=self.server.db_path)
                pdf = generate_weekly_report_pdf_bytes(
                    weekly_data,
                    prepared_by=prepared_by,
                    custom_lost_line=lost_line,
                    custom_refix_line=refix_line,
                    uploads_dir=self.server.uploads_dir,
                )
                stamp = datetime.now().strftime("%Y%m%d_%H%M")
                self._send_bytes(pdf, "application/pdf", download_filename=f"1991_weekly_report_{stamp}.pdf")
                return

            if path == "/api/weekly/export/excel":
                date_from = query.get("date_from", [""])[0]
                date_to = query.get("date_to", [""])[0]
                prepared_by = query.get("prepared_by", ["حازم"])[0]
                case_ids_raw = query.get("case_ids", [""])[0].strip()
                case_ids = [int(x) for x in case_ids_raw.split(",") if x.strip().isdigit()] if case_ids_raw else None
                weekly_data = get_weekly_report_data(date_from, date_to, case_ids=case_ids, db_path=self.server.db_path)
                xlsx = generate_weekly_report_excel_bytes(weekly_data, prepared_by=prepared_by)
                stamp = datetime.now().strftime("%Y%m%d_%H%M")
                self._send_bytes(
                    xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    download_filename=f"1991_weekly_report_{stamp}.xlsx",
                )
                return

            if path == "/api/export/excel":
                filters = _extract_filters(query)
                result = list_cases(filters, db_path=self.server.db_path)
                include_kpis = query.get("include_kpis", ["1"])[0] != "0"
                include_comments = query.get("include_comments", ["1"])[0] != "0"
                title = query.get("title", ["1991 Laundry — Damage & Loss Report"])[0]
                xlsx = generate_excel_bytes(
                    result["cases"],
                    result["kpis"],
                    result["filter_summary"],
                    report_title=title,
                    include_kpis=include_kpis,
                    include_comments=include_comments,
                )
                stamp = datetime.now().strftime("%Y%m%d_%H%M")
                self._send_bytes(
                    xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    download_filename=f"laundry_damage_loss_{stamp}.xlsx",
                )
                return

            if path == "/api/export/pdf":
                filters = _extract_filters(query)
                result = list_cases(filters, db_path=self.server.db_path)
                include_kpis = query.get("include_kpis", ["1"])[0] != "0"
                include_comments = query.get("include_comments", ["1"])[0] != "0"
                include_photos = query.get("include_photos", ["0"])[0] == "1"
                title = query.get("title", ["1991 Laundry — Damage & Loss Report"])[0]
                pdf = generate_pdf_bytes(
                    result["cases"],
                    result["kpis"],
                    result["filter_summary"],
                    report_title=title,
                    include_kpis=include_kpis,
                    include_comments=include_comments,
                    include_photos=include_photos,
                    uploads_dir=self.server.uploads_dir,
                )
                stamp = datetime.now().strftime("%Y%m%d_%H%M")
                self._send_bytes(
                    pdf,
                    "application/pdf",
                    download_filename=f"laundry_damage_loss_{stamp}.pdf",
                )
                return

            # /api/cases/<id>/pdf or /api/cases/<id>
            if path.startswith("/api/cases/"):
                parts = [p for p in path[len("/api/cases/"):].split("/") if p]
                if len(parts) == 2 and parts[1] == "pdf":
                    case = get_case(parts[0], db_path=self.server.db_path)
                    if not case:
                        self._send_json({"error": "Case not found"}, status=HTTPStatus.NOT_FOUND)
                        return
                    comments_list = get_case_comments(case["id"], db_path=self.server.db_path)
                    pdf = generate_single_case_pdf_bytes(
                        case, comments_list, uploads_dir=self.server.uploads_dir
                    )
                    self._send_bytes(
                        pdf,
                        "application/pdf",
                        download_filename=f"{case['case_number']}.pdf",
                    )
                    return

                if len(parts) == 1:
                    case = get_case(parts[0], db_path=self.server.db_path)
                    if not case:
                        self._send_json({"error": "Case not found"}, status=HTTPStatus.NOT_FOUND)
                        return
                    comments_list = get_case_comments(case["id"], db_path=self.server.db_path)
                    self._send_json({"case": case, "comments_history": comments_list})
                    return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        query = parse_qs(parsed_url.query)

        try:
            if path == "/api/upload":
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 25 * 1024 * 1024:
                    self._send_json({"error": "Invalid upload size"}, status=HTTPStatus.BAD_REQUEST)
                    return
                raw_bytes = self.rfile.read(length)
                fname = unquote(
                    self.headers.get("X-Filename")
                    or (query.get("filename", ["upload.png"])[0])
                )
                saved_rel = _save_image_bytes(raw_bytes, self.server.uploads_dir, fname)
                self._send_json({"path": saved_rel}, status=HTTPStatus.CREATED)
                return

            if path == "/api/parse":
                body = self._read_json_body()
                parsed = parse_random_complaint(body.get("raw_text", ""))
                self._send_json({"parsed": parsed})
                return

            if path == "/api/daily/parse":
                body = self._read_json_body()
                parsed = parse_daily_report_text(body.get("raw_text", ""))
                if body.get("report_date"):
                    parsed["report_date"] = body["report_date"]
                self._send_json({"parsed": parsed})
                return

            if path == "/api/daily/match-offers":
                body = self._read_json_body()
                camp_phones = extract_phones_from_text(body.get("campaign_text", ""))
                ord_phones = extract_phones_from_text(body.get("orders_text", ""))
                result = match_campaign_orders(camp_phones, ord_phones)
                self._send_json(result)
                return

            if path == "/api/daily/auto-extract":
                body = self._read_json_body()
                target_date = (body.get("target_date") or datetime.now().strftime("%Y-%m-%d")).strip()[:10]
                campaign_tag = (body.get("campaign_tag") or "").strip() or None
                from backend.playwright_sync import pull_daily_report_signals

                sig = pull_daily_report_signals(
                    target_date=target_date, campaign_tag=campaign_tag, headless=True
                )
                if not sig.get("connected"):
                    self._send_json(
                        {
                            "ok": False,
                            "error": sig.get("error")
                            or "Sessions expired (WhatsApp / DMS). Click Login Browser once with Remember Me checked.",
                            "signals": sig,
                        },
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return

                existing_rows = list_daily_reports(
                    date_from=target_date, date_to=target_date, limit=1, db_path=self.server.db_path
                )
                base_payload = dict(existing_rows[0]) if existing_rows else {"report_date": target_date}
                match_res = sig.get("match") or {}
                if sig.get("orders_count") is not None:
                    base_payload["orders_count"] = sig["orders_count"]
                if sig.get("conversations_count") is not None:
                    base_payload["conversations_count"] = sig["conversations_count"]
                base_payload["wipes_inquiries"] = sig.get("wipes_inquiries", 0)
                base_payload["reservice_count"] = sig.get("reservice_count", 0)
                base_payload["refix_count"] = sig.get("refix_count", 0)
                base_payload["other_complaints"] = sig.get("other_complaints", 0)
                base_payload["complaint_summary"] = sig.get("complaint_summary", "")
                base_payload["offers_inquiries"] = match_res.get("offers_count", 0)
                base_payload["contact_numbers"] = match_res.get("numbers_text", "")
                base_payload["details"] = {
                    "signal_details": sig.get("signal_details") or [],
                    "campaign_breakdown": match_res.get("campaign_breakdown") or [],
                }
                base_payload["is_sample"] = 0
                saved = upsert_daily_report(base_payload, db_path=self.server.db_path)
                self._send_json({"ok": True, "report": saved, "signals": sig})
                return

            if path == "/api/daily/pinned-fields":
                body = self._read_json_body()
                saved = save_pinned_daily_fields(
                    body.get("pinned_fields") or [], db_path=self.server.db_path
                )
                self._send_json({"pinned_fields": saved})
                return

            if path == "/api/daily":
                body = self._read_json_body()
                raw_text = (body.get("raw_text") or "").strip()
                payload: dict[str, Any] = {}
                if raw_text and not body.get("skip_auto_parse"):
                    payload.update(parse_daily_report_text(raw_text))
                for k, v in body.items():
                    if k in ("raw_text", "skip_auto_parse"):
                        continue
                    if v is not None and (v != "" or k not in payload):
                        payload[k] = v
                saved = upsert_daily_report(payload, db_path=self.server.db_path)
                self._send_json({"report": saved}, status=HTTPStatus.CREATED)
                return

            if path == "/api/followups":
                body = self._read_json_body()
                added = add_customer_followup(
                    body.get("call_date") or datetime.now().strftime("%Y-%m-%d"),
                    body.get("customer_phone") or "",
                    body.get("feedback_text") or "",
                    db_path=self.server.db_path,
                )
                self._send_json({"followup": added}, status=HTTPStatus.CREATED)
                return

            if path == "/api/followups/bulk":
                body = self._read_json_body()
                call_date = body.get("call_date") or datetime.now().strftime("%Y-%m-%d")
                items = parse_bulk_followups(body.get("raw_text", ""), call_date)
                added = bulk_add_customer_followups(items, db_path=self.server.db_path)
                self._send_json({"added_count": len(added), "followups": added}, status=HTTPStatus.CREATED)
                return

            if path == "/api/cases":
                body = self._read_json_body()
                raw_text = (body.get("raw_text") or "").strip()
                payload: dict[str, Any] = {}
                if raw_text and not body.get("skip_auto_parse"):
                    payload.update(parse_random_complaint(raw_text))
                # Merge explicit non-empty fields over parsed defaults
                for k, v in body.items():
                    if k in ("raw_text", "skip_auto_parse"):
                        continue
                    if v is not None and (v != "" or k not in payload):
                        payload[k] = v
                if raw_text:
                    payload["raw_input"] = raw_text
                    if not payload.get("comments"):
                        payload["comments"] = raw_text
                created = create_case(payload, db_path=self.server.db_path)
                self._send_json({"case": created}, status=HTTPStatus.CREATED)
                return

            if path == "/api/inbox/import":
                imported = import_inbox_folder(
                    self.server.db_path,
                    self.server.uploads_dir,
                    self.server.inbox_dir,
                )
                self._send_json({"imported_count": len(imported), "cases": imported})
                return

            if path == "/api/sync/run":
                is_default_store = self.server.sync_file == DEFAULT_SYNC_FILE
                body = self._read_json_body()
                target_date = (body.get("target_date") or query.get("target_date", [""])[0] or "").strip() or None
                result = run_local_sync(
                    import_inbox_folder,
                    db_path=self.server.db_path,
                    uploads_dir=self.server.uploads_dir,
                    inbox_dir=self.server.inbox_dir,
                    sync_file=self.server.sync_file,
                    pull_erp=is_default_store,
                    target_date=target_date,
                )
                self._send_json(result)
                return

            if path == "/api/sync/open-login":
                from backend.playwright_sync import is_playwright_installed, open_login_browser

                if not is_playwright_installed():
                    self._send_json(
                        {"error": "Playwright is not installed yet."},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                threading.Thread(target=open_login_browser, daemon=True).start()
                self._send_json({"ok": True, "message": "Opening Chromium login browser..."})
                return

            if path == "/api/sync/snapshot":
                body = self._read_json_body()
                snap = save_erp_snapshot(body, sync_file=self.server.sync_file)
                self._send_json({"snapshot": snap})
                return

            if path == "/api/samples/clear":
                deleted = clear_sample_data(db_path=self.server.db_path)
                self._send_json({"deleted": deleted})
                return

            if path.startswith("/api/cases/"):
                parts = [p for p in path[len("/api/cases/"):].split("/") if p]
                if len(parts) == 2 and parts[1] == "comments":
                    case = get_case(parts[0], db_path=self.server.db_path)
                    if not case:
                        self._send_json({"error": "Case not found"}, status=HTTPStatus.NOT_FOUND)
                        return
                    body = self._read_json_body()
                    comment = add_case_comment(
                        case["id"],
                        body.get("note", ""),
                        author=body.get("author", "الموظف"),
                        db_path=self.server.db_path,
                    )
                    history = get_case_comments(case["id"], db_path=self.server.db_path)
                    self._send_json(
                        {"comment": comment, "comments_history": history},
                        status=HTTPStatus.CREATED,
                    )
                    return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def do_PATCH(self) -> None:
        if not self._check_auth():
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        try:
            if path.startswith("/api/cases/"):
                case_ref = path[len("/api/cases/"):].strip("/")
                body = self._read_json_body()
                updated = update_case(case_ref, body, db_path=self.server.db_path)
                if not updated:
                    self._send_json({"error": "Case not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                history = get_case_comments(updated["id"], db_path=self.server.db_path)
                self._send_json({"case": updated, "comments_history": history})
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def do_DELETE(self) -> None:
        if not self._check_auth():
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        try:
            if path.startswith("/api/cases/"):
                case_ref = path[len("/api/cases/"):].strip("/")
                ok = delete_case(case_ref, db_path=self.server.db_path)
                if not ok:
                    self._send_json({"error": "Case not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"ok": True})
                return
            if path.startswith("/api/daily/"):
                rid = int(path[len("/api/daily/"):].strip("/"))
                ok = delete_daily_report(rid, db_path=self.server.db_path)
                if not ok:
                    self._send_json({"error": "Daily report not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"ok": True})
                return
            if path.startswith("/api/followups/"):
                fid = int(path[len("/api/followups/"):].strip("/"))
                ok = delete_customer_followup(fid, db_path=self.server.db_path)
                if not ok:
                    self._send_json({"error": "Follow-up not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"ok": True})
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    inbox_dir: Path | None = None,
    sync_file: Path | None = None,
    seed: bool = True,
    dashboard_password: str | None = None,
) -> LaundryHTTPServer:
    ensure_dirs()
    init_db(db_path)
    if seed:
        seed_sample_data_if_empty(db_path)
        seed_reports_sample_if_empty(db_path)
    return LaundryHTTPServer(
        (host, port),
        db_path=db_path,
        uploads_dir=uploads_dir,
        inbox_dir=inbox_dir,
        sync_file=sync_file,
        dashboard_password=dashboard_password,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Bahraini Laundry Operations Hub Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    probe_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    try:
        with socket.create_connection((probe_host, args.port), timeout=0.5):
            print(f"Dashboard already running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return
    except OSError:
        pass

    srv = create_server(host=args.host, port=args.port, seed=True)
    print(f"Laundry Operations Hub running at {url}")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
