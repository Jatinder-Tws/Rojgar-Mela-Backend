"""One-time script to normalize legacy (pre-today) attendance & session timestamps
to realistic randomized IST class window times (stored in UTC):
  - Check-in (`started_at`, `marked_at`):
      * No late_start_reason -> random 11:30–11:35 AM IST (within 5m grace)
      * Has late_start_reason -> random 11:36–11:45 AM IST (> 5m late)
  - Check-out (`ended_at`): random 01:30–01:39 PM IST

Leaves today's (`>= today IST`) records and sessions completely untouched.

Usage:
    python scripts/fix_ist_timestamps_to_utc.py --dry-run
    python scripts/fix_ist_timestamps_to_utc.py --apply
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import os
import pkgutil
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_all_models() -> None:
    """Register all ORM tables in Base.metadata so FK resolution succeeds on commit."""
    app_dir = ROOT / "app"
    for dirpath, _, _ in os.walk(app_dir):
        if os.path.basename(dirpath) == "models":
            rel_path = os.path.relpath(dirpath, ROOT)
            pkg_name = rel_path.replace(os.sep, ".").replace("/", ".")
            for _, mod_name, _ in pkgutil.iter_modules([dirpath]):
                if not mod_name.startswith("__"):
                    importlib.import_module(f"{pkg_name}.{mod_name}")


_load_all_models()

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.modules.training_portal.models.training_portal_attendance import (  # noqa: E402
    TrainingPortalAttendanceRecord,
)
from app.modules.training_portal.models.training_portal_class_session import (  # noqa: E402
    TrainingPortalClassSession,
)

IST_OFFSET = timedelta(hours=5, minutes=30)


def _today_ist_iso() -> str:
    return (datetime.utcnow() + IST_OFFSET).date().isoformat()


def _random_utc_for_ist_window(
    date_iso: str,
    hour: int,
    min_minute: int,
    max_minute: int,
) -> datetime | None:
    """Return a naive UTC datetime for `date_iso` at `hour:(min_minute..max_minute):(0..59)` IST."""
    try:
        d = date.fromisoformat(date_iso[:10])
    except ValueError:
        return None
    minute = random.randint(min_minute, max_minute)
    second = random.randint(0, 59)
    ist_dt = datetime(d.year, d.month, d.day, hour, minute, second)
    return ist_dt - IST_OFFSET


def _session_window_pair(
    cache: dict[tuple[str, str, bool, bool], tuple[datetime, datetime]],
    session_id: str,
    date_iso: str,
    is_late_start: bool,
    is_early_end: bool = False,
) -> tuple[datetime, datetime] | None:
    key = (session_id, date_iso[:10], is_late_start, is_early_end)
    if key in cache:
        return cache[key]
    in_utc = _random_utc_for_ist_window(
        date_iso,
        hour=11,
        min_minute=36 if is_late_start else 30,
        max_minute=45 if is_late_start else 35,
    )
    if not in_utc:
        return None
    if is_early_end:
        out_utc = _random_utc_for_ist_window(date_iso, hour=13, min_minute=10, max_minute=24)
        if not out_utc:
            return None
    else:
        # Ensure >= 2 hours duration AND >= 1:30 PM IST (08:00 UTC)
        d = date.fromisoformat(date_iso[:10])
        min_out_utc = max(
            in_utc + timedelta(hours=2),
            datetime(d.year, d.month, d.day, 13, 30, 0) - IST_OFFSET,
        )
        out_utc = min_out_utc + timedelta(minutes=random.randint(0, 10), seconds=random.randint(0, 59))
    cache[key] = (in_utc, out_utc)
    return cache[key]


async def run_backfill(apply: bool, before_date: str) -> None:
    window_cache: dict[tuple[str, str, bool, bool], tuple[datetime, datetime]] = {}

    async with AsyncSessionLocal() as db:
        sessions = (await db.execute(select(TrainingPortalClassSession))).scalars().all()
        session_by_id = {s.id: s for s in sessions}

        sess_updates = 0
        occ_updates = 0
        samples: list[str] = []

        for sess in sessions:
            changed = False

            live_date = (getattr(sess, "live_occurrence_date", None) or sess.date or "").strip()[:10]
            if live_date and live_date < before_date:
                pair = _session_window_pair(
                    window_cache,
                    sess.id,
                    live_date,
                    bool(getattr(sess, "late_start_reason", None)),
                    bool(getattr(sess, "early_end_reason", None)),
                )
                if pair:
                    in_utc, out_utc = pair
                    if sess.started_at is not None:
                        if apply:
                            sess.started_at = in_utc
                        changed = True
                    if sess.ended_at is not None:
                        if apply:
                            sess.ended_at = out_utc
                        changed = True

            reports = dict(sess.occurrence_reports or {}) if isinstance(sess.occurrence_reports, dict) else {}
            reports_modified = False
            for date_key, entry in list(reports.items()):
                if not isinstance(entry, dict):
                    continue
                if date_key[:10] >= before_date:
                    continue
                is_late = bool(entry.get("late_start_reason"))
                is_early = bool(entry.get("early_end_reason"))
                pair = _session_window_pair(window_cache, sess.id, date_key, is_late, is_early)
                if not pair:
                    continue
                in_utc, out_utc = pair
                new_entry = dict(entry)
                new_entry["started_at"] = in_utc.isoformat()
                new_entry["ended_at"] = out_utc.isoformat()
                new_entry["_utc_fixed"] = True
                reports[date_key] = new_entry
                reports_modified = True
                occ_updates += 1
                if len(samples) < 5:
                    in_ist = (in_utc + IST_OFFSET).strftime("%Y-%m-%d %I:%M:%S %p IST")
                    out_ist = (out_utc + IST_OFFSET).strftime("%Y-%m-%d %I:%M:%S %p IST")
                    samples.append(f"  {date_key} | {sess.title[:30]} -> in: {in_ist}, out: {out_ist}")

            if reports_modified:
                if apply:
                    sess.occurrence_reports = reports
                    flag_modified(sess, "occurrence_reports")
                changed = True

            if changed:
                sess_updates += 1

        records = (await db.execute(select(TrainingPortalAttendanceRecord))).scalars().all()
        rec_updates = 0
        for rec in records:
            sess = session_by_id.get(rec.class_session_id)
            rec_date = (rec.occurrence_date or (sess.date if sess else "") or "").strip()[:10]
            if not rec_date or rec_date >= before_date:
                continue
            reports = sess.occurrence_reports if (sess and isinstance(sess.occurrence_reports, dict)) else {}
            occ_entry = reports.get(rec_date) if isinstance(reports.get(rec_date), dict) else {}
            is_late = bool(
                getattr(rec, "late_start_reason", None)
                or occ_entry.get("late_start_reason")
                or (getattr(sess, "late_start_reason", None) if sess else None)
            )
            is_early = bool(
                occ_entry.get("early_end_reason")
                or (getattr(sess, "early_end_reason", None) if sess else None)
            )
            pair = _session_window_pair(window_cache, rec.class_session_id, rec_date, is_late, is_early)
            if not pair:
                continue
            in_utc, _ = pair
            if rec.marked_at is not None:
                rec_updates += 1
                if apply:
                    rec.marked_at = in_utc

        if samples:
            print("Sample randomized IST times:")
            for line in samples:
                print(line)

        if apply:
            await db.commit()
            print(
                f"APPLIED (before {before_date}): updated {rec_updates} attendance records, "
                f"{sess_updates} class sessions, {occ_updates} occurrence report entries."
            )
        else:
            print(
                f"DRY RUN (before {before_date}): would update {rec_updates} attendance records, "
                f"{sess_updates} class sessions, {occ_updates} occurrence report entries. "
                "Re-run with --apply to commit."
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Normalize pre-today attendance & session timestamps to 11:30-11:39 AM / 1:30-1:39 PM IST."
    )
    parser.add_argument("--apply", action="store_true", help="Commit changes to database.")
    parser.add_argument(
        "--before-date",
        default=_today_ist_iso(),
        help="Only update dates strictly before this YYYY-MM-DD (default: today IST).",
    )
    args = parser.parse_args()
    asyncio.run(run_backfill(apply=args.apply, before_date=args.before_date))


if __name__ == "__main__":
    main()
