"""The auto-poster: writes captions, uploads each short to Buffer and schedules it.

Buffer then publishes to TikTok, YouTube and Facebook at the planned time,
even if your laptop is off by then.
"""
import base64
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import picker
from picker import setting

HERE = Path(__file__).parent
JOBS = HERE / "jobs"
STATE = HERE / "posting.json"       # remembers what was sent, so nothing posts twice
SERVICES = ("tiktok", "youtube", "facebook")


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"posts": {}, "last": {}, "assets": {}, "captions": {}}


def save_state(state):
    temp = STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(STATE)


# ---------- talking to Buffer ----------
def key():
    return setting("BUFFER_API_KEY")


def graphql(query, variables=None):
    reply = requests.post("https://api.buffer.com", timeout=60,
                          headers={"Authorization": f"Bearer {key()}"},
                          json={"query": query, "variables": variables or {}})
    reply.raise_for_status()
    body = reply.json()
    if body.get("errors"):
        raise RuntimeError(body["errors"][0]["message"])
    return body["data"]


def find_channels():
    """Your organisation and the connected TikTok, YouTube and Facebook channels."""
    wanted = [s.strip().lower() for s in setting("PLATFORMS", ",".join(SERVICES)).split(",")]
    orgs = graphql("query { account { organizations { id } } }")["account"]["organizations"]
    for org in orgs:
        channels = graphql("query($input: ChannelsInput!) { channels(input: $input) "
                           "{ id service name } }",
                           {"input": {"organizationId": org["id"]}})["channels"]
        found = [c for c in channels if c["service"].lower() in wanted]
        if found:
            return org["id"], found
    raise RuntimeError("No TikTok, YouTube or Facebook channel is connected in Buffer.")


def upload(path, org_id):
    encode = lambda text: base64.b64encode(text.encode()).decode()
    data = path.read_bytes()
    reply = requests.post(
        "https://uploads.buffer.com/uploads", data=data, timeout=900,
        headers={"Authorization": f"Bearer {key()}", "Tus-Resumable": "1.0.0",
                 "Content-Type": "application/offset+octet-stream",
                 "Upload-Length": str(len(data)),
                 "Upload-Metadata": f"filename {encode(path.name)},organizationId {encode(org_id)}"})
    if reply.status_code != 201:
        raise RuntimeError(f"Upload failed {reply.status_code}: {reply.text[:200]}")
    return reply.json()["id"]


CREATE = """mutation($input: CreatePostInput!) { createPost(input: $input) {
  ... on PostActionSuccess { post { id } }
  ... on MutationError { message } } }"""


def create_post(channel, asset_id, caption, when):
    post = {"channelId": channel["id"], "text": caption["text"], "schedulingType": "automatic",
            "mode": "customScheduled", "dueAt": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "assets": [{"video": {"id": asset_id}}]}
    service = channel["service"].lower()
    if service == "youtube":
        # Buffer's free plan can't publish to YouTube by itself (since Dec 2026):
        # "notification" sends your phone a reminder. YOUTUBE_MODE=auto needs a paid plan.
        if setting("YOUTUBE_MODE", "notify") != "auto":
            post["schedulingType"] = "notification"
        post["metadata"] = {"youtube": {"title": caption["title"], "type": "short",
                                        "categoryId": setting("YOUTUBE_CATEGORY", "24"),
                                        "privacy": setting("YOUTUBE_PRIVACY", "public"),
                                        "madeForKids": False}}
    if service == "facebook":
        post["metadata"] = {"facebook": {"type": "reel"}}
    result = graphql(CREATE, {"input": post})["createPost"]
    if "post" not in result:
        raise RuntimeError(result.get("message", "Buffer refused the post."))
    return result["post"]["id"]


# ---------- captions ----------
def write_caption(clip):
    """Title, description and hashtags written by AI, with a safe fallback."""
    title, description, tags = clip["title"], "", clip["hashtags"]
    system = ('Write social media text for this short video. Use only what the transcript says. '
              'Reply only with JSON: {"title":"catchy, under 70 characters",'
              '"description":"1 or 2 short sentences","hashtags":"4 to 6 hashtags"}')
    try:
        gemini = setting("GEMINI_API_KEY")
        text = clip.get("text", "")[:2500]
        raw = picker.ask_gemini(system, text, gemini) if gemini else picker.ask_local(system, text)
        data = json.loads(re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.M))
        title = str(data.get("title") or title)
        description = str(data.get("description") or "")
        found = data.get("hashtags") or tags
        tags = " ".join(found) if isinstance(found, list) else str(found)
    except Exception as error:
        print("Caption AI failed, using the clip title:", error)
    title = re.sub(r"[<>]", "", title).strip()[:100] or "New short"
    lines = [title, description, setting("CREDIT"), f"{tags} {setting('EXTRA_TAGS')}".strip()]
    return {"title": title, "text": "\n".join(x for x in lines if x)[:2000]}


# ---------- timing ----------
def next_time(last):
    """Not sooner than HOLD_HOURS from now, and GAP_HOURS after the previous post."""
    now = datetime.now(timezone.utc)
    when = now + timedelta(hours=max(float(setting("HOLD_HOURS", "2")), 0.25))
    if last:
        when = max(when, datetime.fromisoformat(last) + timedelta(hours=float(setting("GAP_HOURS", "5"))))
    return when


# ---------- the main loop ----------
def waiting_clips(state):
    """Good clips from inbox videos."""
    lowest = float(setting("MIN_SCORE", "0"))
    for file in sorted(JOBS.glob("*/job.json"), key=lambda p: p.stat().st_mtime):
        job = json.loads(file.read_text(encoding="utf-8"))
        if job.get("source") == "inbox" and job["status"] == "done":
            for clip in job["clips"]:
                if clip["score"] >= lowest:
                    yield job, clip


def run_once():
    state = load_state()
    todo = list(waiting_clips(state))
    if not todo:
        return
    org_id, channels = find_channels()
    for job, clip in todo:
        for channel in channels:
            name = f"{clip['name']}|{channel['service'].lower()}"
            record = state["posts"].get(name, {"tries": 0, "status": "new"})
            if record["status"] in ("scheduled", "check") or record["tries"] >= 5 \
                    or time.time() < record.get("retry_after", 0):
                continue
            try:
                caption = state["captions"].get(clip["name"]) or write_caption(clip)
                state["captions"][clip["name"]] = caption
                asset = state["assets"].get(clip["name"]) \
                    or upload(JOBS / job["id"] / f"{clip['name']}.mp4", org_id)
                state["assets"][clip["name"]] = asset
                service = channel["service"].lower()
                when = next_time(state["last"].get(service))
                record.update(status="check", note="Sent, no answer yet. Look in Buffer.",
                              title=caption["title"], platform=service)
                state["posts"][name] = record
                save_state(state)                  # written first, to avoid double posting
                create_post(channel, asset, caption, when)
                tap = service == "youtube" and setting("YOUTUBE_MODE", "notify") != "auto"
                record.update(status="scheduled", when=when.isoformat(),
                              note="Tap the Buffer phone alert to publish." if tap else "")
                state["last"][service] = when.isoformat()
            except (requests.ConnectionError, requests.Timeout) as error:
                # if the post itself was on its way, leave it as "check"
                if record["status"] != "check":
                    record.update(note=str(error)[:200], retry_after=time.time() + 600)
            except Exception as error:
                message = str(error)[:200]
                print("Posting problem:", message)
                full = "limit" in message.lower()  # free plan queue is full: just wait
                record.update(status="waiting" if full else "failed", note=message,
                              tries=record["tries"] + (0 if full else 1),
                              retry_after=time.time() + (3600 if full else 600),
                              title=clip["title"], platform=channel["service"].lower())
            state["posts"][name] = record
            save_state(state)


def run_forever():
    while True:
        try:
            if key():
                run_once()
        except Exception as error:
            print("Auto-poster:", error)
        time.sleep(60)


def report():
    return sorted(load_state()["posts"].values(), key=lambda r: r.get("when", ""), reverse=True)[:60]
