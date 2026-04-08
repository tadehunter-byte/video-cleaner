import json
import logging
import os
import re
from pathlib import Path

import whisperx
from groq import Groq

logger = logging.getLogger(__name__)

# Only insert [пауза] for gaps clearly perceptible as silence.
# WhisperX alignment can produce artificially large gaps (~0.1-0.2s error),
# so this threshold must account for that noise.
PAUSE_THRESHOLD = 0.65
DEVICE = "cpu"
DEBUG_DIR = Path("debug")
DEBUG_DIR.mkdir(exist_ok=True)

FILLER_PATTERNS = re.compile(
    r"^(э+м+|м+м+|а+а+|э+э+|хм+|ум+|ээм|ммм)$",
    re.IGNORECASE,
)

# Shared progress state: {video_id: {progress, stage, message}}
progress_state: dict[str, dict] = {}

_groq_client = None
_align_model = None
_align_metadata = None


def _set_progress(video_id: str, progress: int, stage: str, message: str):
    if video_id:
        progress_state[video_id] = {"progress": progress, "stage": stage, "message": message}


def _get_groq():
    global _groq_client
    if _groq_client is None:
        _groq_client = Groq(api_key=os.environ["GROQ_API_KEY"])
    return _groq_client


def _get_align_model():
    global _align_model, _align_metadata
    if _align_model is None:
        logger.info("Loading WhisperX align model for 'ru' on %s...", DEVICE)
        _align_model, _align_metadata = whisperx.load_align_model(
            language_code="ru",
            device=DEVICE,
        )
        logger.info("WhisperX align model loaded.")
    return _align_model, _align_metadata


def transcribe_audio(wav_path: str, video_id: str = "") -> list[dict]:
    _set_progress(video_id, 10, "transcribing", "Транскрипция речи...")

    # --- Step 1: Groq Whisper — get text + rough word timestamps ---
    client = _get_groq()
    with open(wav_path, "rb") as f:
        response = client.audio.transcriptions.create(
            file=(wav_path, f),
            model="whisper-large-v3",
            response_format="verbose_json",
            timestamp_granularities=["word"],
        )

    groq_words = response.words
    logger.info("Groq returned %d words", len(groq_words))
    _set_progress(video_id, 40, "transcribing", f"Получено {len(groq_words)} слов")

    # Build segments for WhisperX: group words by gaps > 1s
    segments = []
    current_words = []
    for w in groq_words:
        if current_words and w["start"] - current_words[-1]["end"] > 1.0:
            segments.append({
                "start": current_words[0]["start"],
                "end": current_words[-1]["end"],
                "text": " ".join(cw["word"].strip() for cw in current_words),
            })
            current_words = []
        current_words.append(w)
    if current_words:
        segments.append({
            "start": current_words[0]["start"],
            "end": current_words[-1]["end"],
            "text": " ".join(cw["word"].strip() for cw in current_words),
        })

    # --- Step 2: WhisperX forced alignment ---
    _set_progress(video_id, 50, "aligning", "Выравнивание таймкодов...")
    use_aligned = False
    raw_words = []

    try:
        audio = whisperx.load_audio(wav_path)
        align_model, align_metadata = _get_align_model()

        aligned = whisperx.align(
            segments,
            align_model,
            align_metadata,
            audio,
            DEVICE,
        )

        for w in aligned["word_segments"]:
            if "start" in w and "end" in w and w.get("word", "").strip():
                entry = {
                    "word": w["word"].strip(),
                    "start": round(w["start"], 3),
                    "end": round(w["end"], 3),
                    "source": "aligned",
                }
                if "score" in w:
                    entry["confidence"] = round(w["score"], 3)
                raw_words.append(entry)

        if raw_words:
            use_aligned = True
            logger.info("WhisperX aligned %d words", len(raw_words))
            _set_progress(video_id, 75, "aligning", f"Выровнено {len(raw_words)} слов")
        else:
            logger.warning("WhisperX returned 0 aligned words, falling back to Groq timestamps")

    except Exception as e:
        logger.error("WhisperX alignment failed: %s — falling back to Groq timestamps", e)

    # Fallback to Groq raw timestamps
    if not use_aligned:
        raw_words = []
        for w in groq_words:
            raw_words.append({
                "word": w["word"].strip(),
                "start": round(w["start"], 3),
                "end": round(w["end"], 3),
                "source": "groq",
            })

    _set_progress(video_id, 85, "processing", "Обработка результатов...")

    # --- Step 3: Fix overlapping timestamps ---
    # Ensure no word overlaps with the next (clamp end to next start)
    for i in range(len(raw_words) - 1):
        if raw_words[i]["end"] > raw_words[i + 1]["start"]:
            raw_words[i]["end"] = raw_words[i + 1]["start"]

    # --- Step 4: Insert pauses and tag fillers ---
    result = []
    for i, w in enumerate(raw_words):
        if i > 0:
            prev = raw_words[i - 1]
            gap = round(w["start"] - prev["end"], 3)
            if gap >= PAUSE_THRESHOLD:
                logger.info(
                    "Auto-pause: gap=%.3fs between \"%s\" (end=%.3f) and \"%s\" (start=%.3f)",
                    gap, prev["word"], prev["end"], w["word"], w["start"],
                )
                result.append({
                    "word": "[пауза]",
                    "start": round(prev["end"], 3),
                    "end": round(w["start"], 3),
                    "type": "pause",
                    "source": "auto",
                    "gap_sec": gap,
                    "prev_word": prev["word"],
                    "next_word": w["word"],
                })

        entry = {
            "word": w["word"],
            "start": w["start"],
            "end": w["end"],
        }
        if w.get("source"):
            entry["source"] = w["source"]
        if w.get("confidence") is not None:
            entry["confidence"] = w["confidence"]
        if FILLER_PATTERNS.match(w["word"]):
            entry["type"] = "filler"
        else:
            entry["type"] = "word"

        result.append(entry)

    # --- Step 5: Save debug ---
    if video_id:
        debug_path = DEBUG_DIR / f"{video_id}_words.json"
        with open(debug_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        logger.info("Debug words saved to %s", debug_path)

    _set_progress(video_id, 100, "done", "Готово")
    return result
