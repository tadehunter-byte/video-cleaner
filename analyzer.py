import json
import anthropic

client = anthropic.Anthropic()

SYSTEM_PROMPT = """You are a Russian speech filler word detector. You receive transcribed words with timestamps.

Your ONLY job: find слова-паразиты (filler words) that do NOT carry meaning in context.

Filler words to detect: ну, типа, короче, как бы, вот, значит, так сказать, в принципе, собственно, слушай, блин, ладно.
Also sounds tagged with type "filler" in input (эм, мм, ааа, эээ) — confirm them.

NEVER MARK:
- Conjunctions: и, но, а, или, что, как, это, потому что, когда, если, чтобы, где, который
- Any word that carries meaning in the sentence
- "ну" when it means "well" as a meaningful response, only mark it when it's a pure filler
- "вот" when it means "here is" pointing to something specific

For each filler found, return JSON:
- type: "filler"
- confidence: 0.0 to 1.0
- start: start timestamp
- end: end timestamp
- reason: brief explanation in Russian

Return ONLY a JSON array. If nothing found, return [].
No markdown, no explanation outside JSON."""


def _extract_pauses(words: list[dict]) -> list[dict]:
    markers = []
    for w in words:
        if w.get("type") == "pause":
            markers.append({
                "type": "pause",
                "confidence": 1.0,
                "start": w["start"],
                "end": w["end"],
                "reason": f"Пауза {round(w['end'] - w['start'], 2)} сек",
            })
    return markers


def _extract_fillers(words: list[dict]) -> list[dict]:
    markers = []
    for w in words:
        if w.get("type") == "filler":
            markers.append({
                "type": "filler",
                "confidence": 1.0,
                "start": w["start"],
                "end": w["end"],
                "reason": f"Звук-заполнитель \"{w['word']}\"",
            })
    return markers


def _normalize(word: str) -> str:
    return word.lower().strip(".,!?;:\"'()«»")


def _extract_repeats(words: list[dict]) -> list[dict]:
    markers = []
    real = [w for w in words if w.get("type") not in ("pause", "filler")]
    marked = set()

    # Single word repeats: check against last 5 words
    for i, w in enumerate(real):
        token = _normalize(w["word"])
        if not token:
            continue
        window_start = max(0, i - 5)
        for j in range(window_start, i):
            if _normalize(real[j]["word"]) == token:
                marked.add(i)
                markers.append({
                    "type": "repeat",
                    "confidence": 0.95,
                    "start": w["start"],
                    "end": w["end"],
                    "reason": f"Повтор слова \"{token}\"",
                })
                break

    # Phrase repeats (2-3 word groups) within window of 10 words
    for phrase_len in (2, 3):
        for i in range(phrase_len, len(real)):
            phrase = tuple(_normalize(real[i - phrase_len + k]["word"]) for k in range(phrase_len))
            if not all(phrase):
                continue
            window_start = max(0, i - phrase_len - 10)
            window_end = i - phrase_len
            for j in range(window_start, window_end):
                if j + phrase_len > len(real):
                    break
                candidate = tuple(_normalize(real[j + k]["word"]) for k in range(phrase_len))
                if candidate == phrase:
                    for k in range(phrase_len):
                        idx = i - phrase_len + k
                        if idx not in marked:
                            marked.add(idx)
                            markers.append({
                                "type": "repeat",
                                "confidence": 0.95,
                                "start": real[idx]["start"],
                                "end": real[idx]["end"],
                                "reason": f"Повтор фразы \"{' '.join(phrase)}\"",
                            })
                    break

    return markers


def _chunk_words(words: list[dict], chunk_sec: float = 30.0) -> list[list[dict]]:
    if not words:
        return []
    chunks = []
    current = []
    chunk_start = words[0]["start"]
    for w in words:
        if w["start"] - chunk_start >= chunk_sec and current:
            chunks.append(current)
            current = []
            chunk_start = w["start"]
        current.append(w)
    if current:
        chunks.append(current)
    return chunks


def _analyze_fillers_chunk(words: list[dict]) -> list[dict]:
    text = json.dumps(words, ensure_ascii=False)
    message = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": text}],
    )
    raw = message.content[0].text.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    return json.loads(raw)


def analyze_words(words: list[dict]) -> list[dict]:
    all_markers = []

    all_markers.extend(_extract_pauses(words))
    all_markers.extend(_extract_fillers(words))
    all_markers.extend(_extract_repeats(words))

    chunks = _chunk_words(words)
    for chunk in chunks:
        try:
            fillers = _analyze_fillers_chunk(chunk)
            for m in fillers:
                if m.get("confidence", 0) >= 0.8:
                    all_markers.append(m)
        except Exception:
            continue

    all_markers.sort(key=lambda m: m["start"])
    return all_markers
