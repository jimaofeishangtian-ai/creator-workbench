"""One workbench scan, with morning digest publication after the scan commits."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from config import Settings
from main import AIMonitorApplication
from workbench_digest import SHANGHAI, build_digest, write_digest


@contextmanager
def collector_lock(path):
    with path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


async def collect(settings):
    app = AIMonitorApplication(settings)
    try:
        await app.initialize()
        return await app.run_scan()
    finally:
        await app.close()


def recorded_scan(path, slot):
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            tables = connection.execute("SELECT 1 FROM sqlite_master WHERE name='scan_runs'").fetchone()
            if tables:
                row = connection.execute(
                    "SELECT summary_json FROM scan_runs WHERE julianday(started_at)>=julianday(?) "
                    "ORDER BY julianday(started_at) DESC, id DESC LIMIT 1", (slot.isoformat(),),
                ).fetchone()
                if row:
                    return json.loads(row[0])
    return None


def publish_due(folder, now):
    morning = now.replace(hour=8, minute=10, second=0, microsecond=0)
    if now < morning:
        return False
    try:
        report = json.loads((folder / f"{now:%Y-%m-%d}.json").read_text(encoding="utf-8"))
        return datetime.fromisoformat(report["window_end"]) < morning
    except (OSError, KeyError, ValueError, TypeError):
        return True


def main(root, slot):
    logs = root / "ai-monitor"
    logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[RotatingFileHandler(logs / "collector.log", maxBytes=2_000_000,
                                                      backupCount=3, encoding="utf-8")])
    settings = replace(
        Settings.from_env(), timezone_name="Asia/Shanghai", database_path=logs / "collector.sqlite3",
        retention_days=30, dry_run=True, x_enabled=False, translation_enabled=False,
        translation_cache_path=logs / "translation-cache.sqlite3",
        notifications_enabled=False, feishu_webhook_url="", feishu_webhook_secret="",
        openclaw_target="",
    )
    with collector_lock(logs / "collector.lock"):
        scan = recorded_scan(settings.database_path, slot) or asyncio.run(collect(settings))
        finished = datetime.now(SHANGHAI)
        folder = root / "ai-hotspots"
        result = {"failed_sources": sorted(scan.get("source_errors", {})), "collected": scan["collected"]}
        if publish_due(folder, finished):
            digest = build_digest(settings.database_path, finished, min_score=settings.score_threshold,
                                  limit=settings.daily_report_limit)
            write_digest(folder, digest)
            result.update(date=digest["date"], items=len(digest["items"]), status=digest["status"])
        return result


if __name__ == "__main__":
    try:
        print(json.dumps(main(Path(sys.argv[1]), datetime.fromisoformat(sys.argv[2]))))
    except Exception:
        logging.exception("工作台 AI 热点任务失败")
        raise SystemExit(1)
