"""The delivery person: copies your chosen shorts to Google Drive with a posting plan."""
import csv
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from picker import setting

HERE = Path(__file__).parent
TIMES = ["12:00", "16:00", "19:00", "21:00", "23:00"]      # posting hours, change freely
COLUMNS = ["date", "time", "platforms", "video", "caption", "posted", "link"]


def export_folder():
    """EXPORT_FOLDER in .env (e.g. your Google Drive), or the local 'export' folder."""
    folder = Path(setting("EXPORT_FOLDER") or HERE / "export")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def safe_text(value):
    """Stop spreadsheet programs from running text as a formula."""
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


def export(job_folder, clips, per_day, first_day, platforms, tags):
    target = export_folder()
    plan = target / "schedule.csv"
    rows = []
    if plan.exists():
        with open(plan, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    used = {(r["date"], r["time"]) for r in rows}
    already = {r["video"] for r in rows}

    day = max(date.fromisoformat(first_day), date.today()) if first_day else date.today()
    slots = TIMES[:per_day]
    added = 0
    for clip in clips:
        name = f"{clip['name']}.mp4"
        shutil.copy2(job_folder / name, target / name)
        caption = " ".join(part for part in (clip["title"], clip["hashtags"], tags.strip()) if part)
        (target / f"{clip['name']}.txt").write_text(caption, encoding="utf-8")
        if name in already:                  # re-exported: refresh the files only
            continue
        while True:                          # find the next free time slot
            free = [t for t in slots if (day.isoformat(), t) not in used
                    and datetime.fromisoformat(f"{day.isoformat()}T{t}") > datetime.now()]
            if free:
                break
            day += timedelta(days=1)
        used.add((day.isoformat(), free[0]))
        rows.append({"date": day.isoformat(), "time": free[0], "platforms": platforms,
                     "video": name, "caption": safe_text(caption), "posted": "", "link": ""})
        added += 1

    rows.sort(key=lambda r: (r["date"], r["time"]))
    try:
        with open(plan, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    except PermissionError:
        raise RuntimeError("Close schedule.csv in Excel, then try again.")
    return {"added": added, "folder": str(target)}
