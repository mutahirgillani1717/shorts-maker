"""The ears: turns speech in a video into text, with a time for every word."""
import gc


def transcribe(video_path, model_size="base", language=None, progress=lambda f: None):
    from faster_whisper import WhisperModel   # imported here so the app opens fast

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    parts, info = model.transcribe(video_path, language=language or None,
                                   word_timestamps=True, vad_filter=True)
    segments = []
    for part in parts:                        # arrives piece by piece
        words = [{"word": w.word.strip(), "start": w.start, "end": w.end}
                 for w in (part.words or []) if w.word.strip()]
        if words:
            segments.append({"start": words[0]["start"], "end": words[-1]["end"],
                             "text": part.text.strip(), "words": words})
        progress(min(part.end / max(info.duration, 1), 1.0))
    del model
    gc.collect()                              # free memory for the next step
    return segments, info.language
