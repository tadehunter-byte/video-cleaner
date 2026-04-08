const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

let videoId = null;
let words = [];
let markers = [];
let hiddenSegments = [];
let lastExportUrl = null;
let lastGroups = [];
let lastKeepSegments = []; // for original→result time mapping
let spliceMode = false;
let activeSpliceGroup = null;
let previewDirty = false;
let analysisComplete = false;
let addCutMode = false;
let addCutWordIdx = null;

const adjStore = new Map();
const MIN_SAFE_GAP = 0.03;

const fileInput = $("#file-input");
const video = $("#video-player");
const resultPlayer = $("#result-player");
const slider = $("#sheet-slider");

// ============ Active player seek ============

function originalToResultTime(origTime) {
    // Map original video time to result video time using keep_segments
    let resultTime = 0;
    for (const seg of lastKeepSegments) {
        if (origTime <= seg.start) return resultTime;
        if (origTime <= seg.end) return resultTime + (origTime - seg.start);
        resultTime += seg.end - seg.start;
    }
    return resultTime;
}

function seekTo(time) {
    // Always seek original player (correct timestamps)
    video.currentTime = time;
    // Also seek result player if it has content
    if (lastExportUrl && lastKeepSegments.length > 0) {
        resultPlayer.currentTime = originalToResultTime(time);
    }
}

// ============ Frame capture ============

let frameQueue = Promise.resolve();

function captureFrame(canvasId, time) {
    // Queue captures sequentially to avoid seek race conditions
    frameQueue = frameQueue.then(() => new Promise((resolve) => {
        const canvas = $(canvasId);
        if (!canvas) { resolve(); return; }
        const ctx = canvas.getContext("2d");
        const clampedTime = Math.max(0, time);
        video.currentTime = clampedTime;
        video.addEventListener("seeked", () => {
            const vw = video.videoWidth || 320;
            const vh = video.videoHeight || 180;
            canvas.width = 160;
            canvas.height = Math.round(160 * vh / vw);
            ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
            resolve();
        }, { once: true });
        // Timeout fallback in case seeked never fires
        setTimeout(resolve, 500);
    }));
    return frameQueue;
}

function getEffectiveCutEnd(g) {
    const pct = getAdj(g);
    const adjSec = (pct !== undefined && pct !== 100) ? pctToAdjustSec(g, pct) : 0;
    return Math.max(g.raw_start, Math.min(g.raw_end, g.cut_end_base + adjSec));
}

function updateFrames() {
    if (!activeSpliceGroup) return;
    const g = activeSpliceGroup;
    const la = g.left_anchor;
    const ra = g.right_anchor;

    // Left frame: end of left anchor word (last visible frame before cut)
    const leftTime = la ? la.end - 0.02 : g.cut_start - 0.02;
    // Right frame: start of right anchor word (first visible frame after cut)
    const rightTime = ra ? ra.start + 0.02 : getEffectiveCutEnd(g) + 0.02;

    captureFrame("#frame-before", leftTime)
        .then(() => captureFrame("#frame-after", rightTime));
}

// ============ Upload ============

fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    if (!file) return;
    showStatus("Загрузка...");
    $("#upload-progress").classList.remove("hidden");
    const form = new FormData();
    form.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/upload");
    xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
            const pct = Math.round((e.loaded / e.total) * 100);
            $("#progress-fill").style.width = pct + "%";
            $("#progress-text").textContent = pct + "%";
        }
    };
    xhr.onload = () => {
        $("#upload-progress").classList.add("hidden");
        if (xhr.status === 200) {
            const data = JSON.parse(xhr.responseText);
            videoId = data.video_id;
            video.src = `/uploads/${videoId}.mp4`;
            $("#player-section").classList.remove("hidden");
            $("#controls").classList.remove("hidden");
            $("#btn-transcribe").classList.remove("hidden");
            showStatus("Видео загружено.");
        } else {
            showStatus(JSON.parse(xhr.responseText).detail || "Ошибка.");
        }
    };
    xhr.onerror = () => { $("#upload-progress").classList.add("hidden"); showStatus("Ошибка сети."); };
    xhr.send(form);
});

// ============ Transcribe ============

$("#btn-transcribe").addEventListener("click", async () => {
    if (!videoId) return;
    $("#btn-transcribe").disabled = true;
    showProgress(5, "Запуск...");
    const pollId = setInterval(async () => {
        try {
            const sr = await fetch(`/status/${videoId}`);
            if (sr.ok) { const st = await sr.json(); if (st.progress > 0) showProgress(st.progress, st.message); }
        } catch {}
    }, 1000);
    try {
        const res = await fetch(`/transcript/${videoId}`);
        clearInterval(pollId);
        if (!res.ok) throw new Error((await res.json()).detail);
        const data = await res.json();
        words = data.words;
        showProgress(100, "Готово");
        setTimeout(hideProgress, 600);
        renderTranscript();
        $("#transcript-section").classList.remove("hidden");
        $("#btn-analyze").classList.remove("hidden");
        showStatus(`Транскрипт готов: ${words.length} слов.`);
    } catch (e) { clearInterval(pollId); hideProgress(); showStatus("Ошибка: " + e.message); }
    finally { $("#btn-transcribe").disabled = false; }
});

function showProgress(pct, text) {
    $("#transcribe-progress").classList.remove("hidden");
    $("#tp-fill").style.width = pct + "%";
    $("#tp-text").textContent = text || "";
}
function hideProgress() {
    $("#transcribe-progress").classList.add("hidden");
    $("#tp-fill").style.width = "0";
}

// ============ Analyze ============

$("#btn-analyze").addEventListener("click", async () => {
    if (!words.length) return;
    showStatus("Анализ речи...");
    $("#btn-analyze").disabled = true;
    try {
        const res = await fetch("/analyze", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ words }),
        });
        const data = await res.json();
        markers = data.markers || [];
        analysisComplete = true;
        renderTranscript();
        refreshLayers();
        $("#btn-add-cuts").classList.remove("hidden");
        $("#btn-preview").classList.remove("hidden");
        $("#btn-export").classList.remove("hidden");
        showStatus(`Найдено ${markers.length} маркеров.`);
    } catch (e) { showStatus("Ошибка анализа."); }
    finally { $("#btn-analyze").disabled = false; }
});

// ============ Adjustment store ============

function groupKey(g) { return `${g.raw_start}:${g.raw_end}`; }
function getAdj(g) { return adjStore.get(groupKey(g)); }
function setAdj(g, val) { adjStore.set(groupKey(g), val); }

function pctToAdjustSec(g, pct) {
    const gap = g.raw_end - g.raw_start;
    const maxRemovable = Math.max(0, gap - MIN_SAFE_GAP);
    return -maxRemovable * (1 - pct / 100);
}

function buildAdjList() {
    const list = [];
    for (const g of lastGroups) {
        const pct = getAdj(g);
        if (pct === undefined || pct === 100) continue;
        const adjSec = pctToAdjustSec(g, pct);
        if (Math.abs(adjSec) > 0.001) list.push({ cut_id: g.cut_id, adjust_sec: round3(adjSec) });
    }
    return list;
}

// ============ Dirty state ============

function markDirty() {
    if (!lastExportUrl) return;
    previewDirty = true;
    $("#dirty-banner").classList.remove("hidden");
}
function clearDirty() {
    previewDirty = false;
    $("#dirty-banner").classList.add("hidden");
}

$("#btn-rebuild").addEventListener("click", async () => {
    $("#btn-rebuild").disabled = true;
    try {
        const url = await doExport();
        if (!url) return;
        lastExportUrl = url;
        resultPlayer.src = url;
        $("#result-section").classList.remove("hidden");
        if (lastGroups.length > 0) $("#btn-splice-mode").classList.remove("hidden");
        clearDirty();
        showStatus("Превью пересобрано.");
    } catch (e) { showStatus("Ошибка: " + e.message); }
    finally { $("#btn-rebuild").disabled = false; }
});

// ============ Export / Preview ============

async function doExport() {
    if (!videoId || hiddenSegments.length === 0) {
        showStatus("Нет скрытых сегментов.");
        return null;
    }
    showStatus("Рендеринг...");
    let res;
    try {
        res = await fetch("/export", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                video_id: videoId,
                hidden_segments: hiddenSegments,
                words,
                cut_adjustments: buildAdjList(),
            }),
        });
    } catch (netErr) { throw new Error("Сеть недоступна"); }
    if (!res.ok) {
        let detail = "Export failed";
        try { detail = (await res.json()).detail || detail; } catch {}
        throw new Error(detail);
    }
    const data = await res.json();
    lastGroups = data.groups || [];
    lastKeepSegments = data.keep_segments || [];
    clearDirty();
    updateSpliceTappable();
    return data.download_url;
}

$("#btn-preview").addEventListener("click", async () => {
    if (hiddenSegments.length === 0) return showStatus("Нет скрытых сегментов.");
    $("#btn-preview").disabled = true;
    try {
        const url = await doExport();
        if (!url) return;
        lastExportUrl = url;
        resultPlayer.src = url;
        $("#result-section").classList.remove("hidden");
        if (lastGroups.length > 0) $("#btn-splice-mode").classList.remove("hidden");
        resultPlayer.play();
        showStatus("Превью готово.");
    } catch (e) { showStatus("Ошибка: " + e.message); }
    finally { $("#btn-preview").disabled = false; }
});

$("#btn-export").addEventListener("click", async () => {
    if (hiddenSegments.length === 0) return showStatus("Нет скрытых сегментов.");
    $("#btn-export").disabled = true;
    try {
        const url = await doExport();
        if (!url) return;
        lastExportUrl = url;
        resultPlayer.src = url;
        $("#result-section").classList.remove("hidden");
        if (lastGroups.length > 0) $("#btn-splice-mode").classList.remove("hidden");
        showStatus("Экспорт готов.");
    } catch (e) { showStatus("Ошибка: " + e.message); }
    finally { $("#btn-export").disabled = false; }
});

$("#btn-download").addEventListener("click", () => {
    if (!lastExportUrl) return;
    const a = document.createElement("a");
    a.href = lastExportUrl;
    a.download = "cleaned_video.mp4";
    a.click();
});

// ============ Splice mode ============

$("#btn-splice-mode").addEventListener("click", () => {
    spliceMode = !spliceMode;
    $("#btn-splice-mode").textContent = spliceMode ? "Выйти из настройки" : "Настроить склейки";
    $("#btn-splice-mode").classList.toggle("active", spliceMode);
    if (!spliceMode) { closeSpliceSheet(); activeSpliceGroup = null; }
    if (spliceMode && addCutMode) exitAddCutMode();
    updateSpliceTappable();
});

function updateSpliceTappable() {
    $$(".word").forEach((el) => el.classList.remove("splice-tappable"));
    if (!spliceMode || lastGroups.length === 0) return;
    $$(".word.hidden-segment").forEach((el) => {
        const w = words[el.dataset.index];
        if (findGroupForWord(w)) el.classList.add("splice-tappable");
    });
}

// ============ Add Cut mode ============

$("#btn-add-cuts").addEventListener("click", () => {
    if (addCutMode) exitAddCutMode(); else enterAddCutMode();
});

function enterAddCutMode() {
    addCutMode = true;
    if (spliceMode) {
        spliceMode = false;
        $("#btn-splice-mode").textContent = "Настроить склейки";
        $("#btn-splice-mode").classList.remove("active");
        closeSpliceSheet();
    }
    $("#btn-add-cuts").textContent = "Отменить";
    $("#btn-add-cuts").classList.add("active");
    $$(".word").forEach((el) => {
        const w = words[el.dataset.index];
        if (w.type !== "pause") el.classList.add("addcut-target");
    });
    showStatus("Нажмите на слово, чтобы добавить склейку перед или после.");
}

function exitAddCutMode() {
    addCutMode = false;
    addCutWordIdx = null;
    $("#btn-add-cuts").textContent = "Добавить склейку";
    $("#btn-add-cuts").classList.remove("active");
    $$(".word").forEach((el) => el.classList.remove("addcut-target"));
    closeAddCutSheet();
}

function openAddCutSheet(wordIdx) {
    addCutWordIdx = wordIdx;
    const w = words[wordIdx];
    $("#addcut-title").textContent = `"${w.word}"`;
    const prev = wordIdx > 0 ? words[wordIdx - 1] : null;
    const next = wordIdx < words.length - 1 ? words[wordIdx + 1] : null;
    const gapBefore = prev ? round3(w.start - prev.end) : 0;
    const gapAfter = next ? round3(next.start - w.end) : 0;
    const btnB = $("#addcut-before"), btnA = $("#addcut-after");
    btnB.disabled = !(gapBefore > 0.01 && prev && prev.type !== "pause");
    btnB.textContent = btnB.disabled ? "Перед — нет промежутка" : `Склейка перед (${Math.round(gapBefore * 1000)} мс)`;
    btnA.disabled = !(gapAfter > 0.01 && next && next.type !== "pause");
    btnA.textContent = btnA.disabled ? "После — нет промежутка" : `Склейка после (${Math.round(gapAfter * 1000)} мс)`;
    $("#addcut-overlay").classList.remove("hidden");
    $("#addcut-sheet").classList.remove("hidden");
}

function closeAddCutSheet() {
    addCutWordIdx = null;
    $("#addcut-overlay").classList.add("hidden");
    $("#addcut-sheet").classList.add("hidden");
}

$("#addcut-close").addEventListener("click", closeAddCutSheet);
$("#addcut-overlay").addEventListener("click", closeAddCutSheet);
$("#addcut-cancel").addEventListener("click", closeAddCutSheet);

$("#addcut-before").addEventListener("click", () => {
    if (addCutWordIdx === null) return;
    const w = words[addCutWordIdx], prev = words[addCutWordIdx - 1];
    if (!prev) return;
    createManualPause(addCutWordIdx - 1, prev.end, w.start);
    closeAddCutSheet();
});

$("#addcut-after").addEventListener("click", () => {
    if (addCutWordIdx === null) return;
    const w = words[addCutWordIdx], next = words[addCutWordIdx + 1];
    if (!next) return;
    createManualPause(addCutWordIdx, w.end, next.start);
    closeAddCutSheet();
});

function createManualPause(afterIndex, gapStart, gapEnd) {
    const pause = { word: "[склейка]", start: round3(gapStart), end: round3(gapEnd), type: "pause", source: "manual" };
    words.splice(afterIndex + 1, 0, pause);
    hiddenSegments.push({ start: pause.start, end: pause.end, type: "pause" });
    lastGroups = [];
    renderTranscript();
    refreshLayers();
    if (addCutMode) {
        $$(".word").forEach((el) => { if (words[el.dataset.index].type !== "pause") el.classList.add("addcut-target"); });
    }
    markDirty();
    showStatus(`Склейка добавлена (${Math.round((gapEnd - gapStart) * 1000)} мс).`);
}

function round3(n) { return Math.round(n * 1000) / 1000; }

// ============ Transcript ============

const DOUBLE_TAP_MS = 300;

function renderTranscript() {
    const container = $("#transcript");
    container.innerHTML = "";
    let lastTapTime = 0, lastTapIdx = -1, singleTapTimer = null;

    words.forEach((w, i) => {
        const span = document.createElement("span");
        span.className = "word";
        span.textContent = w.word + " ";
        span.dataset.index = i;

        span.addEventListener("click", (e) => {
            e.stopPropagation();
            e.preventDefault();
            const now = Date.now();
            const isDouble = (now - lastTapTime < DOUBLE_TAP_MS) && (lastTapIdx === i);
            if (isDouble) {
                clearTimeout(singleTapTimer);
                lastTapTime = 0; lastTapIdx = -1;
                if (spliceMode || addCutMode) {
                    showStatus(addCutMode ? "Тап = выбрать место." : "Выйдите из режима настройки.");
                    return;
                }
                if (span.classList.contains("hidden-segment")) unhideSegment(w);
                else hideSegment(w);
            } else {
                lastTapTime = now; lastTapIdx = i;
                selectWord(i);
                seekTo(w.start);
                singleTapTimer = setTimeout(() => {
                    lastTapTime = 0; lastTapIdx = -1;
                    if (addCutMode && w.type !== "pause") { openAddCutSheet(i); return; }
                    if (spliceMode && span.classList.contains("splice-tappable")) {
                        const group = findGroupForWord(w);
                        if (group) openSpliceSheet(group);
                    }
                }, DOUBLE_TAP_MS);
            }
        });
        container.appendChild(span);
    });
}

function selectWord(idx) {
    $$(".word.selected").forEach((el) => el.classList.remove("selected"));
    const el = $(`.word[data-index="${idx}"]`);
    if (el) el.classList.add("selected");
}

function findGroupForWord(w) {
    for (const g of lastGroups) {
        if (w.start >= g.raw_start - 0.01 && w.end <= g.raw_end + 0.01) return g;
    }
    return null;
}

function applyMarkers() {
    $$(".word").forEach((el) => {
        el.classList.remove("filler", "pause", "repeat", "manual-pause");
        const w = words[el.dataset.index];
        if (w.type === "pause" && w.source === "manual") el.classList.add("manual-pause");
        for (const m of markers) {
            if (w.start >= m.start - 0.05 && w.end <= m.end + 0.05) el.classList.add(m.type);
        }
    });
}

function refreshLayers() {
    applyMarkers();
    updateHiddenDisplay();
    updateSpliceTappable();
}

// ============ Hide / Unhide ============

function hideSegment(w) {
    hiddenSegments.push({ start: w.start, end: w.end, type: w.type || "word" });
    lastGroups = []; updateHiddenDisplay(); markDirty();
}
function unhideSegment(w) {
    hiddenSegments = hiddenSegments.filter((s) => !(s.start === w.start && s.end === w.end));
    lastGroups = []; updateHiddenDisplay(); closeSpliceSheet(); markDirty();
}
function updateHiddenDisplay() {
    $$(".word").forEach((el) => {
        const w = words[el.dataset.index];
        const isHidden = hiddenSegments.some((s) => s.start === w.start && s.end === w.end);
        el.classList.toggle("hidden-segment", isHidden);
        el.classList.remove("splice-tappable");
    });
}

// ============ Bottom Sheet — Splice Editor ============

function openSpliceSheet(group) {
    activeSpliceGroup = group;
    const gap = round3(group.raw_end - group.raw_start);
    const gapMs = Math.round(gap * 1000);
    let pct = getAdj(group);
    if (pct === undefined) pct = 100;

    const left = group.left_anchor ? `"${group.left_anchor.word}"` : "...";
    const right = group.right_anchor ? `"${group.right_anchor.word}"` : "...";
    $("#sheet-title").textContent = `${left} ← ${gapMs}мс → ${right}`;

    slider.value = pct;
    updateSliderLabel(pct, gap);

    $("#splice-overlay").classList.remove("hidden");
    $("#splice-sheet").classList.remove("hidden");

    // Capture frames
    updateFrames();
}

function closeSpliceSheet() {
    activeSpliceGroup = null;
    $("#splice-overlay").classList.add("hidden");
    $("#splice-sheet").classList.add("hidden");
    const audio = $("#splice-audio");
    audio.pause(); audio.src = "";
}

function updateSliderLabel(pct, gap) {
    const el = $("#sheet-slider-value");
    if (!gap && activeSpliceGroup) gap = round3(activeSpliceGroup.raw_end - activeSpliceGroup.raw_start);
    if (!gap) { el.textContent = `${pct}%`; return; }
    const maxRemovable = Math.max(0, gap - MIN_SAFE_GAP);
    const removed = maxRemovable * pct / 100;
    const remaining = round3(gap - removed);
    el.textContent = `Убрано ${Math.round(removed * 1000)} мс, осталось ${Math.round(remaining * 1000)} мс`;
}

$("#sheet-close").addEventListener("click", closeSpliceSheet);
$("#splice-overlay").addEventListener("click", closeSpliceSheet);

let frameDebounce = null;
slider.addEventListener("input", () => {
    if (!activeSpliceGroup) return;
    const pct = parseInt(slider.value);
    setAdj(activeSpliceGroup, pct);
    updateSliderLabel(pct);
    // Debounce frame captures — seek is expensive
    clearTimeout(frameDebounce);
    frameDebounce = setTimeout(updateFrames, 200);
});

$("#sheet-reset").addEventListener("click", () => {
    if (!activeSpliceGroup) return;
    setAdj(activeSpliceGroup, 100);
    slider.value = 100;
    updateSliderLabel(100);
    updateFrames();
});

$("#sheet-listen").addEventListener("click", async () => {
    if (!activeSpliceGroup || !videoId) return;
    const btn = $("#sheet-listen");
    btn.disabled = true; btn.textContent = "Загрузка...";
    try {
        const res = await fetch("/splice-preview", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                video_id: videoId,
                hidden_segments: hiddenSegments,
                words,
                cut_adjustments: buildAdjList(),
                cut_id: activeSpliceGroup.cut_id,
            }),
        });
        if (!res.ok) throw new Error((await res.json()).detail || "Preview failed");
        const data = await res.json();
        const audio = $("#splice-audio");
        audio.src = data.url; audio.play();
    } catch (e) { showStatus("Ошибка: " + e.message); }
    finally { btn.disabled = false; btn.textContent = "▶ Прослушать склейку"; }
});

$("#sheet-done").addEventListener("click", async () => {
    const btn = $("#sheet-done");
    btn.disabled = true; btn.textContent = "Рендеринг...";
    try {
        const url = await doExport();
        if (!url) return;
        lastExportUrl = url;
        resultPlayer.src = url;
        $("#result-section").classList.remove("hidden");
        showStatus("Пересобрано.");
        closeSpliceSheet();
    } catch (e) { showStatus("Ошибка: " + e.message); }
    finally { btn.disabled = false; btn.textContent = "Готово"; }
});

// ============ Util ============

function showStatus(msg) {
    const el = $("#status");
    el.textContent = msg;
    el.classList.remove("hidden");
}
