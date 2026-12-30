"""The editor's brain: finds the moments worth turning into Shorts.

Steps: 1) AI reads the transcript and suggests moments
       2) simple rules suggest some more (backup)
       3) loudness shows where things get exciting
       4) every suggestion gets one final score; the best ones win
"""
import json
import os
import re
from pathlib import Path

import requests

HERE = Path(__file__).parent
ENDINGS = (".", "?", "!", "۔", "؟", '"')
# A clip that opens with these usually needs earlier context
WEAK_STARTS = {"and", "but", "so", "because", "or", "then", "it", "that", "this",
               "they", "he", "she", "which", "also", "um", "uh", "yeah", "okay"}
# Words that often mark an interesting moment. Add your own.
HOOKS = ["how", "why", "secret", "mistake", "never", "best", "worst", "truth", "imagine",
         "first", "last", "win", "won", "lose", "money", "million", "dollar", "crazy",
         "insane", "wait", "look", "can't", "biggest", "کیوں", "کیسے", "کہانی", "راز"]


def setting(name, default=""):
    """Reads a value from the .env file."""
    env = HERE / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            key, found, value = line.partition("=")
            if found and key.strip() == name and value.strip():
                return value.strip()
    return os.getenv(name, default)


def words_between(segments, start, end):
    return [w for s in segments for w in s["words"]
            if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]


# ---------- 1. ask the AI ----------
def instructions(min_len, max_len, wanted, focus):
    return (f"You are an expert short-video editor. Below is a transcript with line numbers "
            f"and times in seconds. Choose up to {wanted} moments that would make a viewer stop "
            f"scrolling. A great moment has: a strong first line, makes sense without the rest of "
            f"the video, has tension, surprise, emotion, humour or a clear lesson, and ends with a "
            f"payoff. Avoid intros, adverts, sponsor messages and 'subscribe' requests. "
            f"Each moment must last {min_len} to {max_len} seconds. "
            + (f"The user especially wants: {focus}. " if focus else "")
            + 'Reply only with JSON: {"moments":[{"first_line":0,"last_line":0,"score":0-10,'
              '"title":"under 8 words","hashtags":"3 to 5 hashtags","reason":"one short sentence"}]}')


def ask_gemini(system, transcript, key):
    response = requests.post(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        headers={"Authorization": f"Bearer {key}"}, timeout=180,
        json={"model": setting("GEMINI_MODEL", "gemini-3.8-flash"),
              "messages": [{"role": "system", "content": system},
                           {"role": "user", "content": transcript}],
              "response_format": {"type": "json_object"}})
    if not response.ok:
        raise RuntimeError(f"Gemini error {response.status_code}: {response.text[:200]}")
    return response.json()["choices"][0]["message"]["content"]


def ask_local(system, transcript):
    import ollama
    reply = ollama.chat(model=setting("MODEL", "llama3.2:3b"), format="json", keep_alive="2m",
                        options={"temperature": 0.2, "num_ctx": 4096},
                        messages=[{"role": "system", "content": system},
                                  {"role": "user", "content": transcript}])
    return reply["message"]["content"]


def read_reply(text, total_lines, engine):
    """Turn the AI's answer into clean suggestions, ignoring anything broken."""
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M)
    found = []
    for m in json.loads(text).get("moments", []):
        try:
            first, last = int(m["first_line"]), int(m["last_line"])
            if 0 <= first <= last < total_lines:
                tags = m.get("hashtags", "#shorts")
                found.append({"first": first, "last": last, "engine": engine,
                              "ai": max(0.0, min(float(m.get("score", 5)), 10.0)),
                              "title": str(m.get("title") or ""),
                              "hashtags": " ".join(tags) if isinstance(tags, list) else str(tags),
                              "reason": str(m.get("reason") or "")})
        except (KeyError, ValueError, TypeError):
            continue
    return found


def ai_suggestions(segments, count, min_len, max_len, focus, progress):
    lines = [f"[{i}] ({s['start']:.0f}s) {s['text']}" for i, s in enumerate(segments)]
    key = setting("GEMINI_API_KEY")
    if key:                                   # Gemini reads the whole video at once
        try:
            system = instructions(min_len, max_len, count * 2, focus)
            found = read_reply(ask_gemini(system, "\n".join(lines), key), len(lines), "Gemini")
            progress(1.0)
            if found:
                return found
        except Exception as error:
            print("Gemini failed, using the local AI:", error)

    found = []                                # local AI reads it in small pieces
    system = instructions(min_len, max_len, 3, focus)
    size, step = 40, 32                       # pieces overlap so moments aren't cut
    starts = range(0, max(len(lines) - (size - step), 1), step)
    for n, at in enumerate(starts):
        try:
            reply = ask_local(system, "\n".join(lines[at:at + size]))
            found += read_reply(reply, len(lines), "Local AI")
        except (ValueError, TypeError, AttributeError) as error:
            print("AI gave an unclear answer:", error)
        except Exception as error:
            print("Local AI unavailable, using rules only:", error)
            break
        progress((n + 1) / len(starts))
    return found


# ---------- 2. rules ----------
def first_word(segment):
    return re.sub(r"[^\w']", "", segment["text"].split()[0].lower()) if segment["text"] else ""


def fit(segments, first, last, min_len, max_len):
    """Adjust a suggestion: good opening, right length, finished sentence."""
    while first < last and first_word(segments[first]) in WEAK_STARTS:
        first += 1
    start = segments[first]["start"]
    last = max(first, last)
    while last + 1 < len(segments) and (segments[last]["end"] - start < min_len
                                        or not segments[last]["text"].endswith(ENDINGS)):
        if segments[last + 1]["end"] - start > max_len:
            break
        last += 1
    while last > first and segments[last]["end"] - start > max_len:
        last -= 1
    while first > 0 and segments[last]["end"] - segments[first]["start"] < min_len \
            and segments[last]["end"] - segments[first - 1]["start"] <= max_len:
        first -= 1                            # still short: take the line before
    start = segments[first]["start"]
    end = min(segments[last]["end"], start + max_len)
    # a little breathing space, without cutting into the neighbour's words
    before = segments[first - 1]["end"] if first else 0
    after = segments[last + 1]["start"] if last + 1 < len(segments) else end + 0.4
    return max(start - 0.15, min(before, start), 0), max(end, min(end + 0.35, after))


def rule_score(text, seconds):
    low = text.lower()
    opening = " ".join(low.split()[:15])
    words = text.split()
    score = 3.0
    score += min(sum(bool(re.search(rf"(?<!\w){re.escape(h)}(?!\w)", low)) for h in HOOKS), 3)
    score += 1.5 if any(h in opening.split() for h in HOOKS) else 0
    score += 1 if "?" in opening or "؟" in opening else 0
    score += 0.5 if re.search(r"\d", opening) else 0
    score += min(len(words) / max(seconds, 1), 3) - 1.5          # lively speech
    score += 1 if text.rstrip().endswith(ENDINGS) else -1
    score -= 2 if words and words[0].lower().strip(",.") in WEAK_STARTS else 0
    score -= 4 if re.search(r"subscribe|sponsor|link in the description", low) else 0
    return max(0.0, min(score, 10.0))


# ---------- 3. loudness ----------
def loudness(video):
    """How loud each second of the video is."""
    try:
        import numpy as np
        from faster_whisper.audio import decode_audio
        audio = decode_audio(str(video))
        return [float(np.sqrt(np.mean(audio[i:i + 16000] ** 2)))
                for i in range(0, len(audio), 16000)]
    except Exception as error:
        print("Loudness check skipped:", error)
        return []


def excitement(levels, start, end):
    """0 to 10: how loud this clip's best seconds are, compared with the whole video."""
    part = sorted(levels[int(start):int(end) + 1], reverse=True)
    if not part:
        return 5.0
    peak = sum(part[:5]) / len(part[:5])
    return 10.0 * sum(v <= peak for v in levels) / len(levels)


# ---------- 4. choose ----------
def pick(segments, count, min_len, max_len, progress=lambda f: None, video=None, focus=""):
    levels = loudness(video) if video else []
    suggestions = ai_suggestions(segments, count, min_len, max_len, focus, progress)
    suggestions += [{"first": i, "last": i, "ai": None} for i in range(len(segments))]

    pool = []
    for s in suggestions:
        start, end = fit(segments, s["first"], s["last"], min_len, max_len)
        text = " ".join(w["word"] for w in words_between(segments, start, end))
        if not text:
            continue
        rules, loud = rule_score(text, end - start), excitement(levels, start, end)
        if s["ai"] is None:
            score = 0.6 * rules + 0.4 * loud
            title, tags = " ".join(text.split()[:7]), "#shorts"
            reason = "Picked by rules and loudness"
        else:
            score = 0.7 * s["ai"] + 0.15 * rules + 0.15 * loud
            title = s["title"] or " ".join(text.split()[:7])
            tags, reason = s["hashtags"], f"{s['engine']}: {s['reason']}"
        pool.append({"start": start, "end": end, "text": text, "score": score,
                     "from_ai": s["ai"] is not None, "title": title,
                     "hashtags": tags, "reason": reason})

    def overlaps(a, b):                       # ignore tiny touching edges
        return min(a["end"], b["end"]) - max(a["start"], b["start"]) > 1.0

    chosen = []
    for c in sorted(pool, key=lambda x: (not x["from_ai"], -x["score"])):   # AI ideas first
        if not any(overlaps(c, o) for o in chosen):
            chosen.append(c)
        if len(chosen) == count:
            break
    return sorted(chosen, key=lambda c: -c["score"])
