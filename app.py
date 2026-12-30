"""The manager: receives videos, runs the steps one by one and serves the page."""
import json
import queue
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import exporter
import picker
import publisher
import render
from transcribe import transcribe

HERE = Path(__file__).parent
JOBS = HERE / "jobs"
JOBS.mkdir(exist_ok=True)
INBOX = HERE / "inbox"        # drop videos here and they are processed by themselves
INBOX.mkdir(exist_ok=True)
VIDEO_TYPES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
app = FastAPI(title="Shorts Maker")
todo = queue.Queue()       # videos wait here; one at a time saves memory
lock = threading.Lock()


def folder_of(job_id):
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or not (JOBS / job_id / "job.json").exists():
        raise HTTPException(404, "Job not found")
    return JOBS / job_id


def load(job_id):
    with lock:
        return json.loads((folder_of(job_id) / "job.json").read_text(encoding="utf-8"))


def save(job):
    with lock:
        (JOBS / job["id"] / "job.json").write_text(
            json.dumps(job, ensure_ascii=False), encoding="utf-8")


def update(job, **changes):
    job.update(changes)
    save(job)


def make_clip(job, clip):
    folder = JOBS / job["id"]
    segments = json.loads((folder / "transcript.json").read_text(encoding="utf-8"))
    words = picker.words_between(segments, clip["start"], clip["end"])
    if clip.get("captions"):                  # the user corrected the text
        fixed = clip["captions"].split()
        span = (clip["end"] - clip["start"]) / max(len(fixed), 1)
        if len(fixed) == len(words):          # same count: keep the exact timing
            words = [{**w, "word": t} for w, t in zip(words, fixed)]
        else:
            words = [{"word": t, "start": clip["start"] + i * span,
                      "end": clip["start"] + (i + 1) * span} for i, t in enumerate(fixed)]
    clip["text"] = " ".join(w["word"] for w in words)
    render.render(folder / job["video"], folder, clip["name"], words, clip["start"],
                  clip["end"], job["options"], job["language"], clip["title"])
    clip["version"] = int(time.time() * 1000)


def process(job_id):
    job = load(job_id)
    folder, opt = JOBS / job_id, job["options"]
    update(job, status="working", step="Listening to the video", progress=2)

    def step(low, high):
        return lambda f: update(job, progress=int(low + (high - low) * f))

    segments, language = transcribe(str(folder / job["video"]), opt["model"],
                                    opt["language"], step(2, 55))
    if not segments:
        raise RuntimeError("No speech was found in this video.")
    (folder / "transcript.json").write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
    update(job, language=language)
    find_and_make(job, step)


def find_and_make(job, step):
    """Choose moments from the saved transcript, then render them."""
    folder, opt = JOBS / job["id"], job["options"]
    segments = json.loads((folder / "transcript.json").read_text(encoding="utf-8"))
    update(job, step="Finding the best moments", progress=55)
    moments = picker.pick(segments, opt["count"], opt["min_len"], opt["max_len"], step(55, 70),
                          video=folder / job["video"], focus=opt.get("focus", ""))
    update(job, step="Making your shorts", clips=[])
    run = int(time.time())                    # new names, so old files are never mixed up
    for n, m in enumerate(moments):
        clip = {"name": f"short{run}{n + 1:02}", "start": m["start"], "end": m["end"],
                "title": m["title"], "hashtags": m["hashtags"], "reason": m["reason"],
                "score": round(m["score"], 1)}
        make_clip(job, clip)
        job["clips"].append(clip)
        update(job, progress=int(70 + 30 * (n + 1) / len(moments)))
    update(job, status="done", step="Finished", progress=100)


def worker():
    while True:
        task = todo.get()
        try:
            if task[0] == "new":
                process(task[1])
            elif task[0] == "repick":
                job = load(task[1])
                job["options"].update(task[2])
                update(job, status="working")
                find_and_make(job, lambda low, high: lambda f: update(
                    job, progress=int(low + (high - low) * f)))
            else:                             # re-make one edited clip
                job = load(task[1])
                clip = dict(job["clips"][task[2]], **task[3])
                update(job, status="working", step="Updating clip", progress=50)
                make_clip(job, clip)
                job["clips"][task[2]] = clip
                update(job, status="done", step="Finished", progress=100)
        except Exception as error:
            print("Job failed:", error)
            try:
                update(load(task[1]), status="error", step=str(error)[:300])
            except Exception as second:
                print(second)


threading.Thread(target=worker, daemon=True).start()


@app.post("/api/jobs")
def create(video: UploadFile = File(...), count: int = Form(3, ge=1, le=10),
           min_len: int = Form(20, ge=5, le=120), max_len: int = Form(45, ge=10, le=180),
           layout: str = Form("blur"), style: str = Form("yellow"), quality: str = Form("720"),
           model: str = Form("base"), language: str = Form(""), show_title: bool = Form(True),
           focus: str = Form("", max_length=200)):
    ext = Path(video.filename or "").suffix.lower()
    if ext not in VIDEO_TYPES:
        raise HTTPException(400, "Please upload a video file (mp4, mov, mkv, webm).")
    if min_len >= max_len:
        raise HTTPException(400, "Shortest length must be less than longest length.")
    if model not in {"tiny", "base", "small"} or language not in {"", "en", "ur", "hi", "ar"}:
        raise HTTPException(400, "Unknown setting.")

    job_id = uuid.uuid4().hex[:12]
    (JOBS / job_id).mkdir()
    with open(JOBS / job_id / f"source{ext}", "wb") as out:
        shutil.copyfileobj(video.file, out)
    save({"id": job_id, "name": Path(video.filename).name, "video": f"source{ext}",
          "created": time.time(), "status": "queued", "step": "Waiting", "progress": 0,
          "language": "", "clips": [],
          "options": {"count": count, "min_len": min_len, "max_len": max_len, "layout": layout,
                      "style": style, "quality": quality, "model": model,
                      "language": language, "show_title": show_title, "focus": focus}})
    todo.put(("new", job_id))
    return {"id": job_id}


@app.get("/api/jobs")
def history():
    jobs = [load(p.parent.name) for p in JOBS.glob("*/job.json")]
    return sorted(jobs, key=lambda j: -j["created"])


@app.get("/api/jobs/{job_id}")
def status(job_id: str):
    return load(job_id)


class Edit(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = Field(max_length=120)
    captions: str = Field(default="", max_length=5000)


@app.post("/api/jobs/{job_id}/clips/{number}")
def edit(job_id: str, number: int, change: Edit):
    job = load(job_id)
    if job["status"] in ("queued", "working"):
        raise HTTPException(409, "Please wait until the current work finishes.")
    if not 0 <= number < len(job["clips"]) or not 1 <= change.end - change.start <= 180:
        raise HTTPException(400, "A clip must be 1 to 180 seconds long.")
    old = job["clips"][number]
    data = change.model_dump()
    moved = abs(old["start"] - change.start) > 0.05 or abs(old["end"] - change.end) > 0.05
    if moved or data["captions"].strip() == old["text"]:
        data["captions"] = "" if moved else old.get("captions", "")
    update(job, status="queued", step="Waiting")
    todo.put(("edit", job_id, number, data))
    return {"ok": True}


class Repick(BaseModel):
    count: int = Field(ge=1, le=10)
    min_len: int = Field(ge=5, le=120)
    max_len: int = Field(ge=10, le=180)
    focus: str = Field(default="", max_length=200)


@app.post("/api/jobs/{job_id}/repick")
def repick(job_id: str, again: Repick):
    job = load(job_id)
    if job["status"] in ("queued", "working"):
        raise HTTPException(409, "Please wait until the current work finishes.")
    if not (folder_of(job_id) / "transcript.json").exists():
        raise HTTPException(400, "This video has no transcript. Upload it again.")
    if again.min_len >= again.max_len:
        raise HTTPException(400, "Shortest length must be less than longest length.")
    update(job, status="queued", step="Waiting", progress=0)
    todo.put(("repick", job_id, again.model_dump()))
    return {"ok": True}


class Export(BaseModel):
    clips: list[int] = Field(min_length=1, max_length=10)
    per_day: int = Field(ge=1, le=5)
    first_day: str = Field(default="", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    platforms: str = Field(default="", max_length=100)
    tags: str = Field(default="", max_length=300)


@app.post("/api/jobs/{job_id}/export")
def send_to_drive(job_id: str, order: Export):
    job = load(job_id)
    if job["status"] != "done":
        raise HTTPException(409, "Please wait until the current work finishes.")
    if any(not 0 <= n < len(job["clips"]) for n in order.clips):
        raise HTTPException(400, "Unknown clip.")
    try:
        return exporter.export(folder_of(job_id), [job["clips"][n] for n in order.clips],
                               order.per_day, order.first_day, order.platforms, order.tags)
    except (OSError, RuntimeError, ValueError) as error:
        raise HTTPException(400, str(error))


def watch_inbox():
    """Every 20 seconds, start a job for each finished file in the inbox."""
    sizes = {}
    while True:
        try:
            for path in list(INBOX.iterdir()):
                if path.suffix.lower() not in VIDEO_TYPES:
                    continue
                size = path.stat().st_size
                if size == 0 or sizes.get(path) != size:   # still being copied
                    sizes[path] = size
                    continue
                job_id = uuid.uuid4().hex[:12]
                (JOBS / job_id).mkdir()
                video = "source" + path.suffix.lower()
                shutil.move(str(path), str(JOBS / job_id / video))
                save({"id": job_id, "name": path.name, "source": "inbox", "video": video, "created": time.time(),
                      "status": "queued", "step": "Waiting", "progress": 0, "language": "",
                      "clips": [], "options": {
                          "count": int(picker.setting("AUTO_COUNT", "4")), "min_len": 15,
                          "max_len": 58, "layout": "crop", "style": "yellow", "quality": "720",
                          "model": picker.setting("AUTO_MODEL", "tiny"), "language": "en",
                          "show_title": True, "focus": ""}})
                todo.put(("new", job_id))
                sizes.pop(path)
        except Exception as error:
            print("Inbox problem:", error)
        time.sleep(20)


@app.get("/api/posts")
def posts():
    return publisher.report()


@app.get("/files/{job_id}/{name}")
def files(job_id: str, name: str):
    if not re.fullmatch(r"short\d+\.(mp4|jpg)", name):
        raise HTTPException(404)
    path = folder_of(job_id) / name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path)


@app.get("/api/jobs/{job_id}/zip")
def download_all(job_id: str):
    job, folder = load(job_id), folder_of(job_id)
    target = folder / "shorts.zip"
    with zipfile.ZipFile(target, "w") as z:
        notes = []
        for c in job["clips"]:
            z.write(folder / f"{c['name']}.mp4", f"{c['name']}.mp4")
            notes.append(f"{c['name']}\n{c['title']}\n{c['hashtags']}\n")
        z.writestr("titles.txt", "\n".join(notes))
    return FileResponse(target, filename="shorts.zip")


@app.delete("/api/jobs/{job_id}")
def delete(job_id: str):
    if load(job_id)["status"] in ("queued", "working"):
        raise HTTPException(409, "This video is still being processed.")
    shutil.rmtree(folder_of(job_id))
    return {"ok": True}


@app.get("/")
def home():
    return FileResponse(HERE / "index.html")


# If the app was closed in the middle of a job, say so
for _job in history():
    if _job["status"] in ("queued", "working"):
        update(_job, status="error", step="Stopped because the app was closed. Upload again.")


threading.Thread(target=watch_inbox, daemon=True).start()
threading.Thread(target=publisher.run_forever, daemon=True).start()
