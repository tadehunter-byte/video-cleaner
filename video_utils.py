import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

DEBUG_DIR = Path("debug")
DEBUG_DIR.mkdir(exist_ok=True)

# Minimum keep segment duration — anything shorter becomes empty frames.
MIN_KEEP_SEC = 0.12

# After a hidden group ends, push cut_end forward by up to this amount
# to eat the consonant onset before the next visible word.
RIGHT_BLEED_SEC = 0.05

# Safety margin: never cut closer than this to the next visible word's start.
RIGHT_SAFETY_SEC = 0.02

FFMPEG_TIMEOUT = 120  # seconds


def _run_ffmpeg(cmd: list[str], label: str = "ffmpeg") -> subprocess.CompletedProcess:
    """Run ffmpeg with timeout, full logging, and error handling."""
    logger.info("%s command:\n  %s", label, " ".join(cmd))
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    except subprocess.TimeoutExpired:
        logger.error("%s timed out after %ds", label, FFMPEG_TIMEOUT)
        raise RuntimeError(f"{label} timed out after {FFMPEG_TIMEOUT}s")

    logger.info("%s return_code=%d", label, result.returncode)
    if result.stderr:
        # Log last 500 chars of stderr (ffmpeg is verbose)
        logger.info("%s stderr (last 500):\n%s", label, result.stderr[-500:])
    if result.returncode != 0:
        logger.error("%s FAILED:\n%s", label, result.stderr[-1000:])
        raise RuntimeError(f"{label} failed (code {result.returncode}): {result.stderr[-300:]}")
    return result


def get_video_duration(path: str) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
        capture_output=True, text=True, timeout=30,
    )
    info = json.loads(result.stdout)
    return float(info["format"]["duration"])


def extract_audio(video_path: str, wav_path: str):
    _run_ffmpeg(
        ["ffmpeg", "-y", "-i", video_path, "-ar", "16000", "-ac", "1", wav_path],
        "extract_audio",
    )


SPLICE_TAIL = 0.35  # seconds of left anchor tail to play
SPLICE_HEAD = 0.35  # seconds of right anchor head to play


def render_splice_preview(
    video_path: str,
    cut_start: float,
    cut_end: float,
    output_path: str,
    left_anchor_end: float | None = None,
    right_anchor_start: float | None = None,
    raw_end: float | None = None,
):
    """Render a short clip around a splice point.

    3-segment preview:
    1. Tail of left anchor: [left_anchor_end - TAIL, left_anchor_end]
    2. Remaining gap (silence): [cut_end, raw_end]  (if any)
    3. Head of right anchor: [right_anchor_start, right_anchor_start + HEAD]
    """
    duration = get_video_duration(video_path)

    # Defaults if anchors not provided
    if left_anchor_end is None:
        left_anchor_end = cut_start
    if right_anchor_start is None:
        right_anchor_start = cut_end
    if raw_end is None:
        raw_end = cut_end

    # Seg A: tail of left anchor
    a_start = round(max(0, left_anchor_end - SPLICE_TAIL), 3)
    a_end = round(left_anchor_end, 3)

    # Seg B: remaining gap (between cut_end and raw_end / right_anchor_start)
    gap_start = round(max(cut_end, a_end), 3)  # don't overlap with seg A
    gap_end = round(min(right_anchor_start, duration), 3)
    has_gap = gap_end > gap_start + 0.005

    # Seg C: head of right anchor
    c_start = round(right_anchor_start, 3)
    c_end = round(min(duration, right_anchor_start + SPLICE_HEAD), 3)

    logger.info(
        "splice_preview: left_tail=[%.3f,%.3f] gap=[%.3f,%.3f](%s) right_head=[%.3f,%.3f]",
        a_start, a_end, gap_start, gap_end, "yes" if has_gap else "skip", c_start, c_end,
    )

    # Build segments
    parts = []
    idx = 0

    def add_seg(s, e):
        nonlocal idx
        parts.append(
            f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{idx}];"
            f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{idx}];"
        )
        idx += 1

    add_seg(a_start, a_end)
    if has_gap:
        add_seg(gap_start, gap_end)
    add_seg(c_start, c_end)

    concat_in = "".join(f"[v{i}][a{i}]" for i in range(idx))
    fg = "".join(parts) + f"{concat_in}concat=n={idx}:v=1:a=1[outv][outa]"

    _run_ffmpeg(
        [
            "ffmpeg", "-y", "-i", video_path,
            "-filter_complex", fg,
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
            "-c:a", "aac",
            output_path,
        ],
        "splice_preview",
    )


def _build_hidden_set(hidden_segments: list[dict], words: list[dict]) -> set[int]:
    hidden_idx = set()
    for seg in hidden_segments:
        for i, w in enumerate(words):
            if w["start"] == seg["start"] and w["end"] == seg["end"]:
                hidden_idx.add(i)
                break
    return hidden_idx


def _group_consecutive_hidden(hidden_idx: set[int], words: list[dict]) -> list[dict]:
    if not hidden_idx:
        return []
    sorted_idx = sorted(hidden_idx)
    groups = []
    group_start_i = sorted_idx[0]
    group_end_i = sorted_idx[0]

    for k in range(1, len(sorted_idx)):
        prev_i = sorted_idx[k - 1]
        curr_i = sorted_idx[k]
        has_visible_between = any(j not in hidden_idx for j in range(prev_i + 1, curr_i))
        if has_visible_between:
            groups.append({
                "start": words[group_start_i]["start"],
                "end": words[group_end_i]["end"],
                "token_indices": list(range(group_start_i, group_end_i + 1)),
            })
            group_start_i = curr_i
            group_end_i = curr_i
        else:
            group_end_i = curr_i

    groups.append({
        "start": words[group_start_i]["start"],
        "end": words[group_end_i]["end"],
        "token_indices": list(range(group_start_i, group_end_i + 1)),
    })
    return groups


def _refine_right_boundary(group: dict, words: list[dict], hidden_idx: set[int], duration: float) -> float:
    raw_end = group["end"]
    last_hidden_i = max(group["token_indices"])
    next_visible_start = None
    for j in range(last_hidden_i + 1, len(words)):
        if j not in hidden_idx and words[j].get("type") != "pause":
            next_visible_start = words[j]["start"]
            break
    if next_visible_start is not None:
        max_allowed = next_visible_start - RIGHT_SAFETY_SEC
        cut_end = min(raw_end + RIGHT_BLEED_SEC, max_allowed)
        cut_end = max(cut_end, raw_end)
    else:
        cut_end = min(raw_end + RIGHT_BLEED_SEC, duration)
    return round(cut_end, 3)


def _refine_left_boundary(group: dict, words: list[dict], hidden_idx: set[int]) -> float:
    raw_start = group["start"]
    first_hidden_i = min(group["token_indices"])
    prev_visible_end = None
    for j in range(first_hidden_i - 1, -1, -1):
        if j not in hidden_idx and words[j].get("type") != "pause":
            prev_visible_end = words[j]["end"]
            break
    if prev_visible_end is not None:
        cut_start = max(raw_start, prev_visible_end)
    else:
        cut_start = raw_start
    return round(max(0, cut_start), 3)


def _compute_keep_segments(hidden_groups: list[dict], duration: float) -> list[dict]:
    keep = []
    pos = 0.0
    for g in hidden_groups:
        if g["cut_start"] > pos:
            keep.append({"start": round(pos, 3), "end": round(g["cut_start"], 3)})
        pos = g["cut_end"]
    if pos < duration:
        keep.append({"start": round(pos, 3), "end": round(duration, 3)})
    return keep


def _filter_micro_keeps(keep: list[dict]) -> tuple[list[dict], list[dict]]:
    valid = []
    removed = []
    for seg in keep:
        dur = seg["end"] - seg["start"]
        if dur < MIN_KEEP_SEC:
            removed.append({**seg, "duration": round(dur, 3), "reason": f"< {MIN_KEEP_SEC}s"})
        elif seg["start"] >= seg["end"]:
            removed.append({**seg, "duration": 0, "reason": "invalid"})
        else:
            valid.append(seg)
    return valid, removed


def _build_filtergraph(keep: list[dict]) -> str:
    parts = []
    for i, seg in enumerate(keep):
        parts.append(
            f"[0:v]trim=start={seg['start']:.3f}:end={seg['end']:.3f},setpts=PTS-STARTPTS[v{i}];"
            f"[0:a]atrim=start={seg['start']:.3f}:end={seg['end']:.3f},asetpts=PTS-STARTPTS[a{i}];"
        )
    concat_inputs = "".join(f"[v{i}][a{i}]" for i in range(len(keep)))
    return "".join(parts) + f"{concat_inputs}concat=n={len(keep)}:v=1:a=1[outv][outa]"


def compute_final_groups(
    hidden_segments: list[dict],
    words: list[dict],
    duration: float,
    cut_adjustments: list[dict] | None = None,
) -> list[dict]:
    """Single source of truth for group boundaries.
    Returns groups with: cut_start, cut_end (final), cut_end_base (before adjustment),
    token_indices, tokens, cut_id, adjust_sec.
    Used by BOTH export and splice preview.
    """
    hidden = sorted(hidden_segments, key=lambda s: s["start"])
    hidden_idx = _build_hidden_set(hidden, words)
    groups = _group_consecutive_hidden(hidden_idx, words)

    for g in groups:
        g["cut_start"] = _refine_left_boundary(g, words, hidden_idx)
        g["cut_end_base"] = _refine_right_boundary(g, words, hidden_idx, duration)
        g["cut_end"] = g["cut_end_base"]

    adj_map = {}
    if cut_adjustments:
        for adj in cut_adjustments:
            adj_map[adj["cut_id"]] = round(adj["adjust_sec"], 3)

    for gi, g in enumerate(groups):
        adj = adj_map.get(gi, 0)
        if adj != 0:
            # Clamp: never go below raw_start, never above raw_end (don't cut into next word)
            g["cut_end"] = round(max(g["start"], min(g["end"], g["cut_end_base"] + adj)), 3)
            logger.info("Group %d: base_end=%.3f adj=%+.3fs -> final_end=%.3f (clamped to raw_end=%.3f)",
                        gi, g["cut_end_base"], adj, g["cut_end"], g["end"])

    # Build info with anchors
    for gi, g in enumerate(groups):
        tokens = [words[i]["word"] for i in g["token_indices"] if i < len(words)]
        g["cut_id"] = gi
        g["tokens"] = tokens
        g["adjust_sec"] = adj_map.get(gi, 0)

        # Find left/right visible anchors for preview framing
        first_i = min(g["token_indices"])
        last_i = max(g["token_indices"])
        left_anchor = None
        for j in range(first_i - 1, -1, -1):
            if j not in hidden_idx and words[j].get("type") != "pause":
                left_anchor = {"word": words[j]["word"], "start": words[j]["start"], "end": words[j]["end"]}
                break
        right_anchor = None
        for j in range(last_i + 1, len(words)):
            if j not in hidden_idx and words[j].get("type") != "pause":
                right_anchor = {"word": words[j]["word"], "start": words[j]["start"], "end": words[j]["end"]}
                break
        g["left_anchor"] = left_anchor
        g["right_anchor"] = right_anchor

    return groups


def cut_video(
    video_path: str,
    hidden_segments: list[dict],
    words: list[dict],
    output_path: str,
    video_id: str = "",
    cut_adjustments: list[dict] | None = None,
) -> list[dict]:
    if not hidden_segments:
        _run_ffmpeg(
            ["ffmpeg", "-y", "-i", video_path, "-c", "copy", output_path],
            "copy_original",
        )
        return {"groups": [], "keep_segments": []}

    duration = get_video_duration(video_path)

    # --- Single source of truth ---
    groups = compute_final_groups(hidden_segments, words, duration, cut_adjustments)
    logger.info("Computed %d groups", len(groups))

    # --- Compute keep segments ---
    keep_raw = _compute_keep_segments(groups, duration)
    keep_valid, keep_removed = _filter_micro_keeps(keep_raw)

    if not keep_valid:
        logger.warning("No valid keep segments")
        _run_ffmpeg(
            ["ffmpeg", "-y", "-i", video_path, "-t", "0.1", "-c", "copy", output_path],
            "empty_export",
        )
        return {"groups": [], "keep_segments": []}

    # --- Build filtergraph ---
    filtergraph = _build_filtergraph(keep_valid)

    # --- Groups info for frontend ---
    groups_info = []
    for g in groups:
        groups_info.append({
            "cut_id": g["cut_id"],
            "tokens": g["tokens"],
            "raw_start": g["start"],
            "raw_end": g["end"],
            "cut_start": g["cut_start"],
            "cut_end": g["cut_end"],
            "cut_end_base": g["cut_end_base"],
            "adjust_sec": g["adjust_sec"],
            "left_anchor": g.get("left_anchor"),
            "right_anchor": g.get("right_anchor"),
        })

    # --- Debug ---
    if video_id:
        debug = {
            "groups": groups_info,
            "keep_segments_before_cleanup": keep_raw,
            "keep_segments_removed": keep_removed,
            "keep_segments_after_cleanup": keep_valid,
            "video_duration": duration,
            "filtergraph": filtergraph,
        }
        debug_path = DEBUG_DIR / f"{video_id}_export_debug.json"
        with open(debug_path, "w", encoding="utf-8") as f:
            json.dump(debug, f, ensure_ascii=False, indent=2)
        logger.info("Debug saved: %s", debug_path)

    # --- Execute ffmpeg ---
    logger.info("Running ffmpeg with %d keep segments", len(keep_valid))
    _run_ffmpeg(
        [
            "ffmpeg", "-y", "-i", video_path,
            "-filter_complex", filtergraph,
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-crf", "18",
            "-c:a", "aac",
            output_path,
        ],
        "export",
    )

    return {"groups": groups_info, "keep_segments": keep_valid}
