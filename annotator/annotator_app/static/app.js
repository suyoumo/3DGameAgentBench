const API = '';
let previewOrigin = `${window.location.protocol}//${window.location.hostname}:8401`;
const knownAnnotatorNames = new Set();
let committedAnnotatorName = '';
const TURN_LABEL = { build: '构建', add: '加需求', modify: '改需求', remove: '撤需求' };
const GROUP_LABEL = { new: '新增', regression: '回归', absence: '缺席', suggested: '💡 建议新增' };

function esc(value) {
    if (!value) return '';
    return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
async function loadAnnotatorCandidates() {
    try {
        const payload = await annotationJson(`${API}/api/annotation/annotators`);
        knownAnnotatorNames.clear(); (payload.annotators || []).forEach(name => knownAnnotatorNames.add(name));
        document.getElementById('annotation-annotator-candidates').innerHTML = [...knownAnnotatorNames].map(name => `<option value="${esc(name)}"></option>`).join('');
    } catch (_) { /* suggestions are optional */ }
}
async function loadRuntimeConfig() {
    try {
        const response = await fetch(`${API}/api/runtime-config`);
        if (!response.ok) return;
        const config = await response.json();
        if (config.preview_origin) previewOrigin = config.preview_origin;
        else if (config.preview_port) previewOrigin = `${window.location.protocol}//${window.location.hostname}:${config.preview_port}`;
    } catch (error) {
        console.warn('Using default preview origin:', error);
    }
}
function previewUrl(path) {
    return path ? new URL(path, `${previewOrigin}/`).href : '';
}

// --- Manual Annotation -----------------------------------------------------
const annotationState = {
    packs: [], pack: null, task: null, model: null, round: null,
    verdicts: new Map(), evidence: new Map(), clips: new Map(), sessionEvidence: [],
    activePoint: null, activeSessionVideoId: null, editingClipId: null, noteTimers: new Map(),
    subjective: null, subjectiveTimer: null, subjectiveEvidenceOptions: [],
    exportTaskProgress: [], exportSelectedTasks: new Set(),
};
const annotationEls = {
    pack: document.getElementById('annotation-pack'),
    task: document.getElementById('annotation-task'),
    model: document.getElementById('annotation-model'),
    rounds: document.getElementById('annotation-rounds'),
    points: document.getElementById('annotation-points'),
    preview: document.getElementById('annotation-preview'),
    status: document.getElementById('annotation-status'),
    annotator: document.getElementById('annotation-annotator'),
    sessionList: document.getElementById('annotation-session-list'),
    sessionSummary: document.getElementById('annotation-session-summary'),
    clipEditor: document.getElementById('annotation-clip-editor'),
    sessionPlayer: document.getElementById('annotation-session-player'),
    clipStart: document.getElementById('annotation-clip-start'),
    clipEnd: document.getElementById('annotation-clip-end'),
    clipNote: document.getElementById('annotation-clip-note'),
    clipTarget: document.getElementById('annotation-clip-target'),
    filmstripScroll: document.getElementById('annotation-filmstrip-scroll'),
    filmstripTrack: document.getElementById('annotation-filmstrip-track'),
    filmstripSelection: document.getElementById('annotation-filmstrip-selection'),
    filmstripProgress: document.getElementById('annotation-filmstrip-progress'),
    inputDensity: document.getElementById('annotation-input-density'),
    rangeLabel: document.getElementById('annotation-range-label'),
};
const sessionFilmstripCache = new Map();
let recorderState = {recording: false, recorder_state: 'inactive', recording_mode: null, elapsed_ms: 0};
const failedEvidenceUploads = new Map();
let pendingEvidenceUploadCount = 0;
annotationEls.annotator.value = localStorage.getItem('arena-annotation-annotator') || '';
committedAnnotatorName = annotationEls.annotator.value.trim();
const annotationPopups = new Map();
const ANNOTATION_VIEWPORT_KEY = 'arena-annotation-viewport-v1';
const ANNOTATION_LAST_POSITION_KEY = 'arena-annotation-last-position-v1';
const VIEWPORT_PRESETS = {
    small: {width: 640, height: 360},
    medium: {width: 960, height: 540},
    large: {width: 1280, height: 720},
    fluid: {width: null, height: 720},
};
let viewportPreference = (() => {
    try {
        const value = JSON.parse(localStorage.getItem(ANNOTATION_VIEWPORT_KEY) || '{}');
        return VIEWPORT_PRESETS[value.preset] ? value : {preset: 'medium', height: 540};
    } catch (_) {
        return {preset: 'medium', height: 540};
    }
})();

function trustedPreviewOrigin() {
    try { return new URL(previewOrigin).origin; } catch (_) { return ''; }
}
function notifyGameResize() {
    const iframe = document.getElementById('annotation-game-frame');
    if (iframe?.contentWindow) iframe.contentWindow.postMessage({type: 'annotation-viewport-resized'}, trustedPreviewOrigin());
}
function saveViewportPreference() {
    localStorage.setItem(ANNOTATION_VIEWPORT_KEY, JSON.stringify(viewportPreference));
}
function applyViewportPreference(preset = viewportPreference.preset, height = null) {
    const choice = VIEWPORT_PRESETS[preset] || VIEWPORT_PRESETS.medium;
    const main = document.querySelector('.annotation-main');
    const shell = document.getElementById('annotation-game-shell');
    viewportPreference = {preset, height: Math.max(240, Number(height ?? choice.height))};
    main.dataset.fluid = String(preset === 'fluid');
    if (choice.width) main.style.setProperty('--annotation-game-width', `${choice.width}px`);
    else main.style.removeProperty('--annotation-game-width');
    shell.dataset.size = preset;
    shell.style.setProperty('--annotation-game-height', `${viewportPreference.height}px`);
    document.querySelectorAll('[data-size]').forEach(button => button.classList.toggle('active', button.dataset.size === preset));
    saveViewportPreference();
    requestAnimationFrame(notifyGameResize);
}
function initializeViewportControls() {
    applyViewportPreference();
    document.querySelectorAll('[data-size]').forEach(button => button.addEventListener('click', () => {
        const preset = button.dataset.size;
        applyViewportPreference(preset, VIEWPORT_PRESETS[preset].height);
    }));
    const shell = document.getElementById('annotation-game-shell');
    const handle = document.getElementById('annotation-resize-handle');
    handle.addEventListener('pointerdown', event => {
        event.preventDefault();
        const startY = event.clientY;
        const startHeight = shell.getBoundingClientRect().height - handle.offsetHeight;
        shell.classList.add('resizing');
        document.body.style.userSelect = 'none';
        try { handle.setPointerCapture(event.pointerId); } catch (_) { /* synthetic events may not own the pointer */ }
        const move = moveEvent => {
            viewportPreference.height = Math.max(240, Math.min(window.innerHeight * 1.5, startHeight + moveEvent.clientY - startY));
            shell.style.setProperty('--annotation-game-height', `${Math.round(viewportPreference.height)}px`);
            notifyGameResize();
        };
        const finish = finishEvent => {
            if (finishEvent?.clientY !== undefined) move(finishEvent);
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', finish);
            window.removeEventListener('pointercancel', finish);
            shell.classList.remove('resizing');
            document.body.style.userSelect = '';
            saveViewportPreference();
            notifyGameResize();
        };
        window.addEventListener('pointermove', move);
        window.addEventListener('pointerup', finish);
        window.addEventListener('pointercancel', finish);
    });
    document.getElementById('annotation-fullscreen-btn').addEventListener('click', async () => {
        const main = document.querySelector('.annotation-main');
        try {
            if (document.fullscreenElement === main) await document.exitFullscreen();
            else await main.requestFullscreen();
        } catch (error) { annotationStatus(`无法进入全屏：${error.message}`, true); }
    });
    document.addEventListener('fullscreenchange', () => {
        document.getElementById('annotation-fullscreen-btn').textContent = document.fullscreenElement ? '退出全屏' : '⛶ 全屏';
        requestAnimationFrame(notifyGameResize);
    });
}

function showPersistentError(text) {
    const stack = document.getElementById('annotation-toast-stack');
    const toast = document.createElement('div'); toast.className = 'annotation-toast';
    toast.innerHTML = `<span>${esc(text)}</span><button type="button">关闭</button>`;
    toast.querySelector('button').addEventListener('click', () => toast.remove()); stack.appendChild(toast);
}
function annotationStatus(text, bad = false) {
    annotationEls.status.textContent = text;
    annotationEls.status.classList.toggle('error', bad);
    if (bad) showPersistentError(text);
}
function subjectiveLooksComplete(data = annotationState.subjective || {}) {
    return SUBJECTIVE_DIMENSIONS.every(([key]) => String(data.dimensions?.[key]?.reason || '').trim())
        && (annotationState.task?.models || []).every(model => data.screenshots?.[model.model_build])
        && Boolean(data.conclusion?.best_model && String(data.conclusion?.best_reason || '').trim());
}
function updateWorkflowSteps() {
    const named = Boolean(annotationAnnotator());
    const selected = Boolean(annotationState.pack && annotationState.task && annotationState.model);
    const objectiveRows = annotationState.exportTaskProgress || [];
    const currentProgress = objectiveRows.find(row => row.task_id === annotationState.task?.task_id);
    const objectiveDone = selected && currentProgress?.total > 0 && currentProgress.evaluated === currentProgress.total;
    const subjectiveDone = selected && subjectiveLooksComplete();
    const current = !named ? 1 : !selected ? 2 : !objectiveDone ? 3 : !subjectiveDone ? 4 : 5;
    document.querySelectorAll('#annotation-workflow-steps [data-step]').forEach(item => {
        const step = Number(item.dataset.step); item.classList.toggle('current', step === current); item.classList.toggle('done', step < current);
        item.querySelector('b').textContent = step < current ? '✓' : String(step);
    });
    const text = !named ? '下一步：填写标注员姓名。'
        : !selected ? '下一步：导入或选择题目，再选择模型。'
        : !objectiveDone ? '下一步：按右侧轮次顺序完成客观评分。'
        : !subjectiveDone ? '客观评分已完成，下一步：填写本题主观评分。'
        : '客观与主观评分已完成，可以检查导出范围并交付。';
    document.getElementById('annotation-next-step').textContent = text;
}
annotationEls.annotator.addEventListener('input', updateWorkflowSteps);
function annotationAnnotator(required = false) {
    const name = annotationEls.annotator.value.trim();
    if (required && !name) {
        annotationStatus('请先填写标注员姓名。', true);
        annotationEls.annotator.focus();
    }
    return name;
}
async function annotationJson(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) {
        let message = `${response.status} ${response.statusText}`;
        try { message = (await response.json()).detail || message; } catch (_) { /* non-JSON response */ }
        throw new Error(message);
    }
    return response.json();
}
function annotationKey(roundPosition, pointId) { return `${roundPosition}\u0000${pointId}`; }
function draftNoteStorageKey(roundPosition, pointId) {
    return `arena-annotation-note-draft-v1:${annotationState.pack?.id || ''}:${annotationState.task?.task_id || ''}:${annotationState.model?.model_build || ''}:${roundPosition}:${pointId}:${annotationAnnotator()}`;
}
function loadNoteDraft(roundPosition, pointId) {
    try { return JSON.parse(localStorage.getItem(draftNoteStorageKey(roundPosition, pointId)) || 'null'); }
    catch (_) { return null; }
}
function saveNoteDraft(roundPosition, pointId, value) {
    localStorage.setItem(draftNoteStorageKey(roundPosition, pointId), JSON.stringify(value));
}
function clearNoteDraft(roundPosition, pointId) { localStorage.removeItem(draftNoteStorageKey(roundPosition, pointId)); }
function exportScopeStorageKey() {
    if (!annotationState.pack) return '';
    return `arena-annotation-export-scope-v1:${annotationState.pack.id}:${annotationAnnotator()}`;
}
function selectedExportTaskIds() {
    return (annotationState.pack?.tasks || [])
        .map(task => task.task_id)
        .filter(taskId => annotationState.exportSelectedTasks.has(taskId));
}
function updateExportControls() {
    const selected = selectedExportTaskIds();
    const total = annotationState.pack?.tasks.length || 0;
    document.getElementById('annotation-export-count').textContent = total
        ? `将导出 ${selected.length} / ${total} 题` : '请选择数据包';
    const disabled = !annotationState.pack || !annotationAnnotator() || selected.length === 0;
    document.getElementById('annotation-export-btn').disabled = disabled;
    document.getElementById('annotation-export-bundle-btn').disabled = disabled;
    if (total && selected.length === 0) {
        document.getElementById('annotation-export-scope-hint').textContent = '请至少选择一个题目';
    }
}
function persistExportSelection() {
    const key = exportScopeStorageKey();
    if (key) localStorage.setItem(key, JSON.stringify(selectedExportTaskIds()));
}
function renderExportTaskScope() {
    const list = document.getElementById('annotation-export-task-list');
    const progressByTask = new Map(annotationState.exportTaskProgress.map(row => [row.task_id, row]));
    list.innerHTML = (annotationState.pack?.tasks || []).map(task => {
        const progress = progressByTask.get(task.task_id) || {evaluated: 0, total: 0};
        return `<label class="annotation-export-task" title="${esc(task.task_id)}">
            <input type="checkbox" value="${esc(task.task_id)}" ${annotationState.exportSelectedTasks.has(task.task_id) ? 'checked' : ''}>
            <span>${esc(task.title || task.task_id)}</span><small>${progress.evaluated}/${progress.total} 已评</small>
        </label>`;
    }).join('') || '<span class="loading">请选择数据包。</span>';
    list.querySelectorAll('input[type="checkbox"]').forEach(input => input.addEventListener('change', () => {
        if (input.checked) annotationState.exportSelectedTasks.add(input.value);
        else annotationState.exportSelectedTasks.delete(input.value);
        persistExportSelection();
        updateExportControls();
    }));
    updateExportControls();
}
async function refreshExportTaskScope() {
    if (!annotationState.pack) {
        annotationState.exportTaskProgress = [];
        annotationState.exportSelectedTasks.clear();
        renderExportTaskScope();
        return;
    }
    const annotator = annotationAnnotator();
    const taskIds = annotationState.pack.tasks.map(task => task.task_id);
    if (!annotator) {
        annotationState.exportTaskProgress = annotationState.pack.tasks.map(task => ({
            task_id: task.task_id, evaluated: 0,
            total: task.models.reduce((sum, model) => sum + model.rounds.reduce((roundSum, round) => roundSum + round.scoring_points.length, 0), 0),
        }));
        annotationState.exportSelectedTasks = new Set(taskIds);
        document.getElementById('annotation-export-scope-hint').textContent = '填写标注员姓名后显示每题实际完成度';
        renderExportTaskScope();
        return;
    }
    try {
        const query = new URLSearchParams({pack: annotationState.pack.id, annotator});
        const payload = await annotationJson(`${API}/api/annotation/progress/tasks?${query}`);
        annotationState.exportTaskProgress = payload.tasks;
        const storageKey = exportScopeStorageKey();
        const savedRaw = localStorage.getItem(storageKey);
        if (savedRaw !== null) {
            let saved = [];
            try { saved = JSON.parse(savedRaw); } catch (_) { saved = []; }
            annotationState.exportSelectedTasks = new Set(saved.filter(taskId => taskIds.includes(taskId)));
            document.getElementById('annotation-export-scope-hint').textContent = '已恢复上次选择';
        } else {
            const started = payload.tasks.filter(row => row.evaluated > 0).map(row => row.task_id);
            annotationState.exportSelectedTasks = new Set(started.length ? started : taskIds);
            document.getElementById('annotation-export-scope-hint').textContent = started.length
                ? '默认只选已开始评分的题目' : '尚无已评题目，已默认全选';
        }
        renderExportTaskScope();
    } catch (error) {
        annotationStatus(`导出范围读取失败：${error.message}`, true);
    }
}
const UNKNOWN_NOTE_CATEGORIES = ['评估点设计不合理', '评估点无法人评', '资源/资产加载问题导致无法判定', '其他'];
const LOW_INFORMATION_NOTES = new Set(['差','不行','不好','无','na','n/a','ok','呵呵','垃圾','low','bad','poor','weak','no','nope','none','-','。','、']);
function substantiveAnnotationNote(note) {
    const text = String(note || '').trim();
    if ([...text].length < 10) return false;
    const folded = text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
    return !LOW_INFORMATION_NOTES.has(folded) && folded.length > 0;
}
function objectiveScoreText(score) {
    if (!score) return '暂无分数';
    if (!score.denominator) return `无法计算（${score.unknown} 个点全部无法判断）`;
    const numerator = Number.isInteger(score.numerator) ? score.numerator : Number(score.numerator).toFixed(1);
    return `${numerator}/${score.denominator}（还有 ${score.unevaluated} 点未评；无法判断 ${score.unknown} 点）`;
}
function annotationVerdictComplete(row, pointKey) {
    if (!row) return false;
    if (row.verdict === 'pass') return true;
    if (!substantiveAnnotationNote(row.note)) return false;
    if (row.verdict === 'unknown') return UNKNOWN_NOTE_CATEGORIES.includes(row.note_category);
    if (['partial', 'fail'].includes(row.verdict)) return (annotationState.evidence.get(pointKey) || []).some(item => ['screenshot','video','inputlog'].includes(item.kind)) || (annotationState.clips.get(pointKey) || []).length > 0;
    return false;
}
function annotationContext() {
    return {
        pack_id: annotationState.pack?.id || '', task_id: annotationState.task?.task_id || '',
        model_build: annotationState.model?.model_build || '',
        round_position: annotationState.round?.position ?? 0,
        scoring_point_id: annotationState.activePoint || '',
    };
}
function annotationPopupPayload() {
    const round = annotationState.round;
    return {
        type: 'annotation-popup-bind',
        context: annotationContext(),
        identity: {
            task_title: annotationState.task?.title || '',
            adapter_id: annotationState.model?.adapter_id || '',
            round_number: round?.number || 0,
            prompt: round?.prompt || '',
        },
        annotator_name: annotationAnnotator(),
        scoring_points: round?.scoring_points || [],
        active_point: round?.scoring_points.find(point => point.point_id === annotationState.activePoint) || null,
        verdicts: round ? round.scoring_points.map(point => annotationState.verdicts.get(annotationKey(round.position, point.point_id))).filter(Boolean) : [],
        evidence: round ? round.scoring_points.flatMap(point => annotationState.evidence.get(annotationKey(round.position, point.point_id)) || []) : [],
        clips: round ? round.scoring_points.flatMap(point => annotationState.clips.get(annotationKey(round.position, point.point_id)) || []) : [],
        session_evidence: annotationState.sessionEvidence.filter(item => item.round_position === round?.position),
    };
}
function bindAnnotationRecorder() {
    const iframe = document.getElementById('annotation-game-frame');
    if (iframe?.contentWindow) iframe.contentWindow.postMessage({type: 'annotation-bind', context: annotationContext()}, trustedPreviewOrigin());
}
function focusAnnotationGame() {
    const iframe = document.getElementById('annotation-game-frame');
    if (!iframe) return;
    document.activeElement?.blur?.();
    iframe.focus({preventScroll: true});
    iframe.contentWindow?.focus();
    document.getElementById('annotation-focus-game').hidden = true;
}
function sendRecorderCommand(action) {
    const iframe = document.getElementById('annotation-game-frame');
    if (!iframe?.contentWindow) return annotationStatus('请先加载游戏。', true);
    iframe.contentWindow.postMessage({type: 'annotation-recorder-command', action}, trustedPreviewOrigin());
    focusAnnotationGame();
}
async function guardActiveRecording(actionLabel) {
    if (!recorderState.recording) return true;
    const shouldSave = window.confirm(`正在录制，${actionLabel}会丢失当前录像。是否先停止并保存后继续？`);
    if (!shouldSave) return false;
    sendRecorderCommand(recorderState.recording_mode === 'session' ? 'session' : 'record');
    const deadline = Date.now() + 120000;
    while ((recorderState.recording || pendingEvidenceUploadCount > 0) && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 100));
    }
    if (recorderState.recording || pendingEvidenceUploadCount > 0) {
        annotationStatus('停止或上传录像超时，已取消切换；请重试或使用“重试失败上传”。', true);
        return false;
    }
    return true;
}
function renderRecorderDock() {
    const dock = document.getElementById('annotation-recorder-dock');
    const loaded = Boolean(document.getElementById('annotation-game-frame'));
    const record = dock.querySelector('[data-recorder-command="record"]');
    const session = dock.querySelector('[data-recorder-command="session"]');
    const pause = dock.querySelector('[data-recorder-command="pause"]');
    const shot = dock.querySelector('[data-recorder-command="shot"]');
    const manualShot = document.getElementById('annotation-manual-shot-btn');
    record.disabled = !loaded || recorderState.recording_mode === 'session';
    session.disabled = !loaded || recorderState.recording_mode === 'point';
    shot.disabled = !loaded || !annotationState.activePoint;
    manualShot.disabled = !annotationState.activePoint;
    document.getElementById('annotation-evidence-target').textContent = `当前取证目标：${annotationState.activePoint || '请先选择评分点'}`;
    record.textContent = recorderState.recording_mode === 'point' ? '停止单点评分录制' : '开始单点评分录制';
    session.textContent = recorderState.recording_mode === 'session' ? '停止整场录制' : '开始整场录制';
    pause.hidden = !recorderState.recording; pause.disabled = !recorderState.recording;
    pause.textContent = recorderState.recorder_state === 'paused' ? '继续' : '暂停';
    dock.querySelector('[data-recorder-status]').textContent = recorderState.recording
        ? `${recorderState.recorder_state === 'paused' ? '已暂停' : '录制中'} · ${(recorderState.elapsed_ms / 1000).toFixed(1)} 秒`
        : loaded ? `当前绑定评分点：${annotationState.activePoint || '请先在右侧选择评分点'}` : '加载游戏后可录制；工具条不会遮挡游戏画面。';
}
function bindAnnotationPopup(target) {
    if (!target || target.closed) return;
    const session = annotationPopupPayload();
    annotationPopups.set(target, session);
    target.postMessage(session, trustedPreviewOrigin());
}
function bindAllAnnotationPopups() {
    for (const popup of annotationPopups.keys()) bindAnnotationPopup(popup);
}
function persistAnnotationPosition() {
    if (!annotationState.pack || !annotationState.task || !annotationState.model || !annotationState.round) return;
    localStorage.setItem(ANNOTATION_LAST_POSITION_KEY, JSON.stringify({
        pack_id: annotationState.pack.id, task_id: annotationState.task.task_id,
        model_build: annotationState.model.model_build, round_position: annotationState.round.position,
        title: annotationState.task.title, adapter_id: annotationState.model.adapter_id, round_number: annotationState.round.number,
    }));
    updateTaskNavigation();
}
function updateTaskNavigation() {
    const tasks = annotationState.pack?.tasks || [];
    const index = tasks.findIndex(task => task.task_id === annotationState.task?.task_id);
    document.getElementById('annotation-task-position').textContent = index >= 0 ? `第 ${index + 1}/${tasks.length} 题` : '尚未选择题目';
    document.getElementById('annotation-prev-task').disabled = index <= 0;
    document.getElementById('annotation-next-task').disabled = index < 0 || index >= tasks.length - 1;
}
function annotationArtifactUrl(record = true, popup = false) {
    if (!annotationState.round) return '';
    const url = new URL(previewUrl(annotationState.round.artifact_url));
    if (record) {
        const ctx = annotationContext();
        url.searchParams.set('record', '1');
        url.searchParams.set('pack', ctx.pack_id);
        url.searchParams.set('task', ctx.task_id);
        url.searchParams.set('model', ctx.model_build);
        url.searchParams.set('round', String(ctx.round_position));
        url.searchParams.set('point', ctx.scoring_point_id);
        url.searchParams.set('control_origin', window.location.origin);
        if (popup) url.searchParams.set('popup', '1');
    }
    return url.href;
}

async function loadAnnotationPacks(selectPackId = null) {
    try {
        annotationState.packs = await annotationJson(`${API}/api/annotation/packs`);
        const previous = selectPackId || annotationEls.pack.value;
        annotationEls.pack.innerHTML = '<option value="">请选择</option>' + annotationState.packs.map(pack =>
            `<option value="${esc(pack.id)}">${esc(pack.original_filename)} · ${pack.task_count} 题</option>`).join('');
        if (previous && annotationState.packs.some(pack => pack.id === previous)) annotationEls.pack.value = previous;
        document.getElementById('annotation-delete-pack').disabled = !annotationEls.pack.value && annotationState.packs.length === 0;
        if (annotationEls.pack.value) await loadAnnotationPack(annotationEls.pack.value);
        else if (annotationState.packs.length === 1) {
            annotationEls.pack.value = annotationState.packs[0].id;
            await loadAnnotationPack(annotationState.packs[0].id);
        }
        document.getElementById('annotation-delete-pack').disabled = !annotationEls.pack.value;
        annotationStatus(annotationState.packs.length ? `已发现 ${annotationState.packs.length} 个数据包` : '尚未导入数据包');
    } catch (error) { annotationStatus(`加载数据包失败：${error.message}`, true); }
}
async function loadAnnotationPack(packId) {
    if (!packId) return resetAnnotationSelection();
    try {
        annotationState.pack = await annotationJson(`${API}/api/annotation/packs/${encodeURIComponent(packId)}`);
        annotationEls.task.innerHTML = annotationState.pack.tasks.map(task =>
            `<option value="${esc(task.task_id)}">${esc(task.title)}</option>`).join('');
        await selectAnnotationTask(annotationState.pack.tasks[0]?.task_id || '');
        await refreshExportTaskScope();
    } catch (error) { annotationStatus(`加载数据包详情失败：${error.message}`, true); }
}
function resetAnnotationSelection() {
    Object.assign(annotationState, {pack: null, task: null, model: null, round: null, activePoint: null});
    annotationEls.task.innerHTML = '<option value="">请选择</option>';
    annotationEls.model.innerHTML = '<option value="">请选择</option>';
    annotationEls.rounds.innerHTML = '';
    annotationEls.points.innerHTML = '<p class="loading">请选择轮次。</p>';
    resetAnnotationPreview();
    annotationState.exportTaskProgress = [];
    annotationState.exportSelectedTasks.clear();
    renderExportTaskScope();
    updateWorkflowSteps();
}
async function selectAnnotationTask(taskId) {
    annotationState.task = annotationState.pack?.tasks.find(task => task.task_id === taskId) || null;
    if (!annotationState.task) return;
    annotationEls.task.value = taskId;
    annotationEls.model.innerHTML = annotationState.task.models.map(model =>
        `<option value="${esc(model.model_build)}">${esc(model.adapter_id)} · ${esc(model.model_build)}</option>`).join('');
    await selectAnnotationModel(annotationState.task.models[0]?.model_build || '');
    await loadAnnotationSubjective();
    updateWorkflowSteps();
}
async function selectAnnotationModel(modelBuild) {
    annotationState.model = annotationState.task?.models.find(model => model.model_build === modelBuild) || null;
    if (!annotationState.model) return;
    annotationState.round = null;
    annotationState.activePoint = null;
    resetAnnotationPreview();
    annotationEls.model.value = modelBuild;
    await loadAnnotationVerdicts();
    renderAnnotationRounds();
    selectAnnotationRound(annotationState.model.rounds[0]?.position);
    await updateAnnotationProgress();
}
function renderAnnotationRounds() {
    if (!annotationState.model) { annotationEls.rounds.innerHTML = ''; return; }
    annotationEls.rounds.innerHTML = '<h3>轮次</h3>' + annotationState.model.rounds.map(round => {
        const done = round.scoring_points.filter(point => {
            const key = annotationKey(round.position, point.point_id);
            return annotationVerdictComplete(annotationState.verdicts.get(key), key);
        }).length;
        return `<button class="annotation-round-btn ${annotationState.round?.position === round.position ? 'active' : ''}" data-position="${round.position}">
            <span>第 ${round.number} 轮 · ${esc(TURN_LABEL[round.turn_type] || round.turn_type)}</span><small>${done}/${round.scoring_points.length}</small>
        </button>`;
    }).join('');
    annotationEls.rounds.querySelectorAll('.annotation-round-btn').forEach(button =>
        button.addEventListener('click', async () => {
            if (!await guardActiveRecording('切换轮次')) return;
            selectAnnotationRound(Number(button.dataset.position));
            await loadAnnotationGame();
        }));
}
function selectAnnotationRound(position) {
    const previousPosition = annotationState.round?.position;
    annotationState.round = annotationState.model?.rounds.find(round => round.position === position) || null;
    if (!annotationState.round) return;
    annotationState.activePoint = null;
    renderAnnotationRounds();
    renderAnnotationPoints();
    const promptText = annotationState.round.prompt || '本轮未提供原始需求文本。';
    document.getElementById('annotation-round-prompt-text').textContent = promptText;
    const copyBtn = document.getElementById('annotation-prompt-copy-btn');
    if (copyBtn) copyBtn.disabled = !annotationState.round.prompt;
    const suggestPanel = document.getElementById('annotation-suggest-panel');
    if (suggestPanel) suggestPanel.hidden = true;
    if (previousPosition !== position) { resetAnnotationPreview(); closeClipEditor(); }
    renderSessionPanel();
    const title = `${annotationState.task.title} · ${annotationState.model.adapter_id} · 第 ${annotationState.round.number} 轮`;
    document.getElementById('annotation-preview-title').textContent = title;
    document.getElementById('annotation-load-btn').disabled = false;
    document.getElementById('annotation-open-btn').disabled = false;
    document.getElementById('annotation-fullscreen-btn').disabled = false;
    persistAnnotationPosition();
}
function formatAnnotationTime(ms) {
    const seconds = Math.max(0, Math.floor(Number(ms || 0) / 1000));
    return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}
function formatAnnotationSize(bytes) {
    const value = Number(bytes || 0);
    return value >= 1024 * 1024 ? `${(value / 1024 / 1024).toFixed(1)} MB` : `${(value / 1024).toFixed(1)} KB`;
}
function sessionPairs() {
    const rows = annotationState.sessionEvidence.filter(item => item.round_position === annotationState.round?.position);
    const logs = rows.filter(item => item.kind === 'session_inputlog');
    const usedLogs = new Set();
    return rows.filter(item => item.kind === 'session_video').sort((a, b) => new Date(a.created_at) - new Date(b.created_at)).map(video => {
        let inputlog = video.note?.startsWith('session_group:')
            ? logs.find(item => !usedLogs.has(item.id) && item.note === video.note)
            : null;
        if (!inputlog) inputlog = logs
            .filter(item => !usedLogs.has(item.id) && item.duration_ms === video.duration_ms)
            .sort((a, b) => Math.abs(new Date(a.created_at) - new Date(video.created_at)) - Math.abs(new Date(b.created_at) - new Date(video.created_at)))[0];
        if (inputlog) usedLogs.add(inputlog.id);
        return {video, inputlog};
    }).filter(pair => pair.inputlog);
}
function sessionReferences(videoId) {
    return [...annotationState.clips.values()].flat().filter(item => item.source_evidence_id === videoId);
}
function sessionNumber(videoId) {
    const index = sessionPairs().findIndex(pair => pair.video.id === videoId);
    return index < 0 ? '?' : String(index + 1).padStart(2, '0');
}
function currentSessionPair() {
    const pairs = sessionPairs();
    return pairs.find(pair => pair.video.id === annotationState.activeSessionVideoId) || pairs[0] || null;
}
function renderSessionPanel() {
    const pairs = sessionPairs();
    const totalBytes = pairs.reduce((sum, pair) => sum + Number(pair.video.size_bytes || 0) + Number(pair.inputlog.size_bytes || 0), 0);
    annotationEls.sessionSummary.textContent = pairs.length ? `${pairs.length} 条 · ${formatAnnotationSize(totalBytes)}` : '尚未录制';
    annotationEls.sessionList.innerHTML = pairs.length ? pairs.map((pair, index) => {
        const references = sessionReferences(pair.video.id);
        const points = new Set(references.map(item => item.scoring_point_id));
        return `<div class="annotation-session-choice ${references.length ? '' : 'unreferenced'}">
            <span>整场 ${String(index + 1).padStart(2, '0')} · ${formatAnnotationTime(pair.video.duration_ms)}${pair.video.size_bytes ? ` · ${formatAnnotationSize(pair.video.size_bytes)}` : ''} · ${points.size} 个评分点 / ${references.length} 个片段${references.length ? '' : ' · 未引用（默认不导出）'}</span>
            <button type="button" data-session="${esc(pair.video.id)}">胶片带选段</button>
            <button type="button" data-delete-session="${esc(pair.video.id)}">删除</button>
            <a class="annotation-download" href="${esc(pair.video.url)}?download=true" download>下载</a>
        </div>`;
    }).join('') : '<p class="annotation-no-evidence">停止整场录制后会显示在这里；同一轮可录多条。</p>';
    annotationEls.sessionList.querySelectorAll('[data-session]').forEach(button => button.addEventListener('click', () => openClipEditor(button.dataset.session)));
    annotationEls.sessionList.querySelectorAll('[data-delete-session]').forEach(button => button.addEventListener('click', () => deleteSession(button.dataset.deleteSession)));
    if (annotationEls.clipEditor.hidden) return;
    const pair = currentSessionPair();
    if (!pair) closeClipEditor();
}
function selectionDurationMs() {
    return Math.max(0, Math.round((Number(annotationEls.clipEnd.value) - Number(annotationEls.clipStart.value)) * 1000));
}
function syncFilmstripSelection() {
    const pair = currentSessionPair();
    const duration = Number(pair?.video.duration_ms || 0);
    if (!duration) return;
    const start = Math.max(0, Math.min(duration, Number(annotationEls.clipStart.value || 0) * 1000));
    const end = Math.max(start, Math.min(duration, Number(annotationEls.clipEnd.value || 0) * 1000));
    annotationEls.filmstripSelection.style.left = `${start / duration * 100}%`;
    annotationEls.filmstripSelection.style.width = `${(end - start) / duration * 100}%`;
    annotationEls.rangeLabel.textContent = `${formatAnnotationTime(start)}–${formatAnnotationTime(end)} · ${((end - start) / 1000).toFixed(1)} 秒`;
    updateClipSaveState();
}
function setSelectionMs(start, end) {
    const pair = currentSessionPair();
    const duration = Number(pair?.video.duration_ms || 0);
    const safeStart = Math.max(0, Math.min(duration, start));
    const safeEnd = Math.max(safeStart, Math.min(duration, end));
    annotationEls.clipStart.value = (safeStart / 1000).toFixed(1);
    annotationEls.clipEnd.value = (safeEnd / 1000).toFixed(1);
    syncFilmstripSelection();
}
function timelineMsFromPointer(event) {
    const pair = currentSessionPair();
    const rect = annotationEls.filmstripTrack.getBoundingClientRect();
    const x = event.clientX - rect.left;
    return Math.max(0, Math.min(Number(pair?.video.duration_ms || 0), x / rect.width * Number(pair?.video.duration_ms || 0)));
}
let filmstripDrag = null;
function beginFilmstripDrag(event) {
    if (!currentSessionPair()) return;
    const time = timelineMsFromPointer(event);
    const handle = event.target.dataset.handle;
    filmstripDrag = {mode: handle || 'range', anchor: time};
    if (filmstripDrag.mode === 'range') setSelectionMs(time, time);
    else if (filmstripDrag.mode === 'start') setSelectionMs(time, Number(annotationEls.clipEnd.value) * 1000);
    else setSelectionMs(Number(annotationEls.clipStart.value) * 1000, time);
    annotationEls.filmstripTrack.setPointerCapture?.(event.pointerId);
    event.preventDefault();
}
function moveFilmstripDrag(event) {
    if (!filmstripDrag) return;
    const time = timelineMsFromPointer(event);
    const start = Number(annotationEls.clipStart.value) * 1000;
    const end = Number(annotationEls.clipEnd.value) * 1000;
    if (filmstripDrag.mode === 'start') setSelectionMs(Math.min(time, end), end);
    else if (filmstripDrag.mode === 'end') setSelectionMs(start, Math.max(time, start));
    else setSelectionMs(Math.min(filmstripDrag.anchor, time), Math.max(filmstripDrag.anchor, time));
}
function endFilmstripDrag() { filmstripDrag = null; }
function renderFilmstrip(cache) {
    const selection = annotationEls.filmstripSelection;
    annotationEls.filmstripTrack.replaceChildren();
    for (let index = 0; index < cache.count; index += 1) {
        const frame = cache.frames[index];
        const element = document.createElement(frame ? 'img' : 'span');
        element.className = frame ? 'annotation-filmstrip-frame' : 'annotation-filmstrip-placeholder';
        if (frame) { element.src = frame; element.alt = `录像缩略图 ${index + 1}`; }
        annotationEls.filmstripTrack.appendChild(element);
    }
    annotationEls.filmstripTrack.appendChild(selection);
    const maxDensity = Math.max(1, ...cache.bins);
    annotationEls.inputDensity.innerHTML = cache.bins.map(value => `<i style="height:${Math.max(2, value / maxDensity * 100)}%" title="${value} 个输入事件"></i>`).join('');
    annotationEls.filmstripProgress.textContent = cache.error
        ? `抽帧失败：${cache.error}，请用下方播放器/时间输入`
        : cache.complete ? `${cache.frames.filter(Boolean).length} 张 · ${(cache.elapsed_ms / 1000).toFixed(1)} 秒 · 已缓存`
        : `正在抽帧 ${cache.frames.filter(Boolean).length}/${cache.count}…`;
    syncFilmstripSelection();
}
async function ensureFilmstrip(pair) {
    if (sessionFilmstripCache.has(pair.video.id)) {
        const cached = sessionFilmstripCache.get(pair.video.id);
        renderFilmstrip(cached);
        return cached.promise;
    }
    const count = Math.max(40, Math.min(80, Math.ceil(Number(pair.video.duration_ms || 0) / 5000)));
    const cache = {count, frames: Array(count).fill(null), bins: Array(count).fill(0), complete: false, error: '', elapsed_ms: 0, promise: null};
    sessionFilmstripCache.set(pair.video.id, cache);
    annotationEls.filmstripTrack.style.width = `${count * 128}px`;
    try {
        const input = await annotationJson(pair.inputlog.url);
        for (const event of input.events || []) {
            const index = Math.min(count - 1, Math.max(0, Math.floor(Number(event.t_ms || 0) / Number(pair.video.duration_ms || 1) * count)));
            cache.bins[index] += 1;
        }
    } catch (_) { /* density remains empty */ }
    renderFilmstrip(cache);
    cache.promise = (async () => {
        const started = performance.now();
        const video = document.createElement('video');
        video.preload = 'auto'; video.muted = true; video.src = pair.video.url;
        try {
            if (video.readyState < 1) await waitForVideoEvent(video, 'loadedmetadata');
            if (!Number.isFinite(video.duration)) { video.currentTime = 1e101; await waitForVideoEvent(video, 'timeupdate', 5000); }
            const canvas = document.createElement('canvas'); canvas.width = 128; canvas.height = 72;
            const context = canvas.getContext('2d');
            for (let index = 0; index < count; index += 1) {
                const targetTime = Math.max(0, Math.min(Number(pair.video.duration_ms) / 1000 - 0.02, index / Math.max(1, count - 1) * Number(pair.video.duration_ms) / 1000));
                if (Math.abs(video.currentTime - targetTime) > 0.002 || video.readyState < 2) {
                    video.currentTime = targetTime;
                    await waitForVideoEvent(video, 'seeked');
                }
                context.drawImage(video, 0, 0, 128, 72);
                cache.frames[index] = canvas.toDataURL('image/jpeg', 0.62);
                cache.elapsed_ms = performance.now() - started;
                if (annotationState.activeSessionVideoId === pair.video.id) renderFilmstrip(cache);
                await new Promise(resolve => requestAnimationFrame(resolve));
            }
            cache.complete = true;
        } catch (error) { cache.error = error.message; }
        cache.elapsed_ms = performance.now() - started;
        video.removeAttribute('src'); video.load();
        if (annotationState.activeSessionVideoId === pair.video.id) renderFilmstrip(cache);
        return cache;
    })();
    return cache.promise;
}
function openClipEditor(videoId, clip = null) {
    const pair = sessionPairs().find(item => item.video.id === videoId);
    if (!pair) return annotationStatus('找不到配套的整场录像和输入日志', true);
    annotationState.activeSessionVideoId = videoId;
    annotationState.editingClipId = clip?.id || null;
    annotationEls.sessionPlayer.src = pair.video.url;
    annotationEls.clipStart.value = ((clip?.start_ms || 0) / 1000).toFixed(1);
    annotationEls.clipEnd.value = ((clip?.end_ms || Math.min(pair.video.duration_ms || 0, 5000)) / 1000).toFixed(1);
    annotationEls.clipNote.value = clip?.note || '';
    annotationEls.clipEditor.hidden = false;
    annotationEls.filmstripTrack.style.width = `${Math.max(40, Math.min(80, Math.ceil(Number(pair.video.duration_ms || 0) / 5000))) * 128}px`;
    updateClipTarget();
    syncFilmstripSelection();
    ensureFilmstrip(pair);
}
function closeClipEditor() {
    annotationEls.clipEditor.hidden = true;
    annotationEls.sessionPlayer.pause();
    annotationEls.sessionPlayer.removeAttribute('src');
    annotationEls.sessionPlayer.load();
    annotationState.activeSessionVideoId = null;
    annotationState.editingClipId = null;
    document.getElementById('annotation-clip-save').dataset.saving = '0';
    document.getElementById('annotation-clip-save').textContent = '保存为当前评分点片段';
}
function clipSaveValidation() {
    const start = Number(annotationEls.clipStart.value) * 1000;
    const end = Number(annotationEls.clipEnd.value) * 1000;
    if (!annotationState.activePoint) return '请先选择右侧评分点';
    if (!currentSessionPair()) return '请先选择一条整场录像';
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return '终点必须晚于起点';
    if (end - start < 3000) return `片段至少 3 秒，当前 ${Math.max(0, (end - start) / 1000).toFixed(1)} 秒`;
    if (end > Number(currentSessionPair().video.duration_ms || 0)) return '终点超出整场录像时长';
    return '';
}
function updateClipSaveState(message = '', error = false) {
    const validation = clipSaveValidation();
    const target = document.getElementById('annotation-clip-save-status');
    const button = document.getElementById('annotation-clip-save');
    const finalMessage = message || validation || '区间有效，可以保存。';
    target.textContent = finalMessage; target.classList.toggle('error', error || Boolean(validation));
    button.disabled = Boolean(validation) || button.dataset.saving === '1';
    button.title = validation;
}
function updateClipTarget() {
    annotationEls.clipTarget.textContent = annotationState.activePoint ? `将保存到评分点：${annotationState.activePoint}` : '请先选择右侧评分点';
    updateClipSaveState();
}
function waitForVideoEvent(video, type, timeoutMs = 10000) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`${type} 超时`)), timeoutMs);
        video.addEventListener(type, () => { clearTimeout(timer); resolve(); }, {once: true});
        video.addEventListener('error', () => { clearTimeout(timer); reject(new Error('录像读取失败')); }, {once: true});
    });
}
async function captureClipFrame(startMs) {
    const video = annotationEls.sessionPlayer;
    try {
        if (video.readyState < 1) await waitForVideoEvent(video, 'loadedmetadata');
        if (!Number.isFinite(video.duration)) {
            video.currentTime = 1e101;
            await waitForVideoEvent(video, 'timeupdate', 5000);
        }
        video.currentTime = startMs / 1000;
        await waitForVideoEvent(video, 'seeked');
        const canvas = document.createElement('canvas');
        canvas.width = video.videoWidth; canvas.height = video.videoHeight;
        canvas.getContext('2d').drawImage(video, 0, 0);
        return await new Promise(resolve => canvas.toBlob(blob => resolve({blob, error: blob ? '' : '浏览器返回空截图'}), 'image/png'));
    } catch (error) {
        return {blob: null, error: error.message};
    }
}
async function saveClip() {
    const validation = clipSaveValidation();
    if (validation) { updateClipSaveState(validation, true); return; }
    const pair = currentSessionPair();
    const context = annotationContext();
    const button = document.getElementById('annotation-clip-save');
    button.dataset.saving = '1'; button.textContent = '正在保存…'; updateClipSaveState('正在保存片段、输入日志和起点截图…');
    const startMs = Math.round(Number(annotationEls.clipStart.value) * 1000);
    const endMs = Math.round(Number(annotationEls.clipEnd.value) * 1000);
    const frame = await captureClipFrame(startMs);
    const form = new FormData();
    Object.entries(context).forEach(([key, value]) => form.append(key, String(value)));
    form.append('annotator_name', annotationAnnotator(true));
    form.append('source_evidence_id', pair.video.id);
    form.append('source_inputlog_id', pair.inputlog.id);
    form.append('start_ms', String(startMs)); form.append('end_ms', String(endMs));
    form.append('note', annotationEls.clipNote.value.trim());
    if (frame.blob) form.append('frame', frame.blob, 'clip-frame.png');
    else form.append('frame_error', frame.error || '自动抽帧失败');
    try {
        const endpoint = annotationState.editingClipId ? `/api/annotation/clips/${annotationState.editingClipId}` : '/api/annotation/clips';
        const clip = await annotationJson(endpoint, {method: annotationState.editingClipId ? 'PUT' : 'POST', body: form});
        const key = annotationKey(clip.round_position, clip.scoring_point_id);
        const rows = annotationState.clips.get(key) || [];
        const index = rows.findIndex(item => item.id === clip.id);
        if (index >= 0) rows[index] = clip; else rows.push(clip);
        annotationState.clips.set(key, rows);
        button.dataset.saving = '0'; button.textContent = '保存为当前评分点片段';
        closeClipEditor(); renderAnnotationPoints(); renderSessionPanel(); bindAllAnnotationPopups();
        annotationStatus(frame.error ? `片段已保存；自动抽帧失败：${frame.error}` : '片段、切片输入日志和起点截图已保存');
    } catch (error) {
        button.dataset.saving = '0'; button.textContent = '保存为当前评分点片段';
        updateClipSaveState(`保存失败：${error.message}`, true);
        annotationStatus(`片段保存失败：${error.message}`, true);
    }
}
async function deleteOrdinaryEvidence(evidenceId) {
    if (!confirm('删除这条证据？若为录屏，会同时删除与它配对的输入日志。')) return;
    try {
        const result = await annotationJson(`/api/annotation/evidence/${evidenceId}`, {method: 'DELETE'});
        const deleted = new Set(result.deleted_evidence_ids || []);
        for (const [key, rows] of annotationState.evidence) {
            annotationState.evidence.set(key, rows.filter(item => !deleted.has(item.id)));
        }
        renderAnnotationPoints(); bindAllAnnotationPopups(); annotationStatus(`已删除 ${deleted.size} 个证据文件`);
    } catch (error) { annotationStatus(`删除证据失败：${error.message}`, true); }
}
async function deleteSession(videoId) {
    try {
        const impact = await annotationJson(`/api/annotation/sessions/${videoId}/impact`);
        const affected = impact.scoring_point_ids || [];
        const prompt = impact.clip_count
            ? `这条整场录像被 ${impact.clip_count} 个片段引用，涉及评分点：${affected.join('、')}。继续会同时删除这些片段，确认吗？`
            : '删除这条未引用的整场录像及配套输入日志？';
        if (!confirm(prompt)) return;
        const result = await annotationJson(`/api/annotation/sessions/${videoId}?cascade=${impact.clip_count ? 'true' : 'false'}`, {method: 'DELETE'});
        const deleted = new Set([result.deleted_session_video_id, result.deleted_session_inputlog_id].filter(Boolean));
        annotationState.sessionEvidence = annotationState.sessionEvidence.filter(item => !deleted.has(item.id));
        if (result.deleted_clip_count) {
            for (const [key, rows] of annotationState.clips) {
                annotationState.clips.set(key, rows.filter(item => item.source_evidence_id !== videoId));
            }
        }
        sessionFilmstripCache.delete(videoId);
        closeClipEditor(); renderSessionPanel(); renderAnnotationPoints(); bindAllAnnotationPopups();
        annotationStatus(result.deleted_clip_count ? `整场录像已删除，并移除 ${result.deleted_clip_count} 个引用片段` : '未引用整场录像已删除');
    } catch (error) { annotationStatus(`删除整场录像失败：${error.message}`, true); }
}
async function deleteClip(clipId) {
    if (!confirm('删除这个评分点片段及其切片日志/截图？整场录像不会删除。')) return;
    try {
        await annotationJson(`/api/annotation/clips/${clipId}`, {method: 'DELETE'});
        for (const [key, rows] of annotationState.clips) annotationState.clips.set(key, rows.filter(item => item.id !== clipId));
        renderAnnotationPoints(); bindAllAnnotationPopups(); annotationStatus('片段已删除，整场录像仍保留');
    } catch (error) { annotationStatus(`删除片段失败：${error.message}`, true); }
}
async function seekClip(clipId) {
    const clip = [...annotationState.clips.values()].flat().find(item => item.id === clipId);
    if (!clip) return;
    openClipEditor(clip.source_evidence_id, clip);
    try {
        if (annotationEls.sessionPlayer.readyState < 1) {
            await waitForVideoEvent(annotationEls.sessionPlayer, 'loadedmetadata');
        }
        if (!Number.isFinite(annotationEls.sessionPlayer.duration)) {
            annotationEls.sessionPlayer.currentTime = 1e101;
            await waitForVideoEvent(annotationEls.sessionPlayer, 'timeupdate', 5000);
        }
        annotationEls.sessionPlayer.currentTime = clip.start_ms / 1000;
        await waitForVideoEvent(annotationEls.sessionPlayer, 'seeked');
        await annotationEls.sessionPlayer.play();
    } catch (error) {
        annotationStatus(`片段定位失败：${error.message}`, true);
    }
}

let annotationVerdictRequestToken = 0;
async function loadAnnotationVerdicts() {
    const requestToken = ++annotationVerdictRequestToken;
    const expected = `${annotationState.pack?.id}\0${annotationState.task?.task_id}\0${annotationState.model?.model_build}\0${annotationAnnotator()}`;
    annotationState.verdicts.clear();
    annotationState.evidence.clear();
    annotationState.clips.clear();
    annotationState.sessionEvidence = [];
    const annotator = annotationAnnotator();
    if (!annotator || !annotationState.pack || !annotationState.task || !annotationState.model) return;
    try {
        const query = new URLSearchParams({pack: annotationState.pack.id, task: annotationState.task.task_id,
            model: annotationState.model.model_build, annotator});
        const payload = await annotationJson(`${API}/api/annotation/verdicts?${query}`);
        const current = `${annotationState.pack?.id}\0${annotationState.task?.task_id}\0${annotationState.model?.model_build}\0${annotationAnnotator()}`;
        if (requestToken !== annotationVerdictRequestToken || current !== expected) return;
        for (const row of payload.verdicts) annotationState.verdicts.set(annotationKey(row.round_position, row.scoring_point_id), row);
        for (const item of payload.evidence) {
            if (item.scoring_point_id === '__session__') {
                annotationState.sessionEvidence.push(item);
                continue;
            }
            const key = annotationKey(item.round_position, item.scoring_point_id);
            if (!annotationState.evidence.has(key)) annotationState.evidence.set(key, []);
            annotationState.evidence.get(key).push(item);
        }
        for (const item of payload.clips || []) {
            const key = annotationKey(item.round_position, item.scoring_point_id);
            if (!annotationState.clips.has(key)) annotationState.clips.set(key, []);
            annotationState.clips.get(key).push(item);
        }
        renderSessionPanel();
    } catch (error) { annotationStatus(`读取标注失败：${error.message}`, true); }
}
function evidenceHtml(pointKey) {
    const items = annotationState.evidence.get(pointKey) || [];
    const clips = annotationState.clips.get(pointKey) || [];
    if (!items.length && !clips.length) return '<span class="annotation-no-evidence">暂无证据</span>';
    const direct = items.map(item => {
        let preview;
        if (item.kind === 'screenshot') preview = `<a href="${esc(item.url)}" target="_blank" title="查看截图"><img src="${esc(item.url)}" loading="lazy" alt="截图证据"></a>`;
        else if (item.kind === 'video') preview = `<video src="${esc(item.url)}" controls preload="metadata" title="视频证据"></video>`;
        else preview = `<span class="annotation-log-link">⌨ 输入日志${item.duration_ms ? ` · ${(item.duration_ms / 1000).toFixed(1)}s` : ''}</span>`;
        return `<span class="annotation-evidence-item">${preview}<span><a class="annotation-download" href="${esc(item.url)}?download=true" download>下载${item.kind === 'video' ? '录屏' : item.kind === 'screenshot' ? '截图' : '输入日志'}</a> <button type="button" data-delete-evidence="${esc(item.id)}">删除</button></span></span>`;
    }).join('');
    const clipHtml = clips.map(item => `<span class="annotation-clip-card">
        ${item.frame_url ? `<img src="${esc(item.frame_url)}" loading="lazy" alt="片段起点截图">` : ''}
        <a href="#annotation-session-panel" data-seek-clip="${esc(item.id)}">整场 ${sessionNumber(item.source_evidence_id)} 片段 ${formatAnnotationTime(item.start_ms)}–${formatAnnotationTime(item.end_ms)}</a>
        <a class="annotation-download" href="${esc(item.inputlog_url)}" download>切片输入日志</a>
        <button type="button" data-edit-clip="${esc(item.id)}">编辑</button><button type="button" data-delete-clip="${esc(item.id)}">删除</button>
    </span>`).join('');
    return direct + clipHtml;
}
function pointFocusSnapshot() {
    const active = document.activeElement;
    if (!active?.closest?.('.annotation-point')) return null;
    const card = active.closest('.annotation-point');
    return {point: card.dataset.point, selector: active.matches('textarea') ? 'textarea' : active.matches('select') ? 'select' : null, start: active.selectionStart, end: active.selectionEnd};
}
function restorePointFocus(snapshot) {
    if (!snapshot?.selector) return;
    const target = annotationEls.points.querySelector(`[data-point="${CSS.escape(snapshot.point)}"] ${snapshot.selector}`);
    target?.focus({preventScroll:true});
    if (target?.setSelectionRange && snapshot.start != null) target.setSelectionRange(snapshot.start, snapshot.end);
}
function setPointValidation(pointId, message = '') {
    const card = annotationEls.points.querySelector(`[data-point="${CSS.escape(pointId)}"]`);
    const target = card?.querySelector('.annotation-point-validation');
    if (target) target.textContent = message;
}
function renderAnnotationPoints() {
    if (!annotationState.round) return;
    const focusSnapshot = pointFocusSnapshot();
    const points = annotationState.round.scoring_points;
    annotationEls.points.innerHTML = points.map(point => {
        const key = annotationKey(annotationState.round.position, point.point_id);
        const row = annotationState.verdicts.get(key);
        const draft = loadNoteDraft(annotationState.round.position, point.point_id);
        const incomplete = row && !annotationVerdictComplete(row, key);
        const required = row && ['partial', 'fail', 'unknown'].includes(row.verdict);
        return `<article class="annotation-point ${annotationState.activePoint === point.point_id ? 'active' : ''} ${incomplete ? 'incomplete' : ''} ${point.category === 'suggested' ? 'suggested-point' : ''}" data-point="${esc(point.point_id)}">
            <div class="annotation-point-title"><span class="group-badge grp-${esc(point.category)}">${esc(GROUP_LABEL[point.category] || point.category)}</span><code>${esc(point.point_id)}</code>${point.category === 'suggested' ? '<span class="annotation-suggested-tag">建议新增</span>' : ''}${incomplete ? '<span class="annotation-note-help visible">待补充</span>' : ''}</div>
            <div class="annotation-point-copy"><b>怎么测</b>${esc(point.operation)}</div>
            <div class="annotation-point-copy"><b>通过标准</b>${esc(point.expected_result)}</div>
            <div class="annotation-verdict-buttons">
                ${[['pass','① 通过'],['partial','② 部分通过'],['fail','③ 不通过'],['unknown','④ 无法判断']].map(([value,label]) => `<button data-verdict="${value}" class="${row?.verdict === value ? `selected ${value}` : ''}">${label}</button>`).join('')}
            </div>
            <label class="annotation-unknown-category ${row?.verdict === 'unknown' ? 'visible' : ''}">原因类别
                <select>${UNKNOWN_NOTE_CATEGORIES.map(category => `<option value="${esc(category)}" ${row?.note_category === category ? 'selected' : ''}>${esc(category)}</option>`).join('')}</select>
            </label>
            <textarea class="annotation-note ${required ? 'required' : ''}" rows="2" placeholder="${required ? '必填：具体描述现象、期望与出问题的步骤/功能点（至少 10 字）' : '备注草稿会立即保存在本机，可最后再选判定'}">${esc(draft?.note ?? row?.note ?? '')}</textarea>
            <p class="annotation-note-help ${required ? 'visible' : ''}">${['partial','fail'].includes(row?.verdict) ? `${row.verdict === 'partial' ? '部分通过' : '不通过'}还必须附一张截图或一段合格录屏。` : '无法判断必须选择原因类别并具体说明。'}</p>
            <p class="annotation-point-validation" role="alert"></p>
            <div class="annotation-evidence">${evidenceHtml(key)}</div>
        </article>`;
    }).join('') || '<p class="loading">本轮没有评分点。</p>';
    annotationEls.points.querySelectorAll('.annotation-point').forEach(card => {
        card.addEventListener('click', event => {
            if (event.target.closest('textarea, button, a, video')) return;
            setActiveAnnotationPoint(card.dataset.point);
        });
        card.querySelectorAll('[data-delete-evidence]').forEach(button => button.addEventListener('click', () => deleteOrdinaryEvidence(button.dataset.deleteEvidence)));
        card.querySelectorAll('[data-seek-clip]').forEach(link => link.addEventListener('click', event => { event.preventDefault(); seekClip(link.dataset.seekClip); }));
        card.querySelectorAll('[data-edit-clip]').forEach(button => button.addEventListener('click', () => {
            const clip = (annotationState.clips.get(annotationKey(annotationState.round.position, card.dataset.point)) || []).find(item => item.id === button.dataset.editClip);
            if (clip) openClipEditor(clip.source_evidence_id, clip);
        }));
        card.querySelectorAll('[data-delete-clip]').forEach(button => button.addEventListener('click', () => deleteClip(button.dataset.deleteClip)));
        card.querySelectorAll('[data-verdict]').forEach(button => button.addEventListener('click', () => {
            setActiveAnnotationPoint(card.dataset.point);
            const verdict = button.dataset.verdict;
            card.querySelector('.annotation-unknown-category').classList.toggle('visible', verdict === 'unknown');
            const note = card.querySelector('.annotation-note');
            note.classList.toggle('required', ['partial', 'fail', 'unknown'].includes(verdict));
            if (['partial', 'fail', 'unknown'].includes(verdict) && !substantiveAnnotationNote(note.value)) {
                note.classList.add('invalid');
                const message = '备注请具体描述：看到了什么现象、期望应该怎样、在哪一步/哪个功能点出问题';
                setPointValidation(card.dataset.point, message); annotationStatus(message, true);
                note.focus();
                return;
            }
            saveAnnotationVerdict(card.dataset.point, verdict, note.value, card.querySelector('.annotation-unknown-category select').value);
        }));
        const note = card.querySelector('.annotation-note');
        note.addEventListener('focus', () => setActiveAnnotationPoint(card.dataset.point));
        note.addEventListener('input', () => {
            const roundPosition = annotationState.round.position;
            const pointId = card.dataset.point;
            const key = annotationKey(roundPosition, pointId);
            saveNoteDraft(roundPosition, pointId, {note: note.value, note_category: card.querySelector('.annotation-unknown-category select').value});
            clearTimeout(annotationState.noteTimers.get(key));
            annotationState.noteTimers.set(key, setTimeout(() => {
                const current = annotationState.verdicts.get(key);
                if (current) saveAnnotationVerdict(pointId, current.verdict, note.value, card.querySelector('.annotation-unknown-category select').value);
            }, 500));
        });
    });
    const done = points.filter(point => {
        const key = annotationKey(annotationState.round.position, point.point_id);
        return annotationVerdictComplete(annotationState.verdicts.get(key), key);
    }).length;
    const counts = Object.fromEntries(['pass','partial','fail','unknown'].map(value => [value, points.filter(point => annotationState.verdicts.get(annotationKey(annotationState.round.position, point.point_id))?.verdict === value).length]));
    const denominator = points.length - counts.unknown;
    const numerator = counts.pass + counts.partial * 0.5;
    const score = {numerator, denominator, unknown: counts.unknown, unevaluated: points.length - Object.values(counts).reduce((a,b)=>a+b,0)};
    document.getElementById('annotation-round-progress').textContent = `本轮 ${objectiveScoreText(score)} · ${done}/${points.length} 完成`;
    const next = document.getElementById('annotation-round-next');
    if (next) {
        const currentIndex = annotationState.model?.rounds.findIndex(round => round.position === annotationState.round.position) ?? -1;
        next.innerHTML = done === points.length
            ? currentIndex >= 0 && currentIndex + 1 < annotationState.model.rounds.length
                ? `<button type="button" data-next-round="${annotationState.model.rounds[currentIndex + 1].position}">本轮已完成 → 进入第 ${annotationState.model.rounds[currentIndex + 1].number} 轮</button>`
                : '<button type="button" data-go-subjective>本题客观已完成 → 填写主观评分 ↓</button>'
            : `下一步：完成当前评分点；本轮还剩 ${points.length - done} 项。`;
        next.querySelector('[data-next-round]')?.addEventListener('click', async event => { selectAnnotationRound(Number(event.currentTarget.dataset.nextRound)); await loadAnnotationGame(); });
        next.querySelector('[data-go-subjective]')?.addEventListener('click', () => { const target = document.getElementById('annotation-subjective-panel'); target.classList.add('highlight'); target.scrollIntoView({behavior:'smooth'}); });
    }
    updateWorkflowSteps();
    restorePointFocus(focusSnapshot);
}
function setActiveAnnotationPoint(pointId) {
    annotationState.activePoint = pointId;
    annotationEls.points.querySelectorAll('.annotation-point').forEach(card => card.classList.toggle('active', card.dataset.point === pointId));
    updateClipTarget();
    renderRecorderDock();
    bindAnnotationRecorder();
}
function coordinateMatchesCurrent(coordinate) {
    const current = annotationContext();
    return ['pack_id','task_id','model_build','round_position'].every(key => String(current[key]) === String(coordinate[key]));
}
function incompletePoints(round = annotationState.round) {
    return (round?.scoring_points || []).filter(point => {
        const key = annotationKey(round.position, point.point_id);
        return !annotationVerdictComplete(annotationState.verdicts.get(key), key);
    });
}
function activateNextIncomplete() {
    const points = incompletePoints();
    if (!points.length) return false;
    const currentIndex = points.findIndex(point => point.point_id === annotationState.activePoint);
    const next = points[(currentIndex + 1 + points.length) % points.length];
    setActiveAnnotationPoint(next.point_id);
    annotationEls.points.querySelector(`[data-point="${CSS.escape(next.point_id)}"]`)?.scrollIntoView({behavior: 'smooth', block: 'center'});
    return true;
}
async function continueAnnotation() {
    if (!annotationState.pack) { annotationEls.pack.focus(); return; }
    if (activateNextIncomplete()) return;
    const modelRounds = annotationState.model?.rounds || [];
    const roundIndex = modelRounds.findIndex(round => round.position === annotationState.round?.position);
    for (let index = roundIndex + 1; index < modelRounds.length; index += 1) {
        if (incompletePoints(modelRounds[index]).length) { selectAnnotationRound(modelRounds[index].position); await loadAnnotationGame(); return; }
    }
    const models = annotationState.task?.models || [];
    const modelIndex = models.findIndex(model => model.model_build === annotationState.model?.model_build);
    if (modelIndex + 1 < models.length) { await selectAnnotationModel(models[modelIndex + 1].model_build); await loadAnnotationGame(); return; }
    const tasks = annotationState.pack.tasks || [];
    const taskIndex = tasks.findIndex(task => task.task_id === annotationState.task?.task_id);
    if (taskIndex + 1 < tasks.length) { await selectAnnotationTask(tasks[taskIndex + 1].task_id); await loadAnnotationGame(); return; }
    const subjective = document.getElementById('annotation-subjective-panel'); subjective.classList.add('highlight'); subjective.scrollIntoView({behavior: 'smooth'}); setTimeout(() => subjective.classList.remove('highlight'), 2500);
}
async function submitAnnotationVerdict(payload) {
    const pointKey = annotationKey(payload.round_position, payload.scoring_point_id);
    const wasComplete = annotationVerdictComplete(annotationState.verdicts.get(pointKey), pointKey);
    const row = await annotationJson(`${API}/api/annotation/verdict`, {
        method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
    });
    if (coordinateMatchesCurrent(payload) && payload.annotator_name === annotationAnnotator()) {
        annotationState.verdicts.set(annotationKey(payload.round_position, payload.scoring_point_id), row);
        clearNoteDraft(payload.round_position, payload.scoring_point_id);
        renderAnnotationRounds(); renderAnnotationPoints(); bindAllAnnotationPopups();
        await updateAnnotationProgress();
        await updateSubjectiveObjectiveHint();
        const becameComplete = !wasComplete && annotationVerdictComplete(row, pointKey);
        if (becameComplete) setTimeout(activateNextIncomplete, 80);
        else setActiveAnnotationPoint(payload.scoring_point_id);
    }
    return row;
}
async function saveAnnotationVerdict(pointId, verdict, note, noteCategory = null) {
    const annotator = annotationAnnotator(true);
    if (!annotator) return;
    const context = annotationContext();
    const key = annotationKey(context.round_position, pointId);
    if (['partial', 'fail', 'unknown'].includes(verdict) && !substantiveAnnotationNote(note)) {
        const message = '备注请具体描述：看到了什么现象、期望应该怎样、在哪一步/哪个功能点出问题';
        setPointValidation(pointId, message); annotationStatus(message, true); return;
    }
    if (['partial', 'fail'].includes(verdict) && !(annotationState.evidence.get(key) || []).some(item => ['screenshot','video','inputlog'].includes(item.kind)) && !(annotationState.clips.get(key) || []).length) {
        const message = `${verdict === 'partial' ? '部分通过' : '不通过'}需要附一张截图或一段录屏说明问题`;
        setPointValidation(pointId, message); annotationStatus(message, true); return;
    }
    if (verdict === 'unknown' && !UNKNOWN_NOTE_CATEGORIES.includes(noteCategory)) {
        const message = '无法判断必须选择原因类别。'; setPointValidation(pointId, message); annotationStatus(message, true); return;
    }
    try {
        annotationStatus('正在保存…');
        await submitAnnotationVerdict({...context, scoring_point_id: pointId, annotator_name: annotator, verdict, note, note_category: noteCategory});
        annotationStatus('已自动保存');
    } catch (error) {
        const message = `保存失败：${error.message}`; setPointValidation(pointId, message); annotationStatus(message, true);
    }
}
async function updateAnnotationProgress() {
    const annotator = annotationAnnotator();
    if (!annotator || !annotationState.pack || !annotationState.task || !annotationState.model) return;
    const query = new URLSearchParams({pack: annotationState.pack.id, annotator,
        task: annotationState.task.task_id, model: annotationState.model.model_build});
    try {
        const progress = await annotationJson(`${API}/api/annotation/progress?${query}`);
        document.getElementById('annotation-progress-fill').style.width = `${progress.percent}%`;
        document.getElementById('annotation-progress-label').textContent = `当前任务 × 模型：${progress.evaluated}/${progress.total}（${progress.percent}%）· 分数 ${objectiveScoreText(progress.score)}`;
        await updateObjectiveScores();
    } catch (error) { annotationStatus(`进度读取失败：${error.message}`, true); }
}
async function updateObjectiveScores() {
    const annotator = annotationAnnotator(); const panel = document.getElementById('annotation-score-summary');
    if (!annotator || !annotationState.pack) { panel.hidden = true; return; }
    const payload = await annotationJson(`${API}/api/annotation/scores?${new URLSearchParams({pack: annotationState.pack.id, annotator})}`);
    panel.hidden = false;
    panel.innerHTML = `<div class="score-overall">整体：${objectiveScoreText(payload.score)}</div><div class="annotation-score-grid">${payload.tasks.map(task => `<div class="annotation-score-card"><b>${esc(task.title || task.task_id)}</b><div>题目合计：${objectiveScoreText(task.score)}</div>${task.models.map(model => `<div>${esc(model.adapter_id || model.model_build)}：<b>${objectiveScoreText(model.score)}</b></div>`).join('')}</div>`).join('')}</div>`;
}
function resetAnnotationPreview() {
    annotationEls.preview.innerHTML = '<div class="preview-placeholder"><span class="preview-hint">点击“加载游戏”后在 iframe 内试玩；取证工具位于画面下方，不遮挡游戏。</span></div><button id="annotation-focus-game" class="annotation-focus-game" type="button" hidden>点击激活游戏键盘</button>';
    recorderState = {recording: false, recorder_state: 'inactive', recording_mode: null, elapsed_ms: 0};
    renderRecorderDock();
}
async function loadAnnotationGame() {
    if (!annotationState.round) return;
    if (document.getElementById('annotation-game-frame') && !await guardActiveRecording('重新加载游戏')) return;
    const iframe = document.createElement('iframe');
    iframe.id = 'annotation-game-frame';
    iframe.className = 'annotation-game-frame';
    iframe.src = annotationArtifactUrl(true);
    iframe.setAttribute('sandbox', 'allow-scripts allow-pointer-lock allow-same-origin');
    iframe.tabIndex = 0;
    const focusButton = document.createElement('button');
    focusButton.id = 'annotation-focus-game'; focusButton.className = 'annotation-focus-game';
    focusButton.type = 'button'; focusButton.textContent = '点击激活游戏键盘'; focusButton.hidden = true;
    focusButton.addEventListener('click', focusAnnotationGame);
    annotationEls.preview.replaceChildren(iframe, focusButton);
    iframe.addEventListener('load', () => {
        bindAnnotationRecorder(); renderRecorderDock();
        requestAnimationFrame(() => { focusAnnotationGame(); setTimeout(focusAnnotationGame, 250); });
    });
    iframe.addEventListener('pointerdown', () => requestAnimationFrame(focusAnnotationGame));
    iframe.addEventListener('blur', () => { if (document.getElementById('annotation-game-frame')) focusButton.hidden = false; });
    document.getElementById('annotation-load-btn').blur();
}
function evidenceForm(message, annotator) {
    const form = new FormData();
    Object.entries(message.context || {}).forEach(([key, value]) => form.append(key, String(value)));
    form.append('annotator_name', annotator); form.append('kind', message.kind);
    if (message.duration_ms !== null && message.duration_ms !== undefined) form.append('duration_ms', String(message.duration_ms));
    if (message.note) form.append('note', message.note);
    const suffix = message.kind.includes('video') ? 'webm' : message.kind === 'screenshot' ? 'png' : 'json';
    form.append('file', message.blob, `${message.kind}.${suffix}`);
    return form;
}
async function uploadManualScreenshot(file) {
    const pointId = annotationState.activePoint;
    if (!pointId || !file) return annotationStatus('请先选择评分点，再上传系统截图。', true);
    const input = document.getElementById('annotation-manual-shot');
    const item = await uploadAnnotationEvidence({
        type: 'annotation-evidence', kind: 'screenshot', blob: file, duration_ms: null,
        context: {...annotationContext(), scoring_point_id: pointId},
        request_id: `manual-shot-${Date.now()}`,
    });
    input.value = '';
    if (item) annotationStatus(`手动截图已保存到评分点 ${pointId}`);
}
function xhrEvidenceUpload(message, annotator) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest(); xhr.open('POST', `${API}/api/annotation/evidence`);
        xhr.upload.onprogress = event => {
            if (!event.lengthComputable) return;
            const percent = Math.round(event.loaded / event.total * 100);
            document.querySelector('[data-recorder-status]').textContent = `正在上传 ${message.kind}：${percent}%`;
        };
        xhr.onerror = () => reject(new Error('网络连接中断'));
        xhr.onload = () => {
            let payload = null; try { payload = JSON.parse(xhr.responseText); } catch (_) { /* handled below */ }
            if (xhr.status >= 200 && xhr.status < 300) resolve(payload);
            else reject(new Error(payload?.detail || `${xhr.status} ${xhr.statusText}`));
        };
        xhr.send(evidenceForm(message, annotator));
    });
}
function updateEvidenceRetryButton() {
    const button = document.getElementById('annotation-upload-retry');
    button.hidden = failedEvidenceUploads.size === 0;
    button.textContent = `重试失败上传（${failedEvidenceUploads.size}）`;
}
async function uploadAnnotationEvidence(message, replyTarget = null) {
    const annotator = String(message.annotator_name || annotationAnnotator(true)).trim();
    if (!annotator || !message.blob) return null;
    const uploadId = message.request_id || `upload-${Date.now()}-${Math.random()}`;
    pendingEvidenceUploadCount += 1;
    try {
        annotationStatus(`正在上传 ${message.kind} 证据…`);
        const item = await xhrEvidenceUpload(message, annotator);
        failedEvidenceUploads.delete(uploadId); updateEvidenceRetryButton();
        if (coordinateMatchesCurrent(item) && annotator === annotationAnnotator()) {
            if (item.scoring_point_id === '__session__') { annotationState.sessionEvidence.push(item); renderSessionPanel(); }
            else {
                const key = annotationKey(item.round_position, item.scoring_point_id);
                if (!annotationState.evidence.has(key)) annotationState.evidence.set(key, []);
                annotationState.evidence.get(key).push(item); renderAnnotationPoints();
            }
            bindAllAnnotationPopups();
        }
        if (replyTarget && !replyTarget.closed) replyTarget.postMessage({type: 'annotation-evidence-result', request_id: message.request_id, ok: true, item}, trustedPreviewOrigin());
        const targetPoint = item.scoring_point_id === '__session__' ? '本轮整场录像' : `评分点 ${item.scoring_point_id}`;
        annotationStatus(`${message.kind === 'screenshot' ? '截图' : '证据'}已保存到${targetPoint}`); return item;
    } catch (error) {
        failedEvidenceUploads.set(uploadId, {message, replyTarget, annotator}); updateEvidenceRetryButton();
        if (replyTarget && !replyTarget.closed) replyTarget.postMessage({type: 'annotation-evidence-result', request_id: message.request_id, ok: false, error: `${error.message}；可在主页面重试上传`}, trustedPreviewOrigin());
        annotationStatus(`证据上传失败：${error.message}；原始数据仍保留，可点击重试`, true); return null;
    } finally { pendingEvidenceUploadCount = Math.max(0, pendingEvidenceUploadCount - 1); renderRecorderDock(); }
}
async function retryFailedEvidenceUploads() {
    const pending = [...failedEvidenceUploads.entries()];
    for (const [id, entry] of pending) {
        failedEvidenceUploads.delete(id);
        await uploadAnnotationEvidence({...entry.message, request_id: id}, entry.replyTarget);
    }
    updateEvidenceRetryButton();
}
async function submitPopupClip(message, replyTarget) {
    const payload = message.payload || {};
    const form = new FormData();
    Object.entries(payload).forEach(([key, value]) => {
        if (value !== null && value !== undefined) form.append(key, String(value));
    });
    if (message.frame) form.append('frame', message.frame, 'clip-frame.png');
    try {
        const item = await annotationJson(`${API}/api/annotation/clips`, {method: 'POST', body: form});
        if (coordinateMatchesCurrent(item) && item.annotator_name === annotationAnnotator()) {
            const key = annotationKey(item.round_position, item.scoring_point_id);
            if (!annotationState.clips.has(key)) annotationState.clips.set(key, []);
            annotationState.clips.get(key).push(item);
            renderAnnotationPoints(); bindAllAnnotationPopups();
        }
        replyTarget.postMessage({type: 'annotation-clip-result', request_id: message.request_id, ok: true, item}, trustedPreviewOrigin());
    } catch (error) {
        replyTarget.postMessage({type: 'annotation-clip-result', request_id: message.request_id, ok: false, error: error.message}, trustedPreviewOrigin());
    }
}
async function submitPopupVerdict(message, replyTarget) {
    try {
        const row = await submitAnnotationVerdict(message.payload);
        replyTarget.postMessage({type: 'annotation-verdict-result', request_id: message.request_id, ok: true, row}, trustedPreviewOrigin());
        annotationStatus('新标签页判定已同步');
    } catch (error) {
        replyTarget.postMessage({type: 'annotation-verdict-result', request_id: message.request_id, ok: false, error: error.message}, trustedPreviewOrigin());
        annotationStatus(`新标签页保存失败：${error.message}`, true);
    }
}
let annotationEvidenceQueue = Promise.resolve();
window.addEventListener('message', event => {
    if (event.origin !== trustedPreviewOrigin()) return;
    const iframe = document.getElementById('annotation-game-frame');
    const fromIframe = Boolean(iframe && event.source === iframe.contentWindow);
    const fromPopup = annotationPopups.has(event.source);
    if (!fromIframe && !fromPopup) return;
    if (event.data?.type === 'annotation-evidence') {
        annotationEvidenceQueue = annotationEvidenceQueue.then(() => uploadAnnotationEvidence(event.data, fromPopup ? event.source : null));
    }
    if (event.data?.type === 'annotation-recorder-bind-request' && fromIframe) bindAnnotationRecorder();
    if (event.data?.type === 'annotation-recorder-ready' && fromIframe) {
        bindAnnotationRecorder(); renderRecorderDock(); focusAnnotationGame(); annotationStatus('游戏录制器已就绪，键盘焦点已交给游戏');
    }
    if (event.data?.type === 'annotation-recorder-state' && fromIframe) {
        recorderState = {...event.data}; renderRecorderDock();
    }
    if (event.data?.type === 'annotation-popup-ready' && fromPopup) bindAnnotationPopup(event.source);
    if (event.data?.type === 'annotation-clip-submit' && fromPopup) submitPopupClip(event.data, event.source);
    if (event.data?.type === 'annotation-verdict-submit' && fromPopup) submitPopupVerdict(event.data, event.source);
});
setInterval(() => {
    for (const popup of annotationPopups.keys()) if (popup.closed) annotationPopups.delete(popup);
}, 5000);
window.addEventListener('beforeunload', event => {
    if (!recorderState.recording && pendingEvidenceUploadCount === 0) return;
    event.preventDefault(); event.returnValue = '';
});

const SUBJECTIVE_DIMENSIONS = [
    ['visual', '画面'], ['audio', '音频'], ['gameplay', '游戏性（功能）'],
    ['controls', '操作体验'], ['appeal', '吸引力'],
];
function emptySubjective() {
    const dimensions = {};
    for (const [key] of SUBJECTIVE_DIMENSIONS) dimensions[key] = {scores: {}, reason: ''};
    return {game_category: '', dimensions, screenshots: {}, conclusion: {}};
}
async function loadAnnotationSubjective() {
    const form = document.getElementById('annotation-subjective-form');
    const annotator = annotationAnnotator();
    if (!annotationState.pack || !annotationState.task || !annotator) {
        annotationState.subjective = emptySubjective();
        form.innerHTML = '<p class="loading">请选择数据包和任务，并填写标注员姓名。</p>';
        return;
    }
    try {
        const query = new URLSearchParams({pack: annotationState.pack.id, task: annotationState.task.task_id, annotator});
        const [subjective, options] = await Promise.all([
            annotationJson(`${API}/api/annotation/subjective?${query}`),
            annotationJson(`${API}/api/annotation/subjective/evidence-options?${query}`),
        ]);
        annotationState.subjective = subjective;
        annotationState.subjectiveEvidenceOptions = options.screenshots || [];
        renderAnnotationSubjective();
    } catch (error) { annotationStatus(`主观评分读取失败：${error.message}`, true); }
}
function subjectiveScoreOptions(value) {
    return ['','1','2','3','4','5'].map(score => `<option value="${score}" ${String(value ?? '') === score ? 'selected' : ''}>${score || 'N/A'}</option>`).join('');
}
function annotationModelFinalRound(model) {
    return [...(model?.rounds || [])].sort((left, right) => right.number - left.number)[0] || null;
}
function subjectiveModelHeader(model) {
    const finalRound = annotationModelFinalRound(model);
    const link = finalRound ? previewUrl(finalRound.artifact_url) : '';
    return `<span class="subjective-model-head"><span>${esc(model.adapter_id)}</span>${link ? `<a class="subjective-final-link" href="${esc(link)}" target="_blank" rel="noopener">打开末轮（第 ${finalRound.number} 轮）</a>` : ''}</span>`;
}
async function updateSubjectiveObjectiveHint() {
    const target = document.getElementById('annotation-objective-completion');
    const annotator = annotationAnnotator();
    if (!target || !annotationState.pack || !annotationState.task || !annotator) {
        if (target) { target.textContent = '填写标注员姓名后显示本题客观完成度。'; target.classList.remove('complete'); }
        return;
    }
    try {
        const query = new URLSearchParams({pack: annotationState.pack.id, annotator, task: annotationState.task.task_id});
        const progress = await annotationJson(`${API}/api/annotation/progress?${query}`);
        const complete = progress.total > 0 && progress.evaluated === progress.total;
        target.textContent = complete
            ? '客观部分已完成，请补充主观评分。'
            : `客观部分 ${progress.evaluated}/${progress.total} 已完成；可继续客观评分，也可先填写主观评分。`;
        target.classList.toggle('complete', complete);
    } catch (error) {
        target.textContent = `客观完成度读取失败：${error.message}`;
        target.classList.remove('complete');
    }
}
function renderAnnotationSubjective() {
    const active = document.activeElement;
    const focusId = active?.id || null, focusDimension = active?.closest?.('[data-dimension]')?.dataset.dimension || null;
    const focusShotModel = active?.matches?.('[data-shot-note]') ? active.closest('[data-model]')?.dataset.model : null;
    const caret = active?.selectionStart != null ? [active.selectionStart, active.selectionEnd] : null;
    const data = annotationState.subjective || emptySubjective();
    const task = annotationState.task;
    const models = task?.models || [];
    const form = document.getElementById('annotation-subjective-form');
    if (!task) return;
    const dimensionRows = SUBJECTIVE_DIMENSIONS.map(([key, label]) => {
        const dimension = data.dimensions?.[key] || {scores: {}, reason: ''};
        return `<tr data-dimension="${key}"><th>${label}</th>${models.map(model => `<td><select data-score-model="${esc(model.model_build)}">${subjectiveScoreOptions(dimension.scores?.[model.model_build])}</select></td>`).join('')}<td><input class="subjective-reason" value="${esc(dimension.reason || '')}" placeholder="一句跨模型横向理由"></td></tr>`;
    }).join('');
    const summary = data.summary || [];
    const summaryRows = models.map(model => {
        const row = summary.find(item => item.model_build === model.model_build) || {};
        return `<tr><th>${esc(model.adapter_id)}</th>${SUBJECTIVE_DIMENSIONS.map(([key]) => `<td data-summary="${esc(model.model_build)}:${key}">${row.scores?.[key] ?? 'N/A'}</td>`).join('')}<td data-average="${esc(model.model_build)}">${row.average ?? '—'}</td><td data-rank="${esc(model.model_build)}">${row.rank ?? '—'}</td></tr>`;
    }).join('');
    const shotRows = models.map(model => {
        const shot = data.screenshots?.[model.model_build] || {};
        const options = annotationState.subjectiveEvidenceOptions.filter(item => item.model_build === model.model_build);
        return `<div class="subjective-shot" data-model="${esc(model.model_build)}"><strong>${esc(model.adapter_id)}</strong><div>${shot.url ? `<a href="${esc(shot.url)}" target="_blank"><img src="${esc(shot.url)}" alt="${esc(model.adapter_id)} 代表截图"></a><br><a class="annotation-download" href="${esc(shot.url)}?download=true" download>下载截图</a>` : '<span class="annotation-no-evidence">尚未选择截图</span>'}<input type="file" accept="image/*" data-subjective-shot><select data-existing-shot><option value="">从已有截图证据选择</option>${options.map(item => `<option value="${esc(item.id)}">第 ${item.round_position + 1} 轮 · ${esc(item.scoring_point_id)}</option>`).join('')}</select></div><label><input id="subjective-shot-note-${esc(model.model_build)}" data-shot-note value="${esc(shot.note || '')}" placeholder="${shot.url ? '截图简短说明' : '请先选择或上传代表截图'}" ${shot.url ? '' : 'disabled'}><small class="subjective-shot-note-hint">${shot.url ? '说明会自动保存' : '选择截图后即可填写说明'}</small></label></div>`;
    }).join('');
    const conclusion = data.conclusion || {};
    form.innerHTML = `
        <div class="subjective-info">
            <label>题目名称<input value="${esc(task.title)}" disabled></label>
            <label>游戏类别<input id="subjective-game-category" value="${esc(data.game_category || '')}" placeholder="如动作/模拟经营"></label>
            <label>对比模型<input value="${esc(models.map(model => model.adapter_id).join(' / '))}" disabled></label>
            <label>评审人<input value="${esc(annotationAnnotator())}" disabled></label>
        </div>
        <h4>五项主观评分</h4><div class="subjective-table-wrap"><table class="subjective-table"><thead><tr><th>维度</th>${models.map(model => `<th>${subjectiveModelHeader(model)}</th>`).join('')}<th>横向理由</th></tr></thead><tbody>${dimensionRows}</tbody></table></div>
        <h4>自动汇总（N/A 不入均值）</h4><div class="subjective-table-wrap"><table class="subjective-table"><thead><tr><th>模型</th>${SUBJECTIVE_DIMENSIONS.map(([, label]) => `<th>${label}</th>`).join('')}<th>平均分</th><th>排名</th></tr></thead><tbody>${summaryRows}</tbody></table></div>
        <h4>画面对比截图</h4><div class="subjective-shots">${shotRows}</div>
        <h4>最终结论</h4><div class="subjective-conclusion">
            <label>最佳结果<select id="subjective-best-model"><option value="">请选择</option>${models.map(model => `<option value="${esc(model.model_build)}" ${conclusion.best_model === model.model_build ? 'selected' : ''}>${esc(model.adapter_id)}</option>`).join('')}</select></label>
            <label>一句话原因<textarea id="subjective-best-reason" rows="2">${esc(conclusion.best_reason || '')}</textarea></label>
            <label>其他模型最主要不足<textarea id="subjective-other-weaknesses" rows="2">${esc(conclusion.other_weaknesses || '')}</textarea></label>
            <label>客观评分没体现出的差异<textarea id="subjective-objective-gap" rows="2">${esc(conclusion.objective_gap || '')}</textarea></label>
            <label class="wide">其他备注（可选）<textarea id="subjective-other-notes" rows="2">${esc(conclusion.other_notes || '')}</textarea></label>
        </div>`;
    form.querySelectorAll('select, input:not([type="file"]), textarea').forEach(input => {
        input.addEventListener(input.tagName === 'SELECT' ? 'change' : 'input', scheduleSubjectiveSave);
    });
    form.querySelectorAll('[data-subjective-shot]').forEach(input => input.addEventListener('change', () => uploadSubjectiveScreenshot(input)));
    form.querySelectorAll('[data-existing-shot]').forEach(select => select.addEventListener('change', async () => {
        const row = select.closest('[data-model]');
        const selected = annotationState.subjectiveEvidenceOptions.find(item => item.id === select.value);
        if (!row || !selected) return;
        annotationState.subjective.screenshots ||= {};
        annotationState.subjective.screenshots[row.dataset.model] = {...selected, note: row.querySelector('[data-shot-note]').value.trim()};
        await saveAnnotationSubjective(); annotationStatus('已使用客观阶段的已有截图作为代表截图');
    }));
    const restore = focusId ? document.getElementById(focusId) : focusDimension ? form.querySelector(`[data-dimension="${CSS.escape(focusDimension)}"] .subjective-reason`) : focusShotModel ? form.querySelector(`[data-model="${CSS.escape(focusShotModel)}"] [data-shot-note]`) : null;
    restore?.focus({preventScroll:true}); if (restore?.setSelectionRange && caret) restore.setSelectionRange(...caret);
    updateSubjectiveObjectiveHint();
}
function collectSubjectiveForm() {
    const current = annotationState.subjective || emptySubjective();
    const dimensions = {};
    document.querySelectorAll('#annotation-subjective-form [data-dimension]').forEach(row => {
        const scores = {};
        row.querySelectorAll('[data-score-model]').forEach(select => { scores[select.dataset.scoreModel] = select.value ? Number(select.value) : null; });
        dimensions[row.dataset.dimension] = {scores, reason: row.querySelector('.subjective-reason').value.trim()};
    });
    const screenshots = {...(current.screenshots || {})};
    document.querySelectorAll('#annotation-subjective-form [data-model]').forEach(row => {
        const model = row.dataset.model, existing = screenshots[model];
        if (existing) screenshots[model] = {...existing, note: row.querySelector('[data-shot-note]').value.trim()};
    });
    return {
        pack_id: annotationState.pack.id, task_id: annotationState.task.task_id,
        annotator_name: annotationAnnotator(true),
        game_category: document.getElementById('subjective-game-category')?.value.trim() || '',
        dimensions, screenshots,
        conclusion: {
            best_model: document.getElementById('subjective-best-model')?.value || '',
            best_reason: document.getElementById('subjective-best-reason')?.value.trim() || '',
            other_weaknesses: document.getElementById('subjective-other-weaknesses')?.value.trim() || '',
            objective_gap: document.getElementById('subjective-objective-gap')?.value.trim() || '',
            other_notes: document.getElementById('subjective-other-notes')?.value.trim() || '',
        },
    };
}
function scheduleSubjectiveSave() {
    clearTimeout(annotationState.subjectiveTimer);
    document.getElementById('annotation-subjective-status').textContent = '待保存…';
    annotationState.subjectiveTimer = setTimeout(saveAnnotationSubjective, 650);
}
async function saveAnnotationSubjective() {
    if (!annotationState.pack || !annotationState.task || !annotationAnnotator(true)) return;
    try {
        const payload = collectSubjectiveForm();
        annotationState.subjective = await annotationJson(`${API}/api/annotation/subjective`, {
            method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
        });
        document.getElementById('annotation-subjective-status').textContent = '已自动保存';
        renderAnnotationSubjective(); updateWorkflowSteps();
    } catch (error) { document.getElementById('annotation-subjective-status').textContent = `保存失败：${error.message}`; }
}
async function uploadSubjectiveScreenshot(input) {
    const file = input.files[0];
    const row = input.closest('[data-model]');
    if (!file || !row || !annotationAnnotator(true)) return;
    const form = new FormData();
    form.append('pack_id', annotationState.pack.id); form.append('task_id', annotationState.task.task_id);
    form.append('model_build', row.dataset.model); form.append('annotator_name', annotationAnnotator());
    form.append('note', row.querySelector('[data-shot-note]').value.trim()); form.append('file', file);
    try {
        const item = await annotationJson(`${API}/api/annotation/subjective/evidence`, {method: 'POST', body: form});
        annotationState.subjective.screenshots ||= {};
        annotationState.subjective.screenshots[row.dataset.model] = {...item, note: row.querySelector('[data-shot-note]').value.trim()};
        await saveAnnotationSubjective();
        annotationStatus('主观评分代表截图已保存');
    } catch (error) { annotationStatus(`截图上传失败：${error.message}`, true); }
}
annotationEls.pack.addEventListener('change', async event => { if (await guardActiveRecording('切换数据包')) loadAnnotationPack(event.target.value); else event.target.value = annotationState.pack?.id || ''; });
annotationEls.task.addEventListener('change', async event => { if (await guardActiveRecording('切换题目')) selectAnnotationTask(event.target.value); else event.target.value = annotationState.task?.task_id || ''; });
annotationEls.model.addEventListener('change', async event => { if (await guardActiveRecording('切换模型')) selectAnnotationModel(event.target.value); else event.target.value = annotationState.model?.model_build || ''; });
async function applyAnnotatorName(name) {
    committedAnnotatorName = name; annotationEls.annotator.value = name;
    localStorage.setItem('arena-annotation-annotator', name);
    document.getElementById('annotation-new-name-confirm').hidden = true;
    await loadAnnotationVerdicts(); renderAnnotationRounds(); renderAnnotationPoints(); await updateAnnotationProgress();
    await loadAnnotationSubjective(); await refreshExportTaskScope(); updateWorkflowSteps();
}
annotationEls.annotator.addEventListener('change', async () => {
    const name = annotationEls.annotator.value.trim();
    if (!name) return applyAnnotatorName('');
    if (knownAnnotatorNames.size && !knownAnnotatorNames.has(name) && name !== committedAnnotatorName) {
        const panel = document.getElementById('annotation-new-name-confirm');
        panel.querySelector('span').textContent = `“${name}”不在已有名单中，确认新建独立进度吗？`;
        panel.hidden = false;
        panel.querySelector('[data-name-confirm]').onclick = () => applyAnnotatorName(name);
        panel.querySelector('[data-name-cancel]').onclick = () => { annotationEls.annotator.value = committedAnnotatorName; panel.hidden = true; };
        return;
    }
    await applyAnnotatorName(name);
});

// --- Suggest scoring points feature ---
let currentSuggestions = [];

function extractPromptRequirements(promptText) {
    const requirements = [];
    const lines = promptText.split('\n');
    let currentSection = '';
    for (const line of lines) {
        const trimmed = line.trim();
        if (trimmed.startsWith('### ')) currentSection = trimmed.replace(/^###\s+/, '');
        if (trimmed.startsWith('## ') && !trimmed.startsWith('## Task') && !trimmed.startsWith('## Output')) currentSection = trimmed.replace(/^##\s+/, '');
        const mustMatch = trimmed.match(/must\s+(.+?)[\.\!](?:\s|$)/i);
        if (mustMatch) requirements.push({section: currentSection, text: `must ${mustMatch[1]}`, source: trimmed});
        const addMatch = trimmed.match(/^[-*]\s+(?:Add\s+)?(.+?)[\.\!](?:\s|$)/i);
        if (addMatch && currentSection) requirements.push({section: currentSection, text: addMatch[1], source: trimmed});
    }
    return requirements;
}

function isRequirementCovered(requirement, existingPoints) {
    const reqLower = requirement.text.toLowerCase();
    const reqKeywords = reqLower.replace(/[^a-z0-9\s]/g, '').split(/\s+/).filter(w => w.length > 3);
    for (const point of existingPoints) {
        const opLower = (point.operation + ' ' + point.expected_result + ' ' + (point.operation_en || '') + ' ' + (point.expected_result_en || '')).toLowerCase();
        let matchCount = 0;
        for (const kw of reqKeywords) { if (opLower.includes(kw)) matchCount++; }
        if (reqKeywords.length > 0 && matchCount / reqKeywords.length > 0.4) return true;
        const reqCore = requirement.source.toLowerCase();
        const keyPhrases = reqCore.match(/"[^"]+"/g) || [];
        for (const phrase of keyPhrases) {
            const clean = phrase.replace(/"/g, '').trim();
            if (clean.length > 5 && opLower.includes(clean.toLowerCase())) return true;
        }
    }
    return false;
}

function generateSuggestionText(requirement) {
    const section = requirement.section || 'General';
    const text = requirement.text;
    return {
        operation: `根据 Prompt「${section}」部分：验证 ${text.slice(0, 80)}${text.length > 80 ? '…' : ''}`,
        expected_result: `${text.charAt(0).toUpperCase() + text.slice(1)} 按 Prompt 要求正确实现。`,
        operation_en: `Verify from Prompt section "${section}": check that ${text.slice(0, 80)}${text.length > 80 ? '…' : ''}`,
        expected_result_en: `${text.charAt(0).toUpperCase() + text.slice(1)} is correctly implemented as specified in the Prompt.`,
        source_section: section,
    };
}

function generateSuggestions() {
    if (!annotationState.round?.prompt) {
        annotationStatus('本轮没有 Prompt 文本，无法分析');
        return;
    }
    const listEl = document.getElementById('annotation-suggest-list');
    const addBtn = document.getElementById('annotation-suggest-add-selected');
    if (!listEl) return;
    listEl.innerHTML = '<p class="loading">分析 Prompt 中…</p>';
    if (addBtn) addBtn.disabled = true;
    currentSuggestions = [];

    setTimeout(() => {
        const prompt = annotationState.round.prompt;
        const existingPoints = annotationState.round.scoring_points || [];
        const requirements = extractPromptRequirements(prompt);
        const uncovered = requirements.filter(req => !isRequirementCovered(req, existingPoints));
        const seen = new Set();
        const unique = [];
        for (const req of uncovered) {
            const key = req.text.toLowerCase().replace(/[^a-z0-9]/g, '').slice(0, 60);
            if (!seen.has(key) && key.length > 5) { seen.add(key); unique.push(req); }
        }
        currentSuggestions = unique.slice(0, 8).map((req, i) => {
            const gen = generateSuggestionText(req);
            return {index: i, ...gen, selected: false};
        });
        if (!currentSuggestions.length) {
            listEl.innerHTML = '<p class="annotation-suggest-empty">未发现明显遗漏的评分点。当前评分点已覆盖 Prompt 中的主要需求。</p>';
            return;
        }
        listEl.innerHTML = currentSuggestions.map((s, i) => `
            <label class="annotation-suggest-item" data-suggest-idx="${i}">
                <input type="checkbox" data-suggest-check="${i}">
                <div class="annotation-suggest-content">
                    <div class="annotation-suggest-section">来源：${esc(s.source_section)}</div>
                    <div class="annotation-suggest-op"><b>怎么测</b> ${esc(s.operation)}</div>
                    <div class="annotation-suggest-er"><b>通过标准</b> ${esc(s.expected_result)}</div>
                </div>
            </label>
        `).join('');
        listEl.querySelectorAll('[data-suggest-check]').forEach(cb => cb.addEventListener('change', () => {
            currentSuggestions[Number(cb.dataset.suggestCheck)].selected = cb.checked;
            const anySelected = currentSuggestions.some(s => s.selected);
            if (addBtn) addBtn.disabled = !anySelected;
        }));
    }, 100);
}

async function addSelectedSuggestions() {
    const selected = currentSuggestions.filter(s => s.selected);
    if (!selected.length || !annotationState.round || !annotationState.pack || !annotationState.task || !annotationState.model) return;
    const addBtn = document.getElementById('annotation-suggest-add-selected');
    if (addBtn) { addBtn.disabled = true; addBtn.textContent = '添加中…'; }
    let added = 0;
    for (const s of selected) {
        try {
            const resp = await fetch('/api/annotation/scoring-point', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    pack_id: annotationState.pack.id,
                    task_id: annotationState.task.task_id,
                    round_position: annotationState.round.position,
                    operation: s.operation,
                    expected_result: s.expected_result,
                    operation_en: s.operation_en,
                    expected_result_en: s.expected_result_en,
                    category: 'suggested',
                }),
            });
            if (resp.ok) added++;
            else { const err = await resp.json(); annotationStatus(`添加失败：${err.detail || '未知错误'}`, true); }
        } catch (e) { annotationStatus(`添加失败：${e.message}`, true); }
    }
    if (added > 0) {
        annotationStatus(`已添加 ${added} 个建议评分点`);
        currentSuggestions = [];
        const panel = document.getElementById('annotation-suggest-panel');
        if (panel) panel.hidden = true;
        const modelPayload = await fetch(`/api/annotation/packs/${annotationState.pack.id}`).then(r => r.json());
        const taskData = modelPayload.tasks?.find(t => t.task_id === annotationState.task.task_id);
        if (taskData) {
            const buildData = taskData.models?.find(m => m.model_build === annotationState.model.model_build);
            if (buildData) { annotationState.model = buildData; annotationState.round = buildData.rounds.find(r => r.position === annotationState.round.position); }
        }
        renderAnnotationRounds();
        renderAnnotationPoints();
    }
    if (addBtn) { addBtn.textContent = '添加所选评分点'; }
}

document.getElementById('annotation-load-btn').addEventListener('click', loadAnnotationGame);
document.getElementById('annotation-next-incomplete').addEventListener('click', activateNextIncomplete);
document.getElementById('annotation-prompt-copy-btn')?.addEventListener('click', async () => {
    const text = document.getElementById('annotation-round-prompt-text')?.textContent;
    if (!text) return;
    try { await navigator.clipboard.writeText(text); annotationStatus('Prompt 已复制到剪贴板'); }
    catch { const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); annotationStatus('Prompt 已复制到剪贴板'); }
});
document.getElementById('annotation-suggest-points-btn')?.addEventListener('click', () => {
    const panel = document.getElementById('annotation-suggest-panel');
    if (!panel) return;
    panel.hidden = !panel.hidden;
    if (!panel.hidden) generateSuggestions();
});
document.getElementById('annotation-suggest-close')?.addEventListener('click', () => {
    const panel = document.getElementById('annotation-suggest-panel');
    if (panel) panel.hidden = true;
});
document.getElementById('annotation-suggest-regenerate')?.addEventListener('click', generateSuggestions);
document.getElementById('annotation-suggest-add-selected')?.addEventListener('click', addSelectedSuggestions);
document.getElementById('annotation-continue-btn').addEventListener('click', continueAnnotation);
document.getElementById('annotation-prev-task').addEventListener('click', async () => { const tasks=annotationState.pack?.tasks||[], index=tasks.findIndex(t=>t.task_id===annotationState.task?.task_id); if(index>0) await selectAnnotationTask(tasks[index-1].task_id); });
document.getElementById('annotation-next-task').addEventListener('click', async () => { const tasks=annotationState.pack?.tasks||[], index=tasks.findIndex(t=>t.task_id===annotationState.task?.task_id); if(index>=0&&index+1<tasks.length) await selectAnnotationTask(tasks[index+1].task_id); });
document.getElementById('annotation-recorder-dock').querySelectorAll('[data-recorder-command]').forEach(button => button.addEventListener('click', () => sendRecorderCommand(button.dataset.recorderCommand)));
document.getElementById('annotation-upload-retry').addEventListener('click', retryFailedEvidenceUploads);
document.getElementById('annotation-manual-shot-btn').addEventListener('click', () => document.getElementById('annotation-manual-shot').click());
document.getElementById('annotation-manual-shot').addEventListener('change', event => uploadManualScreenshot(event.target.files[0]));
document.addEventListener('visibilitychange', () => { if (!document.hidden) setTimeout(focusAnnotationGame, 100); });
document.addEventListener('keydown', event => {
    if (event.target.closest('input,textarea,select,[contenteditable]')) return;
    if (event.key.toLowerCase() === 'j') { event.preventDefault(); continueAnnotation(); return; }
    const verdict = {'1':'pass','2':'partial','3':'fail','4':'unknown'}[event.key];
    if (!verdict || !annotationState.activePoint) return;
    const card = annotationEls.points.querySelector(`[data-point="${CSS.escape(annotationState.activePoint)}"]`);
    if (!card) return;
    event.preventDefault();
    const note = card.querySelector('.annotation-note').value;
    saveAnnotationVerdict(annotationState.activePoint, verdict, note, card.querySelector('.annotation-unknown-category select').value);
});
document.getElementById('annotation-clip-set-start').addEventListener('click', () => setSelectionMs(annotationEls.sessionPlayer.currentTime * 1000, Number(annotationEls.clipEnd.value) * 1000));
document.getElementById('annotation-clip-set-end').addEventListener('click', () => setSelectionMs(Number(annotationEls.clipStart.value) * 1000, annotationEls.sessionPlayer.currentTime * 1000));
document.getElementById('annotation-clip-save').addEventListener('click', saveClip);
document.getElementById('annotation-clip-cancel').addEventListener('click', closeClipEditor);
annotationEls.clipStart.addEventListener('input', syncFilmstripSelection);
annotationEls.clipEnd.addEventListener('input', syncFilmstripSelection);
annotationEls.filmstripTrack.addEventListener('pointerdown', beginFilmstripDrag);
annotationEls.filmstripTrack.addEventListener('pointermove', moveFilmstripDrag);
annotationEls.filmstripTrack.addEventListener('pointerup', endFilmstripDrag);
annotationEls.filmstripTrack.addEventListener('pointercancel', endFilmstripDrag);
document.getElementById('annotation-open-btn').addEventListener('click', () => {
    if (!annotationState.round || !annotationAnnotator(true)) return;
    const session = annotationPopupPayload();
    const popup = window.open(annotationArtifactUrl(true, true), '_blank');
    if (!popup) return annotationStatus('浏览器阻止了新标签页，请允许弹窗后重试。', true);
    annotationPopups.set(popup, session);
    annotationStatus('已打开可评分游戏页；主页面请保持开启以同步标注。');
});
document.getElementById('annotation-import-btn').addEventListener('click', async () => {
    const input = document.getElementById('annotation-zip');
    if (!input.files[0]) return annotationStatus('请先选择 zip / tar.gz 题目包。', true);
    const form = new FormData(); form.append('file', input.files[0]);
    const button = document.getElementById('annotation-import-btn');
    button.disabled = true; annotationStatus('正在上传并解压，请稍候…');
    try {
        const pack = await annotationJson(`${API}/api/annotation/import-zip`, {method: 'POST', body: form});
        await loadAnnotationPacks(pack.id);
        const warnings = pack.warnings || [];
        annotationStatus(`导入成功：${pack.task_count} 题，${pack.model_count} 个模型${warnings.length ? `；坐标告警 ${warnings.length} 条：${warnings.join('；')}` : ''}`, warnings.length > 0);
    } catch (error) { annotationStatus(`导入失败：${error.message}`, true); }
    finally { button.disabled = false; }
});
document.getElementById('annotation-delete-pack').addEventListener('click', async () => {
    const pack = annotationState.pack; if (!pack) return;
    let impact;
    try { impact = await annotationJson(`${API}/api/annotation/packs/${encodeURIComponent(pack.id)}/impact`); }
    catch (error) { return annotationStatus(`删除检查失败：${error.message}`, true); }
    if (!confirm(`删除数据包“${pack.original_filename}”？将连带删除 ${impact.verdicts} 条判定、${impact.evidence} 个证据、${impact.clips} 个片段、${impact.subjective} 份主观评分，无法恢复。`)) return;
    try { await annotationJson(`${API}/api/annotation/packs/${encodeURIComponent(pack.id)}?confirm=true`, {method:'DELETE'}); resetAnnotationSelection(); await loadAnnotationPacks(); annotationStatus('数据包已删除'); }
    catch (error) { annotationStatus(`删除数据包失败：${error.message}`, true); }
});
document.getElementById('annotation-scan-btn').addEventListener('click', async () => {
    try {
        annotationStatus('正在扫描磁盘目录…');
        const result = await annotationJson(`${API}/api/annotation/scan`, {method: 'POST'});
        await loadAnnotationPacks(result.registered[0] || null);
        const orphaned = (result.updated || []).reduce((sum, item) => sum + item.orphaned_verdicts, 0);
        const warnings = result.warnings || [], errors = result.errors || [];
        const unchanged = result.skipped || [];
        const parts = [`扫描完成：新增 ${result.registered.length}，更新 ${(result.updated || []).length}`];
        if (unchanged.length) parts.push(`跳过 ${unchanged.length} 个（内容未变化，已在题目列表中，无需重新导入）`);
        if (errors.length) parts.push(`扫描失败 ${errors.length} 个：${errors.map(item => `${item.directory}：${item.reason}`).join('；')}`);
        if (orphaned) parts.push(`${orphaned} 条旧标注已失去评分点对应关系`);
        if (warnings.length) parts.push(`坐标告警 ${warnings.length} 条：${warnings.map(item => item.warning).join('；')}`);
        annotationStatus(parts.join('；'), errors.length > 0 || orphaned > 0 || warnings.length > 0);
    } catch (error) { annotationStatus(`扫描失败：${error.message}`, true); }
});
function annotationExportQuery() {
    const annotator = annotationAnnotator(true);
    const selected = selectedExportTaskIds();
    if (!annotator || !annotationState.pack) return null;
    if (!selected.length) {
        annotationStatus('请至少选择一个题目。', true);
        return null;
    }
    const query = new URLSearchParams({pack_id: annotationState.pack.id, annotator});
    selected.forEach(taskId => query.append('tasks', taskId));
    return query;
}
let pendingExportUrl = '';
async function showExportPreflight(kind) {
    const query = annotationExportQuery();
    if (!query) return;
    try {
        annotationStatus('正在检查导出范围和缺项…');
        const payload = await annotationJson(`${API}/api/annotation/export-preflight?${query}`);
        const dialog = document.getElementById('annotation-export-preflight');
        const warnings = [];
        if (payload.objective_missing) warnings.push(`有 ${payload.objective_missing} 个评分点未评`);
        if (payload.subjective_incomplete_tasks) warnings.push(`有 ${payload.subjective_incomplete_tasks} 题主观评分未完成`);
        document.getElementById('annotation-preflight-body').innerHTML = `
            <p class="annotation-preflight-summary">${warnings.length ? `缺项提醒：${warnings.join('；')}。你仍然可以继续导出。` : '所选题目的客观与主观评分均已完成。'}</p>
            ${payload.tasks.map(task => `<section class="annotation-preflight-task ${task.objective_missing || task.subjective_missing.length ? 'warn' : ''}"><strong>${esc(task.title || task.task_id)}</strong><p>客观评分：${task.objective_evaluated}/${task.objective_total} 已评</p><p>主观评分：${task.subjective_status === 'complete' ? '已完成' : task.subjective_status === 'partial' ? '部分填写' : '未填写'}</p>${task.subjective_missing.length ? `<ul>${task.subjective_missing.map(item => `<li>${esc(item)}</li>`).join('')}</ul>` : ''}</section>`).join('')}`;
        pendingExportUrl = `${API}/api/annotation/${kind === 'bundle' ? 'export-bundle' : 'export'}?${query}`;
        document.getElementById('annotation-preflight-confirm').textContent = kind === 'bundle' ? '仍然导出压缩包' : '仍然导出 JSON';
        dialog.showModal(); annotationStatus('请确认本次导出内容。');
    } catch (error) { annotationStatus(`导出检查失败：${error.message}`, true); }
}
document.querySelectorAll('[data-export-select]').forEach(button => button.addEventListener('click', () => {
    if (!annotationState.pack) return;
    const action = button.dataset.exportSelect;
    if (action === 'all') annotationState.exportSelectedTasks = new Set(annotationState.pack.tasks.map(task => task.task_id));
    if (action === 'none') annotationState.exportSelectedTasks.clear();
    if (action === 'started') annotationState.exportSelectedTasks = new Set(
        annotationState.exportTaskProgress.filter(row => row.evaluated > 0).map(row => row.task_id)
    );
    persistExportSelection();
    renderExportTaskScope();
}));
document.getElementById('annotation-export-btn').addEventListener('click', () => showExportPreflight('json'));
document.getElementById('annotation-export-bundle-btn').addEventListener('click', () => showExportPreflight('bundle'));
function filenameFromDisposition(value) {
    const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(value || '');
    if (utf8) return decodeURIComponent(utf8[1]);
    return /filename="?([^";]+)"?/i.exec(value || '')?.[1] || 'annotation-export';
}
async function downloadExport(url) {
    const buttons = [document.getElementById('annotation-export-btn'), document.getElementById('annotation-export-bundle-btn')];
    buttons.forEach(button => { button.disabled = true; });
    try {
        const response = await fetch(url);
        if (!response.ok) {
            let detail = `${response.status} ${response.statusText}`;
            try { detail = (await response.json()).detail || detail; } catch (_) { /* text response */ }
            throw new Error(detail);
        }
        const blob = await response.blob();
        const objectUrl = URL.createObjectURL(blob); const anchor = document.createElement('a');
        anchor.href = objectUrl; anchor.download = filenameFromDisposition(response.headers.get('content-disposition'));
        document.body.appendChild(anchor); anchor.click(); anchor.remove(); setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
        annotationStatus(`导出完成：${anchor.download}`);
    } catch (error) { annotationStatus(`导出失败：${error.message}；页面和未保存输入均已保留`, true); }
    finally { updateExportControls(); }
}
document.getElementById('annotation-preflight-confirm').addEventListener('click', async () => {
    if (!pendingExportUrl) return;
    const url = pendingExportUrl; pendingExportUrl = '';
    document.getElementById('annotation-export-preflight').close();
    annotationStatus('已确认，正在生成导出文件…');
    await downloadExport(url);
});


async function restoreLastPosition() {
    let saved = null; try { saved = JSON.parse(localStorage.getItem(ANNOTATION_LAST_POSITION_KEY) || 'null'); } catch (_) { return; }
    if (!saved || !annotationState.packs.some(pack => pack.id === saved.pack_id)) return;
    const button = document.getElementById('annotation-resume-last');
    button.hidden = false; button.textContent = `继续上次：《${saved.title}》· ${saved.adapter_id} · 第 ${saved.round_number} 轮`;
    button.onclick = async () => {
        annotationEls.pack.value = saved.pack_id; await loadAnnotationPack(saved.pack_id); await selectAnnotationTask(saved.task_id); await selectAnnotationModel(saved.model_build); selectAnnotationRound(saved.round_position); await loadAnnotationGame();
    };
}
(async () => {
    initializeViewportControls();
    await loadRuntimeConfig();
    await loadAnnotatorCandidates();
    await loadAnnotationPacks();
    updateWorkflowSteps(); updateTaskNavigation(); await restoreLastPosition();
})();
