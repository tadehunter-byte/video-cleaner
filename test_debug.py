"""
Test the grouping + boundary refinement pipeline.
Three scenarios showing how consecutive hidden tokens merge into groups.
"""
import json
from video_utils import (
    _build_hidden_set,
    _group_consecutive_hidden,
    _refine_left_boundary,
    _refine_right_boundary,
    _compute_keep_segments,
    _filter_micro_keeps,
    _build_filtergraph,
    MIN_KEEP_SEC,
    RIGHT_BLEED_SEC,
    RIGHT_SAFETY_SEC,
)

DURATION = 45.0

WORDS = [
    {"word": "mы",        "start": 10.12, "end": 10.34, "type": "word"},     # 0
    {"word": "должны",    "start": 10.38, "end": 10.72, "type": "word"},     # 1
    {"word": "уметь",     "start": 10.76, "end": 11.05, "type": "word"},     # 2
    {"word": "искать",    "start": 11.10, "end": 11.48, "type": "word"},     # 3
    {"word": "и",         "start": 11.52, "end": 11.64, "type": "word"},     # 4
    {"word": "[пауза]",   "start": 11.64, "end": 12.47, "type": "pause"},   # 5
    {"word": "находить",  "start": 12.47, "end": 12.96, "type": "word"},    # 6
    {"word": "[пауза]",   "start": 12.96, "end": 13.50, "type": "pause"},   # 7
    {"word": "решения",   "start": 13.50, "end": 13.88, "type": "word"},    # 8
    {"word": "которые",   "start": 13.92, "end": 14.30, "type": "word"},    # 9
    {"word": "работают",  "start": 14.35, "end": 14.78, "type": "word"},    # 10
]


def run(name, hidden_segs):
    print(f"\n{'#'*70}")
    print(f"# {name}")
    print(f"{'#'*70}")

    hidden_idx = _build_hidden_set(hidden_segs, WORDS)
    print(f"\nhidden_idx: {sorted(hidden_idx)}")
    print("hidden tokens:")
    for i in sorted(hidden_idx):
        w = WORDS[i]
        print(f"  [{i}] {w['word']:12s}  [{w['start']:.3f}, {w['end']:.3f}]  type={w.get('type','word')}")

    groups = _group_consecutive_hidden(hidden_idx, WORDS)
    print(f"\nhidden_groups ({len(groups)}):")
    for gi, g in enumerate(groups):
        g["cut_start"] = _refine_left_boundary(g, WORDS, hidden_idx)
        g["cut_end"] = _refine_right_boundary(g, WORDS, hidden_idx, DURATION)
        tokens = " + ".join(f'"{WORDS[i]["word"]}"' for i in g["token_indices"])
        print(f"  group[{gi}]: tokens=[{tokens}]")
        print(f"    raw   [{g['start']:.3f}, {g['end']:.3f}]")
        print(f"    cut   [{g['cut_start']:.3f}, {g['cut_end']:.3f}]")
        if g["cut_end"] != g["end"]:
            print(f"    right boundary: {g['end']:.3f} -> {g['cut_end']:.3f} (bleed +{g['cut_end']-g['end']:.3f}s)")

    keep_raw = _compute_keep_segments(groups, DURATION)
    keep_valid, keep_removed = _filter_micro_keeps(keep_raw)

    print(f"\nkeep_segments_before_cleanup ({len(keep_raw)}):")
    for s in keep_raw:
        dur = s["end"] - s["start"]
        flag = " <-- MICRO, removed" if dur < MIN_KEEP_SEC else ""
        print(f"  [{s['start']:.3f}, {s['end']:.3f}]  dur={dur:.3f}s{flag}")

    if keep_removed:
        print(f"\nremoved micro segments ({len(keep_removed)}):")
        for s in keep_removed:
            print(f"  [{s['start']:.3f}, {s['end']:.3f}]  dur={s['duration']:.3f}s  reason={s['reason']}")

    print(f"\nkeep_segments_after_cleanup ({len(keep_valid)}):")
    for s in keep_valid:
        print(f"  [{s['start']:.3f}, {s['end']:.3f}]  dur={s['end']-s['start']:.3f}s")

    fg = _build_filtergraph(keep_valid)
    print(f"\nfiltergraph:")
    for part in fg.split(";"):
        if part.strip():
            print(f"  {part.strip()};")

    # Verify neighbors
    i_word = WORDS[4]   # "и"
    nahod = WORDS[6]    # "находить"
    reshen = WORDS[8]   # "решения"
    print(f"\n--- VERIFICATION ---")
    for g in groups:
        for check_name, check_w in [("и", i_word), ("находить", nahod), ("решения", reshen)]:
            if check_w["start"] in hidden_idx:
                continue
            if g["cut_start"] < check_w["end"] and g["cut_end"] > check_w["start"]:
                if any(WORDS[i]["word"] == check_w["word"] for i in g["token_indices"]):
                    print(f'  OK: "{check_name}" is intentionally hidden')
                else:
                    print(f'  BUG: cut [{g["cut_start"]:.3f}, {g["cut_end"]:.3f}] bleeds into "{check_name}" [{check_w["start"]:.3f}, {check_w["end"]:.3f}]')
            else:
                print(f'  OK: "{check_name}" [{check_w["start"]:.3f}, {check_w["end"]:.3f}] not touched by cut [{g["cut_start"]:.3f}, {g["cut_end"]:.3f}]')


print(f"Config: MIN_KEEP_SEC={MIN_KEEP_SEC}, RIGHT_BLEED_SEC={RIGHT_BLEED_SEC}, RIGHT_SAFETY_SEC={RIGHT_SAFETY_SEC}")

# ============================================================
# A: Hide only the pause — should NOT touch "и" or "находить"
# ============================================================
run("A: Hide ONLY pause [11.64, 12.47]", [
    {"start": 11.64, "end": 12.47, "type": "pause"},
])

# ============================================================
# B: Hide pause + "находить" + next pause (consecutive sequence)
#    Should form ONE group, not three separate cuts
# ============================================================
run("B: Hide pause + 'находить' + pause2 (consecutive -> one group)", [
    {"start": 11.64, "end": 12.47, "type": "pause"},   # pause
    {"start": 12.47, "end": 12.96, "type": "word"},     # "находить"
    {"start": 12.96, "end": 13.50, "type": "pause"},    # pause2
])

# ============================================================
# C: Hide "и" + pause + "находить" (three consecutive)
#    Should merge into one group, micro gap eliminated
# ============================================================
run("C: Hide 'и' + pause + 'находить' (three consecutive -> one group)", [
    {"start": 11.52, "end": 11.64, "type": "word"},     # "и"
    {"start": 11.64, "end": 12.47, "type": "pause"},    # pause
    {"start": 12.47, "end": 12.96, "type": "word"},     # "находить"
])
