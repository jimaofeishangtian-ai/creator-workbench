from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .providers import SHANGHAI, TaskError
from .task_context import check_cancelled


DIRECTORY = "ai-hotspots"
MONITOR = Path(__file__).resolve().parents[2] / "ai-monitor"
PYTHON = MONITOR.parent / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
STATUSES = {"ok", "partial", "stale", "unavailable"}


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def safe_link(value):
    if not isinstance(value, str) or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        link = urlsplit(value)
        if link.scheme in {"http", "https"} and link.hostname and link.username is None:
            return value
    except ValueError:
        pass
    return None


def parse_report(raw, day):
    try:
        value = json.loads(raw)
        if (
            not isinstance(value, dict) or value.get("schema_version") != 1
            or value.get("date") != day or value.get("status") not in STATUSES
            or not isinstance(value.get("items"), list)
            or not timestamp(value.get("window_start")) or not timestamp(value.get("window_end"))
        ):
            return None
        for item in value["items"]:
            if not isinstance(item, dict) or any(
                not isinstance(item.get(field), str)
                for field in ("id", "title", "summary", "creator_reason", "source")
            ):
                return None
            for name in ("url", "source_url"):
                item[name] = safe_link(item.get(name))
            for name in ("published_at", "first_seen_at", "effective_at"):
                if not timestamp(item.get(name)):
                    item[name] = None
        counts = value.get("source_counts")
        value["source_counts"] = {
            key: count for key, count in counts.items() if type(count) is int and count >= 0
        } if isinstance(counts, dict) else {}
        for name in ("failed_sources", "aihot_subqueries_failed"):
            names = value.get(name)
            value[name] = [entry for entry in names if isinstance(entry, str)] if isinstance(names, list) else []
        if not timestamp(value.get("latest_scan_at")):
            value["latest_scan_at"] = None
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None


def reports(root):
    for path in sorted((root / DIRECTORY).glob("*.json"), reverse=True):
        if not DATE.fullmatch(path.stem):
            continue
        try:
            yield path.stem, parse_report(path.read_bytes(), path.stem)
        except OSError:
            yield path.stem, None


def latest_scan(root):
    database = root / "ai-monitor" / "collector.sqlite3"
    if not database.is_file():
        return None
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as connection:
            row = connection.execute("SELECT started_at, summary_json FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
        if row and timestamp(row[0]):
            scan = json.loads(row[1])
            return {"at": row[0], "failed_sources": sorted(scan.get("source_errors", {}))}
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return None


def feed(root, day=None):
    if day is not None and not DATE.fullmatch(day):
        raise TaskError("invalid_input", "日报日期格式应为 YYYY-MM-DD")
    entries = dict(reports(root))
    all_days = list(entries)
    latest_day = all_days[0] if all_days else None
    selected = day or latest_day
    digest = entries.get(selected)
    fallback = None
    if day is None and selected and (not digest or digest["status"] in {"unavailable", "stale"}):
        fallback = next((date for date, report in entries.items()
                         if date < selected and report and report["status"] in {"ok", "partial"}), None)
    outdated = bool(
        digest and selected == latest_day
        and datetime.now(SHANGHAI) >= timestamp(digest["window_end"]) + timedelta(hours=26)
    )
    return {
        "dates": all_days,
        "date": selected,
        "latest_date": latest_day,
        "latest_scan": latest_scan(root) if day is None else None,
        "status": digest["status"] if digest else (
            "not_run" if selected is None else "damaged" if selected in entries else "missing"
        ),
        "outdated": outdated,
        "fallback_date": fallback,
        "digest": digest,
    }


def backup_reports(root, db):
    snapshots = [(day, json.dumps(report, ensure_ascii=False))
                 for day, report in reports(root) if report]
    if snapshots:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS ai_hotspot_daily_backup (date TEXT PRIMARY KEY, report TEXT NOT NULL)")
            db.execute("DELETE FROM ai_hotspot_daily_backup")
            db.executemany("INSERT INTO ai_hotspot_daily_backup VALUES (?,?)", snapshots)


def restore_reports(root, db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_hotspot_daily_backup'").fetchone():
        return
    existing = dict(reports(root))
    folder = root / DIRECTORY
    for day, raw in db.execute("SELECT date,report FROM ai_hotspot_daily_backup"):
        if not DATE.fullmatch(day) or not (report := parse_report(raw, day)):
            continue
        if existing.get(day) and timestamp(existing[day]["window_end"]) >= timestamp(report["window_end"]):
            continue
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=folder, delete=False) as temp:
            pending = Path(temp.name)
            temp.write(raw.encode("utf-8"))
        try:
            pending.replace(folder / f"{day}.json")
        finally:
            pending.unlink(missing_ok=True)


def scan_slot(current):
    current = current.astimezone(SHANGHAI)
    slot = current.replace(hour=current.hour // 4 * 4, minute=10, second=0, microsecond=0)
    return slot - timedelta(hours=4) if current < slot else slot


def run_scan(root, slot, progress):
    runner = MONITOR / "workbench_run.py"
    if not PYTHON.is_file() or not runner.is_file() or not timestamp(slot):
        raise TaskError("configuration_required", "每日 AI 热点采集环境未就绪")
    progress(10, "正在采集 AI HOT、GitHub 和 RSS")
    with subprocess.Popen(
        [str(PYTHON), "-X", "utf8", str(runner), str(root), slot],
        cwd=MONITOR, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as process:
        try:
            for _ in range(300):
                check_cancelled()
                try:
                    output, _ = process.communicate(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise TaskError("collector_timeout", "AI 热点采集超时，请查看采集日志")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    if process.returncode:
        raise TaskError("collector_failed", "AI 热点采集异常，请查看采集日志")
    return json.loads(output)
