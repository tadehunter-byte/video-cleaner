import asyncio
import json
import logging
import uuid
import os
from pathlib import Path

from fastapi import FastAPI, UploadFile, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from transcriber import transcribe_audio, progress_state
from analyzer import analyze_words
from video_utils import (
    extract_audio, cut_video, render_splice_preview,
    compute_final_groups, get_video_duration,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)

app = FastAPI()

UPLOAD_DIR = Path("uploads")
EXPORT_DIR = Path("exports")
DEBUG_DIR = Path("debug")
UPLOAD_DIR.mkdir(exist_ok=True)
EXPORT_DIR.mkdir(exist_ok=True)
DEBUG_DIR.mkdir(exist_ok=True)

MAX_SIZE_MB = 200
MAX_DURATION_SEC = 300
ALLOWED_EXTENSIONS = {".mp4", ".mov"}


class AnalyzeRequest(BaseModel):
    words: list[dict]


class ExportRequest(BaseModel):
    video_id: str
    hidden_segments: list[dict]
    words: list[dict]
    cut_adjustments: list[dict] = []


@app.post("/upload")
async def upload_video(file: UploadFile):
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, "Неподдерживаемый формат.")

    video_id = str(uuid.uuid4())
    video_path = UPLOAD_DIR / f"{video_id}.mp4"

    size = 0
    with open(video_path, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_SIZE_MB * 1024 * 1024:
                os.remove(video_path)
                raise HTTPException(400, "Файл слишком большой. Максимум 200 МБ.")
            f.write(chunk)

    duration = get_video_duration(str(video_path))
    if duration > MAX_DURATION_SEC:
        os.remove(video_path)
        raise HTTPException(400, "Видео слишком длинное. Максимум 5 минут.")

    wav_path = UPLOAD_DIR / f"{video_id}.wav"
    extract_audio(str(video_path), str(wav_path))

    return {"video_id": video_id}


@app.get("/status/{video_id}")
async def get_status(video_id: str):
    state = progress_state.get(video_id, {"progress": 0, "stage": "idle", "message": ""})
    return state


@app.get("/transcript/{video_id}")
async def get_transcript(video_id: str):
    wav_path = UPLOAD_DIR / f"{video_id}.wav"
    if not wav_path.exists():
        raise HTTPException(404, "Видео не найдено.")

    # Run in thread so the event loop stays free for /status polling
    words = await asyncio.to_thread(transcribe_audio, str(wav_path), video_id)
    return {"words": words}


@app.post("/analyze")
async def analyze(req: AnalyzeRequest):
    try:
        markers = analyze_words(req.words)
    except Exception:
        markers = []
    return {"markers": markers}


@app.post("/export")
async def export_video(req: ExportRequest):
    video_path = UPLOAD_DIR / f"{req.video_id}.mp4"
    if not video_path.exists():
        raise HTTPException(404, "Видео не найдено.")

    export_id = str(uuid.uuid4())
    output_path = EXPORT_DIR / f"{export_id}.mp4"

    result = await asyncio.to_thread(
        cut_video,
        str(video_path),
        req.hidden_segments,
        req.words,
        str(output_path),
        req.video_id,
        req.cut_adjustments,
    )
    return {
        "download_url": f"/exports/{export_id}.mp4",
        "groups": result["groups"],
        "keep_segments": result["keep_segments"],
    }


class SplicePreviewRequest(BaseModel):
    video_id: str
    hidden_segments: list[dict]
    words: list[dict]
    cut_adjustments: list[dict] = []
    cut_id: int


@app.post("/splice-preview")
async def splice_preview(req: SplicePreviewRequest):
    """Render a short clip around a splice point using the SAME boundary pipeline as export."""
    video_path = UPLOAD_DIR / f"{req.video_id}.mp4"
    if not video_path.exists():
        raise HTTPException(404, "Видео не найдено.")

    duration = get_video_duration(str(video_path))
    groups = compute_final_groups(req.hidden_segments, req.words, duration, req.cut_adjustments)

    group = None
    for g in groups:
        if g["cut_id"] == req.cut_id:
            group = g
            break
    if group is None:
        raise HTTPException(400, f"Group {req.cut_id} not found")

    clip_id = str(uuid.uuid4())
    output_path = EXPORT_DIR / f"splice_{clip_id}.mp4"

    left_anchor = group.get("left_anchor")
    right_anchor = group.get("right_anchor")

    await asyncio.to_thread(
        render_splice_preview,
        str(video_path),
        group["cut_start"],
        group["cut_end"],
        str(output_path),
        left_anchor_end=left_anchor["end"] if left_anchor else None,
        right_anchor_start=right_anchor["start"] if right_anchor else None,
        raw_end=group["end"],
    )
    return {
        "url": f"/exports/splice_{clip_id}.mp4",
        "cut_start": group["cut_start"],
        "cut_end": group["cut_end"],
        "cut_end_base": group["cut_end_base"],
    }


@app.get("/debug/{video_id}")
async def get_debug(video_id: str):
    """Return all debug data for a video_id."""
    data = {}

    words_path = DEBUG_DIR / f"{video_id}_words.json"
    if words_path.exists():
        data["words"] = json.loads(words_path.read_text(encoding="utf-8"))

    export_path = DEBUG_DIR / f"{video_id}_export_debug.json"
    if export_path.exists():
        export_data = json.loads(export_path.read_text(encoding="utf-8"))
        data.update(export_data)

    filter_path = DEBUG_DIR / f"{video_id}_ffmpeg_filter.txt"
    if filter_path.exists():
        data["filtergraph"] = filter_path.read_text()

    if not data:
        raise HTTPException(404, "Debug data not found.")

    return data


app.mount("/exports", StaticFiles(directory="exports"), name="exports")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads_static")
app.mount("/", StaticFiles(directory="static", html=True), name="static")
