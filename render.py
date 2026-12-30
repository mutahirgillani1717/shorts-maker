"""The video studio: cuts the clip, makes it vertical and burns in captions."""
import subprocess
from pathlib import Path

import imageio_ffmpeg

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()      # FFmpeg comes with this package
SIZES = {"720": (720, 1280), "1080": (1080, 1920)}
# Caption colours are written as BGR (blue, green, red)
STYLES = {
    "yellow": {"text": "&H00FFFFFF", "highlight": "&H0000E5FF"},
    "green":  {"text": "&H00FFFFFF", "highlight": "&H0066FF33"},
    "white":  {"text": "&H00FFFFFF", "highlight": "&H00FFFFFF"},
}
RIGHT_TO_LEFT = {"ur", "ar", "fa", "he"}


def stamp(seconds):
    cs = int(round(max(seconds, 0) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def clean(text):
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def group(words, size=4):
    """Split words into short caption lines."""
    lines, line = [], []
    for w in words:
        if line and (len(line) == size or w["start"] - line[-1]["end"] > 0.7):
            lines.append(line)
            line = []
        line.append(w)
    return lines + ([line] if line else [])


def make_captions(path, words, offset, size, style, language, title):
    width, height = size
    colour = STYLES.get(style, STYLES["yellow"])
    rtl = language in RIGHT_TO_LEFT
    encoding = -1 if rtl else 1
    font = "Segoe UI" if rtl else "Arial"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cap,{font},{width // 12},{colour['text']},&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{width // 180},1,2,40,40,{height // 5},{encoding}
Style: Top,{font},{width // 17},&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,0,0,3,{width // 90},0,8,50,50,{height // 12},{encoding}

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    events = []

    def add(start, end, kind, text):
        events.append(f"Dialogue: 0,{stamp(start)},{stamp(end)},{kind},,0,0,0,,{text}")

    if title:
        add(0, 3.5, "Top", clean(title))
    lines = group(words)
    for n, line in enumerate(lines):
        next_start = lines[n + 1][0]["start"] if n + 1 < len(lines) else line[-1]["end"] + 0.3
        line_end = min(line[-1]["end"] + 0.3, next_start)
        if rtl or style == "white":           # colouring one word breaks Urdu order
            add(line[0]["start"] - offset, line_end - offset, "Cap",
                " ".join(clean(w["word"]) for w in line))
            continue
        for i, word in enumerate(line):       # highlight the word being spoken
            start = word["start"]
            end = line[i + 1]["start"] if i + 1 < len(line) else line_end
            text = " ".join(
                f"{{\\c{colour['highlight']}}}{clean(w['word'])}{{\\c{colour['text']}}}"
                if j == i else clean(w["word"]) for j, w in enumerate(line))
            add(start - offset, end - offset, "Cap", text)
    Path(path).write_text(head + "\n".join(events) + "\n", encoding="utf-8")


def face_position(video, start, end):
    """Where the face is, from 0 (left) to 1 (right). 0.5 if none is found."""
    try:
        import cv2
        detector = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        cap = cv2.VideoCapture(str(video))
        spots = []
        for i in range(8):
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + (end - start) * (i + 0.5) / 8) * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = detector.detectMultiScale(gray, 1.1, 6, minSize=(60, 60))
            if len(faces):
                x, _, w, _ = max(faces, key=lambda f: f[2] * f[3])
                spots.append((x + w / 2) / frame.shape[1])
        cap.release()
        return sorted(spots)[len(spots) // 2] if spots else 0.5
    except Exception as error:
        print("Face finding skipped:", error)
        return 0.5


def render(video, folder, name, words, start, end, options, language, title):
    """Create folder/name.mp4 (and a cover picture)."""
    folder = Path(folder)
    size = SIZES.get(options.get("quality"), SIZES["720"])
    w, h = size
    make_captions(folder / f"{name}.ass", words, start, size, options.get("style"),
                  language, title if options.get("show_title") else "")

    if options.get("layout") == "crop":       # fill the screen, follow the face
        x = face_position(video, start, end)
        chain = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
                 f"crop={w}:{h}:x='max(0,min(iw-{w},iw*{x:.3f}-{w // 2}))',setsar=1,ass={name}.ass[v]")
    else:                                     # whole picture on a blurred background
        chain = (f"[0:v]split[a][b];"
                 f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                 f"boxblur=20:2,eq=brightness=-0.15[bg];"
                 f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg];"
                 f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,ass={name}.ass[v]")

    # cwd=folder lets FFmpeg read the caption file without Windows path problems
    run([FFMPEG, "-y", "-ss", f"{start:.2f}", "-i", str(Path(video).resolve()),
         "-t", f"{end - start:.2f}", "-filter_complex", chain, "-map", "[v]", "-map", "0:a:0?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", f"{name}.mp4"], folder)
    run([FFMPEG, "-y", "-ss", "1", "-i", f"{name}.mp4", "-frames:v", "1", f"{name}.jpg"], folder)


def run(command, folder):
    result = subprocess.run(command, cwd=folder, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError("Video processing failed: " + result.stderr[-400:])
