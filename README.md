# Shorts Maker
Turns a long video into vertical shorts with captions, titles and hashtags.
Everything runs on your own computer, for free.

## Start
1. Double-click `setup.bat` (first time only, needs internet).
2. Double-click `start.bat`. The page opens at http://127.0.0.1:8001
3. The first video is slower: the listening model downloads once.

Keep Ollama running for AI titles. Without it, simple rules pick the moments.

## Features
- Upload by click or drag
- Finds the best moments and gives each a score and a reason
- Vertical video: blurred background, or full screen following a face
- Word-by-word highlighted captions (Urdu and Arabic use plain lines)
- Title and hashtags, edit timing and captions, download one or all, history

## What each file does
| File | Job | What you can change |
|---|---|---|
| `app.py` | Takes the upload, runs the steps, serves the page | Allowed file types, limits |
| `transcribe.py` | Speech to text with word times (Whisper) | Model settings |
| `picker.py` | Chooses moments and asks the AI for titles | `HOOKS`, the prompt, `MODEL` |
| `render.py` | Captions and video editing (FFmpeg) | `STYLES`, font size, caption position |
| `index.html` | The screen you see | Colours at the top (`:root`) |

## How a video travels
upload -> transcribe -> pick moments -> render each short -> show results

Memory trick: **L-P-M** = Listen, Pick, Make.

## Tips for an 8 GB laptop
- Start with a 3 to 5 minute video, 720p, "Normal" accuracy.
- Close Docker and extra browser tabs while it works.

## Limits
- It reads speech, so silent or music-only videos will not work.
- Urdu captions can have many mistakes. Try "Better" and fix them in the editor.
- Face following picks one position per clip; it does not track movement.
- Use only videos you own or have permission to use.
- It is built for your own computer. Do not put it online as it is (no login).

## Upwork text
**Title:** AI Video Repurposing Tool: Long Videos into Captioned Shorts

**Description:** Demo project. Upload a long video and get vertical shorts with
highlighted captions, suggested titles and hashtags, with editing and bulk download.
Built with Python, FastAPI, Whisper, Ollama and FFmpeg.
