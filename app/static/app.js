const API = '';
const TURN_TYPE_LABELS = {
    build: '构建 build',
    add: '新增 add',
    modify: '修改 modify',
    remove: '撤除 remove',
};
// Shared by the scoring-point <select> and the compact point row, so both read the same labels.
const SCORING_CATEGORY_OPTIONS = [
    ['', '\u8bf7\u9009\u62e9'],
    ['new', '\u65b0\u589e\u884c\u4e3a'],
    ['regression', '\u56de\u5f52\u884c\u4e3a'],
    ['absence', '\u8981\u6c42\u7f3a\u5e2d'],
];
const MAX_HARNESS_BUILDS_PER_LANE_SET = 10;
let previewOrigin = `${window.location.protocol}//${window.location.hostname}:8401`;
let harnesses = [];
let currentTaskId = null;
let currentCriteria = [];
let eventSource = null;
let judgeLog = {};
let modelOutput = {};  // run_id -> array of output lines
let draftState = {
    drafts: [], active: null, dirty: false, saving: false, editGeneration: 0,
    openSequence: 0, historySequence: 0, listSequence: 0, longHorizonMode: null, authoringStage: 'tasks',
    blockedDeleteId: null, workspaceGeneration: 0,
    laneMode: false, laneSequence: 0, laneTargetId: null, laneTargetRevision: null, laneAdapters: [], laneSelection: [],
    laneSet: null, laneBinding: null, laneExecution: null, laneHistory: [], laneHistoryReadError: false, laneEventGeneration: 0, laneStatus: '', lanePending: false, lanePendingById: {}, laneConversationAttemptById: {}, laneBuildExpandedById: {}, laneReadError: false, laneNeedsRefresh: false, lanePollTimer: null, laneEventSource: null, laneNewBuildOpen: false, laneNewBuildAdapterId: '', laneAdapterProbeSequence: 0, laneAdapterCheckingId: '',
    laneBatch: null, laneBatchAdapterIds: [], laneBatchModelByHarness: {}, laneBatchPickerAdapterId: '', laneBatchThroughRound: null, laneBatchPending: false, laneBatchError: '', laneBatchPollTimer: null,
    authoringReview: null, authoringExport: null, taskPackage: null,
    validationExpanded: false, laneOpenRound: 1, listExpanded: false,
    openRoundActions: null, openPointIndex: 0,
    importExpanded: false, importAdapters: [], importAdapterId: '', importText: '',
    importPending: false, importLoadingAdapters: false, importStatus: '', importAutosaveStatus: '', importSequence: 0, importAdapterSequence: 0,
};
let taskPackageImportState = {pending: false, folderPath: '', status: '', error: ''};
let draftClientRoundSequence = 0;

function draftRoundIdentity(round) {
    if (!round.id && !round.client_id) round.client_id = `client-round-${++draftClientRoundSequence}`;
    return round.id || round.client_id;
}

function resetDraftImportState() {
    draftState.importSequence += 1;
    draftState.importAdapterSequence += 1;
    draftState.importExpanded = false;
    draftState.importAdapters = [];
    draftState.importAdapterId = '';
    draftState.importText = '';
    draftState.importPending = false;
    draftState.importLoadingAdapters = false;
    draftState.importStatus = '';
    draftState.importAutosaveStatus = '';
}

function draftImportStorageKey(draft = draftState.active) {
    return draft?.id ? `arena-authoring-import-draft:v1:${draft.id}` : '';
}

function restoreDraftImportText(draft) {
    const key = draftImportStorageKey(draft);
    if (!key) return;
    try {
        const stored = JSON.parse(localStorage.getItem(key) || 'null');
        if (!stored || typeof stored.sourceText !== 'string' || !stored.sourceText) return;
        draftState.importText = stored.sourceText;
        draftState.importAutosaveStatus = '\u5df2\u6062\u590d\u6b64\u9898\u76ee\u5728\u672c\u6d4f\u89c8\u5668\u7684\u81ea\u52a8\u8349\u7a3f';
    } catch (_) {
        localStorage.removeItem(key);
    }
}

function autosaveDraftImportText() {
    const key = draftImportStorageKey();
    if (!key) return;
    try {
        if (draftState.importText) {
            localStorage.setItem(key, JSON.stringify({sourceText: draftState.importText, updatedAt: new Date().toISOString()}));
            draftState.importAutosaveStatus = '\u5df2\u81ea\u52a8\u4fdd\u5b58\u5230\u6b64\u6d4f\u89c8\u5668';
        } else {
            localStorage.removeItem(key);
            draftState.importAutosaveStatus = '\u81ea\u52a8\u8349\u7a3f\u5df2\u6e05\u7a7a';
        }
    } catch (_) {
        draftState.importAutosaveStatus = '\u65e0\u6cd5\u81ea\u52a8\u4fdd\u5b58\uff1b\u8bf7\u4fdd\u7559\u5f53\u524d\u9875\u9762\u5185\u5bb9';
    }
}

function replaceActiveDraft(draft) {
    if (draftState.laneMode && (
        draftState.laneTargetId !== draft?.id
        || (draftState.laneTargetRevision != null && draftState.laneTargetRevision !== draft?.revision)
    )) resetLaneMode();
    draftState.workspaceGeneration += 1;
    draftState.taskPackage = null;
    draftState.active = draft;
    draft?.rounds?.forEach(draftRoundIdentity);
    resetDraftImportState();
    restoreDraftImportText(draft);
}

function clearActiveDraft() {
    if (draftState.laneMode) resetLaneMode();
    draftState.workspaceGeneration += 1;
    draftState.taskPackage = null;
    draftState.active = null;
    resetDraftImportState();
}

function captureWorkspaceOperation() {
    return {
        generation: draftState.workspaceGeneration,
        activeId: draftState.active?.id || null,
        editGeneration: draftState.editGeneration,
    };
}

function workspaceOperationIsCurrent(operation, requireEditGeneration = false) {
    return operation.generation === draftState.workspaceGeneration
        && operation.activeId === (draftState.active?.id || null)
        && (!requireEditGeneration || operation.editGeneration === draftState.editGeneration);
}

async function loadRuntimeConfig() {
    try {
        const config = await (await fetch(`${API}/api/runtime-config`)).json();
        if (config.preview_origin) {
            previewOrigin = new URL(config.preview_origin).origin;
        } else if (config.preview_port) {
            previewOrigin = `${window.location.protocol}//${window.location.hostname}:${config.preview_port}`;
        }
    } catch (err) {
        console.warn('Using default preview origin:', err);
    }
}

function previewUrl(path) {
    return path ? new URL(path, `${previewOrigin}/`).href : '';
}

// --- Navigation ---
document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        showView(btn.dataset.view);
    });
});
function isAuthoringView(view) {
    return view === 'authoring' || view === 'authoring-review';
}

function showView(view) {
    if ((!isAuthoringView(view) || view === 'authoring-review') && draftState.active && draftState.dirty) {
        guardDraftNavigation(() => showViewNow(view), document.activeElement);
        return;
    }
    showViewNow(view);
}

function showViewNow(view) {
    if (!isAuthoringView(view) && draftState.longHorizonMode === 'drafts') {
        draftState.longHorizonMode = null;
        draftState.listSequence += 1;
    }
    document.querySelectorAll('.view').forEach(s => s.classList.add('hidden'));
    if (eventSource) { eventSource.close(); eventSource = null; }
    if (view === 'create') { document.getElementById('create-section').classList.remove('hidden'); renderNewEvalVersionContext(); }
    else if (view === 'tasks') { document.getElementById('tasks-section').classList.remove('hidden'); loadTasks(); }
    else if (view === 'authoring') { document.getElementById('authoring-section').classList.remove('hidden'); setLongHorizonModeNow('drafts'); }
    else if (view === 'authoring-review') {
        document.getElementById('authoring-section').classList.remove('hidden');
        setLongHorizonModeNow('drafts');
        setAuthoringStageNow('review');
    }
    else if (view === 'longhorizon') { document.getElementById('longhorizon-section').classList.remove('hidden'); setLongHorizonModeNow('history'); }
    else if (view === 'expdetail') document.getElementById('exp-detail-section').classList.remove('hidden');
    else if (view === 'leaderboard') { document.getElementById('leaderboard-section').classList.remove('hidden'); loadLeaderboard(); }
    else if (view === 'benchmarks') { document.getElementById('benchmarks-section').classList.remove('hidden'); loadSuites(); }
    else if (view === 'results') document.getElementById('results-section').classList.remove('hidden');
    else if (view === 'criteria') document.getElementById('criteria-section').classList.remove('hidden');
    const navView = view === 'authoring-review' ? 'authoring' : view;
    const navButton = document.querySelector(`.nav-btn[data-view="${navView}"]`);
    if (navButton) {
        document.querySelectorAll('.nav-btn').forEach(button => button.classList.toggle('active', button === navButton));
    }
}

function setLongHorizonMode(mode) {
    if (mode !== 'drafts' && draftState.active && draftState.dirty) {
        guardDraftNavigation(() => setLongHorizonModeNow(mode), document.activeElement);
        return;
    }
    setLongHorizonModeNow(mode);
}

function setLongHorizonModeNow(mode) {
    const draftsMode = mode === 'drafts';
    draftState.longHorizonMode = mode;
    if (!draftsMode) draftState.listSequence += 1;
    if (draftsMode) {
        syncAuthoringStageShell();
        if (draftState.authoringStage === 'build') renderAuthoringBuildStage();
        else loadDrafts();
    }
    else loadExperiments();
}

function authoringDraftReady(draft = draftState.active) {
    return Boolean(draft && !draftState.dirty && draft.validation_status === 'ready' && !blockingDraftIssues(draft).length);
}

const AUTHORING_STAGES = [
    ['tasks', 'authoring-task-tab', 'authoring-task-panel'],
    ['build', 'authoring-build-tab', 'authoring-build-panel'],
    ['review', 'authoring-review-tab', 'authoring-review-panel'],
];

function normalizedAuthoringStage(stage) {
    return AUTHORING_STAGES.some(([name]) => name === stage) ? stage : 'tasks';
}

function syncAuthoringStageShell() {
    const stage = normalizedAuthoringStage(draftState.authoringStage);
    draftState.authoringStage = stage;
    const workspace = document.getElementById('draft-workspace');
    const descriptors = AUTHORING_STAGES.map(([name, tabId, panelId]) => [name, document.getElementById(tabId), document.getElementById(panelId)]);
    if (!workspace || descriptors.some(([, tab, panel]) => !tab || !panel)) return;
    descriptors.forEach(([name, tab, panel]) => {
        const active = name === stage;
        tab.classList.toggle('is-active', active);
        tab.setAttribute('aria-selected', active ? 'true' : 'false');
        tab.tabIndex = active ? 0 : -1;
        panel.classList.toggle('hidden', !active);
    });
    const panel = document.getElementById(stage === 'tasks' ? 'authoring-task-panel' : 'authoring-build-panel');
    if (stage !== 'review' && panel) panel.appendChild(workspace);
}

function setAuthoringStage(stage) {
    const next = normalizedAuthoringStage(stage);
    if ((next === 'build' || next === 'review') && draftState.active && draftState.dirty) {
        guardDraftNavigation(() => setAuthoringStageNow(next), document.activeElement);
        return;
    }
    setAuthoringStageNow(next);
}

function setAuthoringStageNow(stage) {
    const previous = normalizedAuthoringStage(draftState.authoringStage);
    draftState.authoringStage = normalizedAuthoringStage(stage);
    if (previous === 'review' && draftState.authoringStage !== 'review') unloadAuthoringReviewPreview(false);
    syncAuthoringStageShell();
    if (draftState.authoringStage === 'build') renderAuthoringBuildStage();
    else if (draftState.authoringStage === 'review') renderAuthoringReviewPage();
    else {
        document.getElementById('authoring-build-empty')?.replaceChildren();
        renderDraftWorkspace();
        loadDrafts();
    }
}

function renderAuthoringBuildStage() {
    const empty = document.getElementById('authoring-build-empty');
    const workspace = document.getElementById('draft-workspace');
    if (!empty || !workspace) return;
    empty.replaceChildren();
    if (authoringDraftReady()) {
        empty.classList.add('hidden');
        workspace.classList.remove('hidden');
        if (draftState.laneMode && (
            draftState.laneTargetId !== draftState.active.id
            || (draftState.laneTargetRevision != null && draftState.laneTargetRevision !== draftState.active.revision)
        )) resetLaneMode();
        if (draftState.laneMode) renderLaneWorkspace();
        else enterLaneMode();
        return;
    }
    empty.classList.remove('hidden');
    workspace.classList.add('hidden');
    const card = document.createElement('section');
    card.className = 'authoring-build-gate';
    const state = document.createElement('span');
    state.className = 'authoring-build-gate-state';
    state.textContent = draftState.active ? 'NEEDS ATTENTION' : 'SELECT A TASK';
    const title = document.createElement('h3');
    title.textContent = draftState.active ? '先完成并保存轮次任务' : '先选择一个轮次任务';
    const body = document.createElement('p');
    body.textContent = draftState.active
        ? 'Codex 只会读取已保存且通过格式检查的轮次。返回后补齐任务与评分点，再进入这里构建。'
        : '构建页会沿用你在第一步选中的草稿，并从第 1 轮开始生成 cp1。';
    const action = document.createElement('button');
    action.type = 'button';
    action.className = 'primary';
    action.textContent = draftState.active ? '返回轮次任务继续编辑' : '去选择轮次任务';
    action.addEventListener('click', () => setAuthoringStage('tasks'));
    card.append(state, title, body, action);
    empty.appendChild(card);
}

async function createDraft() {
    if (draftState.active && draftState.dirty) {
        guardDraftNavigation(() => createDraftNow(), document.activeElement);
        return;
    }
    return createDraftNow();
}

async function createDraftNow() {
    const operation = captureWorkspaceOperation();
    const response = await fetch(`${API}/api/drafts`, { method: 'POST' });
    if (!workspaceOperationIsCurrent(operation, true)) {
        await loadDrafts();
        return null;
    }
    if (!response.ok) throw new Error('无法新建任务草稿');
    const created = await response.json();
    if (!workspaceOperationIsCurrent(operation, true)) {
        await loadDrafts();
        return null;
    }
    replaceActiveDraft(created);
    draftState.dirty = false;
    draftState.editGeneration = 0;
    await loadDrafts();
    const applied = captureWorkspaceOperation();
    if (!workspaceOperationIsCurrent(applied, true)) return null;
    renderDraftWorkspace();
    scheduleDraftValidation();
    loadDraftHistory();
    return created;
}

async function openDraft(draftId) {
    if (draftState.active?.id !== draftId && draftState.dirty) {
        guardDraftNavigation(() => openDraftNow(draftId), document.activeElement);
        return;
    }
    return openDraftNow(draftId);
}

async function openDraftNow(draftId) {
    const sequence = draftState.openSequence + 1;
    draftState.openSequence = sequence;
    draftState.openTargetId = draftId;
    const workspace = document.getElementById('draft-workspace');
    workspace.textContent = '正在加载任务草稿…';
    workspace.classList.remove('hidden');
    const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draftId)}`);
    if (sequence !== draftState.openSequence || draftState.openTargetId !== draftId) return;
    if (!response.ok) {
        renderDraftOpenError();
        return;
    }
    const opened = await response.json();
    if (sequence !== draftState.openSequence || draftState.openTargetId !== draftId) return;
    replaceActiveDraft(opened);
    draftState.dirty = false;
    draftState.editGeneration = 0;
    draftState.selectedRoundId = opened.rounds[0]?.id || null;
    draftState.history = [];
    draftState.historyHasMore = false;
    draftState.historyError = false;
    renderDraftWorkspace();
    scheduleDraftValidation();
    loadDraftHistory();
}

function renderDraftOpenError() {
    clearActiveDraft();
    draftState.dirty = false;
    const workspace = document.getElementById('draft-workspace');
    workspace.className = 'draft-workspace draft-open-error';
    workspace.replaceChildren();
    const message = document.createElement('p');
    message.className = 'draft-error';
    message.setAttribute('aria-live', 'polite');
    message.textContent = '无法打开任务草稿。请返回任务列表后重试。';
    const back = document.createElement('button');
    back.type = 'button';
    back.textContent = '返回任务草稿';
    back.addEventListener('click', () => {
        workspace.replaceChildren();
        workspace.classList.add('hidden');
    });
    workspace.append(message, back);
}

async function saveDraft() {
    if (!draftState.active || draftState.saving) return false;
    await scheduleDraftValidation();
    draftState.saving = true;
    renderDraftWorkspace('保存中…');
    const snapshot = draftState.active;
    const sentGeneration = draftState.editGeneration;
    const sentBindings = draftSnapshotBindings(snapshot);
    const payload = draftSnapshotPayload(snapshot);
    const operation = captureWorkspaceOperation();
    let applied = operation;
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(snapshot.id)}/snapshot`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (!workspaceOperationIsCurrent(operation)) return false;
        if (!response.ok) throw new Error(response.status === 409 ? '保存冲突' : '保存失败');
        const saved = await response.json();
        if (!workspaceOperationIsCurrent(operation)) return false;
        if (draftState.editGeneration === sentGeneration) {
            replaceActiveDraft(saved);
            draftState.dirty = false;
        } else {
            rebaseDraftAfterSave(snapshot, sentBindings, saved);
            draftState.dirty = true;
            scheduleDraftValidation();
        }
        applied = captureWorkspaceOperation();
        await loadDrafts();
        if (!workspaceOperationIsCurrent(applied)) return false;
        draftState.saveMessage = draftState.dirty ? '已保存一个版本，后续修改尚未保存。' : '草稿已保存。';
        renderDraftWorkspace(draftState.saveMessage);
        loadDraftHistory();
        return !draftState.dirty;
    } catch (error) {
        if (!workspaceOperationIsCurrent(operation)) return false;
        renderDraftWorkspace(error.message === '保存冲突' ? '保存冲突：未保存的内容仍在此处。' : '保存失败：未保存的内容仍在此处。', true);
        return false;
    } finally {
        draftState.saving = false;
        if (draftState.active && workspaceOperationIsCurrent(applied)) renderDraftWorkspace();
    }
}



function activeRound() {
    const draft = draftState.active;
    if (!draft?.rounds.length) return null;
    const selected = draft.rounds.find(round => draftRoundIdentity(round) === draftState.selectedRoundId);
    return selected || draft.rounds[0];
}

function workspaceIdentityIsCurrent(operation) {
    return operation.generation === draftState.workspaceGeneration
        && operation.activeId === (draftState.active?.id || null);
}

function markDraftDirty(render = true) {
    draftState.dirty = true;
    draftState.editGeneration += 1;
    draftState.saveMessage = '';
    scheduleDraftValidation();
    if (render) renderDraftWorkspace();
}

function insertRound(index) {
    const draft = draftState.active;
    if (!draft || draftState.saving) return;
    const round = { id: null, client_id: null, turn_type: '', prompt: '', scoring_points: [] };
    draftRoundIdentity(round);
    draft.rounds.splice(index, 0, round);
    draftState.selectedRoundId = null;
    markDraftDirty();
}

function moveRound(roundId, direction) {
    const draft = draftState.active;
    if (draftState.saving) return;
    const index = draft?.rounds.findIndex(round => draftRoundIdentity(round) === roundId) ?? -1;
    const target = index + direction;
    if (index < 0 || target < 0 || target >= draft.rounds.length) return;
    [draft.rounds[index], draft.rounds[target]] = [draft.rounds[target], draft.rounds[index]];
    markDraftDirty();
}

function duplicateRound(roundId) {
    const draft = draftState.active;
    if (draftState.saving) return;
    const index = draft?.rounds.findIndex(round => draftRoundIdentity(round) === roundId) ?? -1;
    if (index < 0) return;
    const source = draft.rounds[index];
    const copy = {
        id: null,
        client_id: null,
        turn_type: source.turn_type,
        prompt: source.prompt,
        scoring_points: source.scoring_points.map(point => ({ ...point, id: null })),
    };
    draftRoundIdentity(copy);
    draft.rounds.splice(index + 1, 0, copy);
    draftState.selectedRoundId = null;
    markDraftDirty();
}

function deleteRound(roundId, trigger) {
    const draft = draftState.active;
    if (draftState.saving) return;
    const index = draft?.rounds.findIndex(round => draftRoundIdentity(round) === roundId) ?? -1;
    if (index < 0) return;
    openConfirmationDialog({
        title: `\u5220\u9664\u7b2c ${index + 1} \u8f6e\uff1f`,
        message: '\u8be5\u8f6e\u63d0\u793a\u8bcd\u548c\u5168\u90e8\u8bc4\u5206\u70b9\u90fd\u4f1a\u5220\u9664\u3002\u6b64\u64cd\u4f5c\u65e0\u6cd5\u64a4\u9500\u3002',
        target: { id: roundId || `new-${index}`, title: `\u7b2c ${index + 1} \u8f6e`, revision: draft.revision },
        trigger,
        confirmText: `\u5220\u9664\u7b2c ${index + 1} \u8f6e`,
        onConfirm: async () => {
            draft.rounds.splice(index, 1);
            draftState.selectedRoundId = draft.rounds[0]?.id || null;
            closeConfirmationDialog();
            markDraftDirty();
        },
    });
}

function addScoringPoint(roundId) {
    if (draftState.saving) return;
    const round = draftState.active?.rounds.find(item => draftRoundIdentity(item) === roundId) || activeRound();
    if (!round) return;
    round.scoring_points.push({ id: null, point_id: '', category: '', operation: '', expected_result: '' });
    draftState.openPointIndex = round.scoring_points.length - 1;
    markDraftDirty();
}

function deleteScoringPoint(roundId, pointIndex, trigger) {
    if (draftState.saving) return;
    const round = draftState.active?.rounds.find(item => draftRoundIdentity(item) === roundId) || activeRound();
    const point = round?.scoring_points[pointIndex];
    if (!round || !point) return;
    openConfirmationDialog({
        title: '\u5220\u9664\u8bc4\u5206\u70b9\uff1f',
        message: `\u5220\u9664\u8bc4\u5206\u70b9\u201c${point.point_id}\u201d\uff1f\u6b64\u64cd\u4f5c\u65e0\u6cd5\u64a4\u9500\u3002`,
        target: { id: point.id || `new-${pointIndex}`, title: point.point_id || '\u65b0\u8bc4\u5206\u70b9', revision: draftState.active.revision },
        trigger,
        confirmText: '\u5220\u9664\u8bc4\u5206\u70b9',
        onConfirm: async () => {
            round.scoring_points.splice(pointIndex, 1);
            draftState.openPointIndex = 0;
            closeConfirmationDialog();
            markDraftDirty();
        },
    });
}

// Visual state only, applied in place. The collapse is a CSS clip rather than a <details>, `hidden` or
// `display: none` because Playwright's `get_by_role` engine resolves against the accessibility tree and
// skips content excluded from it: tests/test_task_authoring_browser.py queries two of the collapsed
// action buttons by role and reads `is_disabled()` on them, which needs them attached and in the tree.
// A clip leaves them rendered; a disclosure would resolve to zero elements and time out.
function applyRoundActionsState(item) {
    const open = Number(item.dataset.round) === draftState.openRoundActions;
    item.classList.toggle('actions-collapsed', !open);
    item.querySelector('.draft-round-actions-toggle')?.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function renderRoundRail(draft) {
    const rail = document.createElement('aside');
    rail.className = 'draft-round-rail';
    const heading = document.createElement('h3');
    heading.textContent = '\u8f6e\u6b21';
    rail.appendChild(heading);
    if (!draft.rounds.length) {
        const add = document.createElement('button');
        add.type = 'button';
        add.textContent = '+ 添加第 1 轮';
        add.disabled = draftState.saving;
        add.addEventListener('click', () => insertRound(0));
        rail.appendChild(add);
    }
    draft.rounds.forEach((round, index) => {
        const item = document.createElement('section');
        item.className = 'draft-round-item';
        // Position, not round.id: a freshly inserted or duplicated round carries `id: null`, so ids
        // would collide across every unsaved round and reveal several action grids at once.
        item.dataset.round = String(index + 1);
        const selected = round === activeRound();
        if (selected) item.classList.add('selected');
        item.setAttribute('aria-current', selected ? 'true' : 'false');
        const select = document.createElement('button');
        select.type = 'button';
        select.className = 'draft-round-select';
        select.disabled = draftState.saving;
        select.textContent = `\u7b2c ${index + 1} \u8f6e \u00b7 ${TURN_TYPE_LABELS[round.turn_type] || '\u5f85\u9009\u62e9'} \u00b7 ${round.scoring_points.length} \u8bc4\u5206\u70b9${selected ? ' \u00b7 \u5f53\u524d\u7f16\u8f91' : ''}`;
        select.addEventListener('click', () => { draftState.selectedRoundId = draftRoundIdentity(round); draftState.openPointIndex = 0; renderDraftWorkspace(); });
        const preview = document.createElement('p');
        preview.textContent = round.prompt || '\u672a\u7f16\u5199\u672c\u8f6e\u7528\u6237\u9700\u6c42';
        const actions = document.createElement('div');
        actions.className = 'draft-round-actions';
        actions.id = `draft-round-actions-${index + 1}`;
        const actionsToggle = document.createElement('button');
        actionsToggle.type = 'button';
        actionsToggle.className = 'draft-round-actions-toggle';
        actionsToggle.dataset.ui = 'round-actions-toggle';
        actionsToggle.textContent = '\u8f6e\u6b21\u64cd\u4f5c';
        actionsToggle.setAttribute('aria-controls', actions.id);
        actionsToggle.addEventListener('click', () => {
            const position = index + 1;
            draftState.openRoundActions = draftState.openRoundActions === position ? null : position;
            rail.querySelectorAll('.draft-round-item').forEach(entry => applyRoundActionsState(entry));
        });
        [['\u4e0a\u79fb', -1], ['\u4e0b\u79fb', 1]].forEach(([label, direction]) => {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = label;
            button.disabled = draftState.saving || (direction < 0 ? index === 0 : index === draft.rounds.length - 1);
            if (button.disabled) button.title = '\u5df2\u7ecf\u662f\u8fb9\u754c\u8f6e\u6b21';
            button.addEventListener('click', () => moveRound(draftRoundIdentity(round), direction));
            actions.appendChild(button);
        });
        const before = document.createElement('button');
        before.type = 'button'; before.textContent = '\u5728\u524d\u63d2\u5165'; before.disabled = draftState.saving; before.addEventListener('click', () => insertRound(index));
        const after = document.createElement('button');
        after.type = 'button'; after.textContent = '\u5728\u540e\u63d2\u5165'; after.disabled = draftState.saving; after.addEventListener('click', () => insertRound(index + 1));
        const copy = document.createElement('button');
        copy.type = 'button'; copy.textContent = '\u590d\u5236\u672c\u8f6e'; copy.disabled = draftState.saving; copy.addEventListener('click', () => duplicateRound(draftRoundIdentity(round)));
        const remove = document.createElement('button');
        remove.type = 'button'; remove.className = 'destructive'; remove.textContent = '\u5220\u9664\u672c\u8f6e'; remove.disabled = draftState.saving; remove.addEventListener('click', () => deleteRound(draftRoundIdentity(round), remove));
        actions.append(before, after, copy, remove);
        item.append(select, preview, actionsToggle, actions);
        applyRoundActionsState(item);
        rail.appendChild(item);
    });
    return rail;
}

// Visual state only, applied in place. A CSS clip rather than a <details>, `hidden` or `display: none`
// because every point's four controls must stay mounted with live values while collapsed: the suite
// reads `input_value()` on all four fields of every card and reads `[data-draft-field]` values in page,
// and it moves focus into the last card's input. A disclosure would unmount all of that.
function applyPointEditorState(card) {
    const open = Number(card.dataset.point) === draftState.openPointIndex + 1;
    card.classList.toggle('is-collapsed', !open);
    card.querySelector('.scoring-point-summary')?.setAttribute('aria-expanded', open ? 'true' : 'false');
}

// Grows the open point's textareas with their content, between the floor and cap the CSS sets, so a
// short value costs one small box while a long one stays a comfortable writing surface and then
// scrolls inside itself. `offsetHeight - clientHeight` adds the borders back, because box-sizing is
// border-box globally and scrollHeight excludes them. Only useful on a connected tree: a detached
// subtree reports scrollHeight 0.
function autosizeScoringTextareas(root) {
    root.querySelectorAll('.scoring-point-card:not(.is-collapsed) .scoring-point-body textarea').forEach(control => {
        control.style.height = 'auto';
        control.style.height = `${control.scrollHeight + control.offsetHeight - control.clientHeight}px`;
    });
}

function renderScoringPoints(round) {
    const section = document.createElement('section');
    section.className = 'scoring-points';
    const heading = document.createElement('h3');
    heading.textContent = `\u672c\u8f6e\u8bc4\u5206\u70b9 (${round.scoring_points.length})`;
    const add = document.createElement('button');
    add.type = 'button'; add.textContent = '+ \u6dfb\u52a0\u8bc4\u5206\u70b9'; add.disabled = draftState.saving; add.addEventListener('click', () => addScoringPoint(draftRoundIdentity(round)));
    section.append(heading, add);
    const roundPosition = draftState.active.rounds.indexOf(round) + 1;
    // Switching drafts or reloading after a save can leave the flag past the end of a shorter round;
    // the first point must be the open one then.
    if (draftState.openPointIndex >= round.scoring_points.length) draftState.openPointIndex = 0;
    round.scoring_points.forEach((point, pointIndex) => {
        const card = document.createElement('article');
        card.className = 'scoring-point-card';
        card.dataset.point = String(pointIndex + 1);
        const body = document.createElement('div');
        body.className = 'scoring-point-body';
        body.id = `scoring-point-body-${pointIndex + 1}`;
        const summary = document.createElement('button');
        summary.type = 'button';
        summary.className = 'scoring-point-summary';
        summary.dataset.ui = 'point-toggle';
        summary.setAttribute('aria-controls', body.id);
        // Explicit, so author-supplied point text can never become the button's accessible name and
        // collide with a role lookup elsewhere in the suite.
        summary.setAttribute('aria-label', `\u8bc4\u5206\u70b9 ${pointIndex + 1}`);
        const summaryId = document.createElement('span');
        summaryId.className = 'scoring-point-summary-id';
        summaryId.textContent = point.point_id;
        const summaryCategory = document.createElement('span');
        summaryCategory.className = 'scoring-point-summary-category';
        summaryCategory.textContent = (SCORING_CATEGORY_OPTIONS.find(([value]) => value === (point.category || '')) || SCORING_CATEGORY_OPTIONS[0])[1];
        const summaryOperation = document.createElement('span');
        summaryOperation.className = 'scoring-point-summary-operation';
        summaryOperation.textContent = point.operation;
        summary.append(summaryId, summaryCategory, summaryOperation);
        summary.addEventListener('click', () => {
            draftState.openPointIndex = pointIndex;
            section.querySelectorAll('.scoring-point-card').forEach(entry => applyPointEditorState(entry));
            autosizeScoringTextareas(section);
        });
        // The identity row holds the two short controls side by side, so the two writing surfaces below
        // it start one line higher and the card stays inside the points list's own scroll box.
        const identity = document.createElement('div');
        identity.className = 'scoring-point-identity';
        const fields = [
            ['\u8bc4\u5206\u70b9 ID', 'point_id', 'input'],
            ['\u64cd\u4f5c', 'operation', 'textarea'],
            ['\u9884\u671f\u53ef\u89c2\u5bdf\u7ed3\u679c', 'expected_result', 'textarea'],
        ];
        fields.forEach(([labelText, field, kind]) => {
            const label = document.createElement('label');
            label.textContent = labelText;
            const control = document.createElement(kind);
            control.value = point[field];
            control.dataset.draftField = field;
            control.dataset.roundPosition = roundPosition;
            control.dataset.pointPosition = pointIndex + 1;
            if (kind === 'textarea') control.rows = 3;
            control.addEventListener('input', () => {
                point[field] = control.value;
                if (kind === 'textarea') autosizeScoringTextareas(card);
                markDraftDirty(false);
            });
            label.appendChild(control);
            (kind === 'input' ? identity : body).appendChild(label);
        });
        const categoryLabel = document.createElement('label');
        categoryLabel.textContent = '\u7c7b\u522b';
        const category = document.createElement('select');
        category.dataset.draftField = 'category';
        category.dataset.roundPosition = roundPosition;
        category.dataset.pointPosition = pointIndex + 1;
        SCORING_CATEGORY_OPTIONS.forEach(([value, label]) => {
            const option = document.createElement('option'); option.value = value; option.textContent = label; option.selected = value === point.category; category.appendChild(option);
        });
        const absenceGuidance = document.createElement('p');
        absenceGuidance.className = 'absence-guidance';
        absenceGuidance.textContent = '仅在 remove 轮使用；分别说明如何观察功能已不存在。';
        const updateAbsenceGuidance = () => { absenceGuidance.hidden = category.value !== 'absence'; };
        updateAbsenceGuidance();
        category.addEventListener('change', () => {
            point.category = category.value;
            updateAbsenceGuidance();
            markDraftDirty(false);
        });
        categoryLabel.appendChild(category);
        const remove = document.createElement('button');
        remove.type = 'button'; remove.className = 'destructive scoring-point-remove'; remove.textContent = '\u5220\u9664\u8bc4\u5206\u70b9'; remove.disabled = draftState.saving; remove.addEventListener('click', () => deleteScoringPoint(draftRoundIdentity(round), pointIndex, remove));
        identity.append(categoryLabel);
        body.prepend(identity);
        body.append(absenceGuidance, remove);
        card.append(summary, body);
        applyPointEditorState(card);
        section.appendChild(card);
    });
    return section;
}

function renderRoundEditor(round) {
    const editor = document.createElement('section');
    editor.className = 'draft-editor';
    const typeLabel = document.createElement('label'); typeLabel.textContent = '\u8f6e\u6b21\u7c7b\u578b';
    const type = document.createElement('select');
    type.dataset.draftField = 'turn_type';
    type.dataset.roundPosition = draftState.active.rounds.indexOf(round) + 1;
    [['', '\u8bf7\u9009\u62e9'], ['build', 'build'], ['add', 'add'], ['modify', 'modify'], ['remove', 'remove']].forEach(([value, label]) => {
        const option = document.createElement('option'); option.value = value; option.textContent = label; option.selected = value === round.turn_type; type.appendChild(option);
    });
    type.addEventListener('change', () => { round.turn_type = type.value; markDraftDirty(); });
    typeLabel.appendChild(type);
    const promptLabel = document.createElement('label'); promptLabel.textContent = '\u672c\u8f6e\u7528\u6237\u9700\u6c42';
    const prompt = document.createElement('textarea'); prompt.rows = 6; prompt.value = round.prompt;
    prompt.dataset.draftField = 'prompt';
    prompt.dataset.roundPosition = draftState.active.rounds.indexOf(round) + 1;
    prompt.addEventListener('input', () => { round.prompt = prompt.value; markDraftDirty(false); });
    promptLabel.appendChild(prompt);
    const helper = document.createElement('p'); helper.className = 'draft-helper'; helper.textContent = '\u53ea\u63cf\u8ff0\u672c\u8f6e\u8981\u505a\u7684\u4e8b\uff1b\u4e0d\u8981\u63d0\u524d\u900f\u9732\u540e\u7eed\u8f6e\u6b21\u3002';
    editor.append(typeLabel, promptLabel, helper, renderScoringPoints(round));
    return editor;
}

function isWarningIssue(issue) {
    return issue.severity === 'warning';
}

function blockingDraftIssues(draft) {
    return (draft?.issues || []).filter(issue => !isWarningIssue(issue));
}

function renderValidation() {
    const panel = document.createElement('aside');
    panel.className = 'draft-validation';
    panel.id = 'draft-validation';
    panel.setAttribute('aria-live', 'polite');
    panel.setAttribute('aria-label', '草稿检查');
    const issues = draftState.active?.issues || [];
    const warnings = issues.filter(isWarningIssue);
    const errors = issues.filter(issue => !isWarningIssue(issue));
    const summary = document.createElement('p');
    summary.className = 'draft-validation-summary';
    summary.textContent = draftState.validationPending
        ? '正在检查草稿…'
        : draftState.validationError
            ? '暂时无法检查草稿。请保存当前内容后重试。'
            : errors.length
                ? `发现 ${errors.length} 个需要修复的问题；保存不会自动改写提示词或评分点。${warnings.length ? `另有 ${warnings.length} 条提醒不影响进入下一阶段。` : ''}`
                : warnings.length
                    ? `有 ${warnings.length} 条提醒仅供参考；当前草稿可进入下一阶段。`
                    : '当前草稿可进入下一阶段。';
    panel.appendChild(summary);
    if (draftState.validationError) {
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = '重新检查草稿';
        retry.addEventListener('click', scheduleDraftValidation);
        panel.appendChild(retry);
    }
    const list = document.createElement('ol');
    list.className = 'draft-validation-list';
    const groups = new Map();
    issues.forEach(issue => {
        const location = issue.location || '未标明位置';
        if (!groups.has(location)) groups.set(location, []);
        groups.get(location).push(issue);
    });
    groups.forEach((groupedIssues, location) => {
        const group = document.createElement('li');
        group.className = 'draft-validation-group';
        const title = document.createElement('strong');
        title.textContent = location;
        const entries = document.createElement('ol');
        groupedIssues.forEach(issue => {
            const item = document.createElement('li');
            item.dataset.severity = isWarningIssue(issue) ? 'warning' : 'error';
            const description = document.createElement('span');
            description.textContent = issue.message;
            const locate = document.createElement('button');
            locate.type = 'button';
            locate.textContent = '定位';
            locate.addEventListener('click', () => focusDraftIssue(issue));
            item.append(description, locate);
            entries.appendChild(item);
        });
        group.append(title, entries);
        list.appendChild(group);
    });
    const blocking = errors.length;
    // A disclosure over an empty list would be noise, so a clean draft keeps the list attached directly.
    if (!issues.length) {
        panel.appendChild(list);
        return panel;
    }
    // A <summary> is matched by neither `#draft-validation [aria-live]` nor `list.querySelectorAll('button')`,
    // which is why the reveal control is a disclosure rather than a button.
    const disclosure = document.createElement('details');
    disclosure.className = 'draft-validation-disclosure';
    const reveal = document.createElement('summary');
    reveal.textContent = `\u67e5\u770b\u660e\u7ec6\uff08${issues.length}\uff09`;
    disclosure.append(reveal, list);
    // Blocking issues force the panel open, so an unfixed draft can never feel ready; the remembered flag
    // stops a re-validation on every keystroke from re-collapsing a panel the author just opened.
    disclosure.open = blocking > 0 || draftState.validationExpanded;
    disclosure.addEventListener('toggle', () => { draftState.validationExpanded = disclosure.open; });
    panel.appendChild(disclosure);
    return panel;
}

function refreshValidationPanel() {
    const current = document.getElementById('draft-validation');
    if (current) current.replaceWith(renderValidation());
}

function renderDraftHistory() {
    const panel = document.createElement('details');
    panel.className = 'draft-history';
    panel.id = 'draft-history';
    const summary = document.createElement('summary');
    summary.textContent = '编辑历史';
    panel.appendChild(summary);
    const content = document.createElement('div');
    content.className = 'draft-history-content';
    if (draftState.historyLoading) {
        content.textContent = '正在加载编辑历史…';
    } else if (draftState.historyError) {
        const message = document.createElement('p');
        message.textContent = '无法加载编辑历史。草稿内容不受影响。';
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = '重新加载编辑历史';
        retry.addEventListener('click', loadDraftHistory);
        content.append(message, retry);
    } else if (!draftState.history?.length) {
        content.textContent = '还没有编辑记录';
    } else {
        const list = document.createElement('ol');
        draftState.history.forEach(event => {
            const item = document.createElement('li');
            item.tabIndex = 0;
            item.textContent = `${new Date(event.created_at).toLocaleString()} · ${event.action}`;
            list.appendChild(item);
        });
        content.appendChild(list);
        if (draftState.historyHasMore) {
            const partial = document.createElement('p');
            partial.textContent = '仅显示部分编辑记录';
            const more = document.createElement('button');
            more.type = 'button';
            more.textContent = '加载更多';
            more.addEventListener('click', () => loadDraftHistory(draftState.history.length));
            content.append(partial, more);
        }
    }
    panel.appendChild(content);
    return panel;
}

function renderDraftSidebar() {
    const side = document.createElement('aside');
    side.className = 'draft-side-panel';
    side.append(renderValidation(), renderDraftHistory());
    return side;
}

function refreshDraftHistory() {
    const current = document.getElementById('draft-history');
    if (current) {
        const replacement = renderDraftHistory();
        replacement.open = current.open;
        current.replaceWith(replacement);
    }
}

async function loadDraftHistory(offset = 0) {
    const draft = draftState.active;
    if (!draft) return;
    const sequence = draftState.historySequence + 1;
    const draftId = draft.id;
    draftState.historySequence = sequence;
    draftState.historyLoading = true;
    draftState.historyError = false;
    refreshDraftHistory();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/history?limit=20&offset=${offset}`);
        if (!response.ok) throw new Error('history unavailable');
        const page = await response.json();
        if (sequence !== draftState.historySequence || draftState.active?.id !== draftId) return;
        draftState.history = offset ? [...(draftState.history || []), ...page.items] : page.items;
        draftState.historyHasMore = page.has_more;
    } catch (error) {
        if (sequence !== draftState.historySequence || draftState.active?.id !== draftId) return;
        draftState.historyError = true;
    } finally {
        if (sequence === draftState.historySequence && draftState.active?.id === draftId) {
            draftState.historyLoading = false;
            refreshDraftHistory();
        }
    }
}

function focusDraftIssue(issue) {
    const draft = draftState.active;
    if (!draft || !issue.round_position) return;
    const round = draft.rounds[issue.round_position - 1];
    if (!round) return;
    draftState.selectedRoundId = round.id;
    renderDraftWorkspace();
    const controls = document.querySelectorAll('[data-draft-field]');
    const control = Array.from(controls).find(candidate => (
        candidate.dataset.draftField === issue.field
        && Number(candidate.dataset.roundPosition) === issue.round_position
        && (!issue.scoring_point_position || Number(candidate.dataset.pointPosition) === issue.scoring_point_position)
    ));
    control?.focus();
}

function draftDocumentPayload(draft) {
    const snapshot = draftSnapshotPayload(draft);
    delete snapshot.base_revision;
    return snapshot;
}

async function scheduleDraftValidation() {
    const draft = draftState.active;
    if (!draft) return;
    const sequence = (draftState.validationSequence || 0) + 1;
    draftState.validationSequence = sequence;
    draftState.validationPending = true;
    draftState.validationError = false;
    refreshValidationPanel();
    try {
        const response = await fetch(`${API}/api/drafts/validate`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(draftDocumentPayload(draft)),
        });
        if (!response.ok) throw new Error('validation unavailable');
        const issues = await response.json();
        if (sequence !== draftState.validationSequence) return;
        draft.issues = issues;
        draftState.validationError = false;
    } catch (error) {
        if (sequence !== draftState.validationSequence) return;
        draftState.validationError = true;
    } finally {
        if (sequence === draftState.validationSequence) {
            draftState.validationPending = false;
            refreshValidationPanel();
        }
    }
}

function laneStorageKey(draft) {
    return `authoring-lane-set:${draft.id}:${draft.revision}`;
}

function draftBatchStorageKey(draft) {
    return `authoring-draft-batch:${draft.id}:${draft.revision}`;
}

function adapterIsCodex(adapter) {
    const identity = `${adapter?.id || ''} ${adapter?.display_name || ''}`.toLowerCase();
    return identity.includes('codex');
}

function laneOperationIsCurrent(sequence, draft) {
    return draftState.laneMode && sequence === draftState.laneSequence
        && draftState.laneTargetId === draft.id
        && (draftState.laneTargetRevision == null || draftState.laneTargetRevision === draft.revision)
        && draftState.active?.id === draft.id && draftState.active?.revision === draft.revision;
}

async function enterLaneMode() {
    const draft = draftState.active;
    if (!draft || draftState.dirty || draft.validation_status !== 'ready' || blockingDraftIssues(draft).length) return;
    stopDraftBatchUpdates();
    draftState.laneSet = null;
    draftState.laneBinding = null;
    draftState.laneExecution = null;
    draftState.laneHistory = [];
    draftState.laneHistoryReadError = false;
    draftState.laneEventGeneration = 0;
    draftState.lanePending = false;
    draftState.lanePendingById = {};
    draftState.laneConversationAttemptById = {};
    draftState.laneBuildExpandedById = {};
    draftState.laneReadError = false;
    draftState.laneNeedsRefresh = false;
    draftState.laneSelection = [];
    draftState.laneNewBuildOpen = false;
    draftState.laneNewBuildAdapterId = '';
    draftState.laneAdapterProbeSequence += 1;
    draftState.laneAdapterCheckingId = '';
    draftState.laneBatch = null;
    draftState.laneBatchAdapterIds = [];
    draftState.laneBatchModelByHarness = {};
    draftState.laneBatchPickerAdapterId = '';
    draftState.laneBatchThroughRound = null;
    draftState.laneBatchPending = false;
    draftState.laneBatchError = '';
    draftState.laneMode = true;
    draftState.laneTargetId = draft.id;
    draftState.laneTargetRevision = draft.revision;
    draftState.laneSelection = draftState.laneSelection || [];
    draftState.laneAdapters = [];
    draftState.laneStatus = '\u6b63\u5728\u8bfb\u53d6 Harness \u4e0e Model \u6e05\u5355\u2026';
    renderLaneWorkspace();
    const sequence = ++draftState.laneSequence;
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/adapters?revision=${encodeURIComponent(draft.revision)}&probe=false`);
        if (!laneOperationIsCurrent(sequence, draft)) return;
        if (!response.ok) throw new Error('adapter discovery failed');
        const data = await response.json();
        if (!laneOperationIsCurrent(sequence, draft)) return;
        draftState.laneAdapters = data.adapters || [];
        const selectable = draftState.laneAdapters.filter(laneAdapterSelectable).length;
        draftState.laneNeedsRefresh = false;
        draftState.laneStatus = data.registry_status === 'empty'
            ? '\u5c1a\u672a\u6ce8\u518c\u9002\u914d\u5668\uff0c\u8bf7\u6ce8\u518c Codex \u540e\u91cd\u8bd5\u3002'
            : data.registry_status === 'unavailable'
            ? '\u6ca1\u6709\u53ef\u7528\u4e8e\u521d\u59cb\u5316\u7684\u9002\u914d\u5668\uff1b\u8bf7\u6ce8\u518c\u6216\u542f\u7528 Codex\uff0c\u4e5f\u53ef\u5237\u65b0\u67e5\u770b\u539f\u56e0\u3002'
            : `\u5df2\u8bfb\u53d6 ${selectable} \u4e2a\u53ef\u9009\u914d\u7f6e\uff1b\u8bf7\u5728\u53f3\u4fa7\u9009\u62e9 Harness \u548c Model\u3002`;
        const storedBinding = localStorage.getItem(laneStorageKey(draft));
        if (storedBinding) await reopenLaneSet(storedBinding, sequence, draft);
        else await recoverCurrentLaneSet(sequence, draft);
        await loadLaneHistory(sequence, draft);
        await recoverDraftBatch(draft);
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) {
            draftState.laneNeedsRefresh = true;
            draftState.laneStatus = '\u65e0\u6cd5\u8bfb\u53d6\u9002\u914d\u5668\u72b6\u6001\u3002\u4e0d\u4f1a\u521b\u5efa\u4efb\u4f55 Lane\u3002\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u91cd\u8bd5\u3002';
        }
    }
    if (laneOperationIsCurrent(sequence, draft)) renderLaneWorkspace();
}

function laneBindingForSelection(laneSet, draft, adapters) {
    return {
        version: 1,
        lane_set_id: laneSet.id,
        expected_lane_count: adapters.length,
        draft_id: draft.id,
        draft_revision: draft.revision,
        adapter_ids: adapters.map(adapter => adapter.id),
    };
}

function storedLaneBinding(value) {
    try {
        const binding = JSON.parse(value);
        return binding && typeof binding === 'object' && !Array.isArray(binding) ? binding : null;
    } catch (_) {
        return null;
    }
}

function responseLaneBinding(laneSet, draft) {
    return laneBindingForSelection(laneSet, draft, Array.isArray(laneSet?.lanes)
        ? laneSet.lanes.map(lane => ({id: lane?.adapter?.id})) : []);
}

async function reopenLaneSet(storedValue, sequence = ++draftState.laneSequence, draft = draftState.active) {
    try {
        const persistedBinding = storedLaneBinding(storedValue);
        const laneSetId = persistedBinding?.lane_set_id || storedValue;
        if (typeof laneSetId !== 'string' || !laneSetId) throw new Error('invalid lane binding');
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(laneSetId)}`);
        if (!laneOperationIsCurrent(sequence, draft)) return;
        if (!response.ok) throw new Error('lane reopen failed');
        const laneSet = await response.json();
        const responseBinding = responseLaneBinding(laneSet, draft);
        const binding = persistedBinding && laneSetIsComplete(laneSet, persistedBinding, draft)
            ? persistedBinding : responseBinding;
        if (!laneOperationIsCurrent(sequence, draft) || !laneSetIsComplete(laneSet, binding, draft)) throw new Error('incomplete lane reopen');
        localStorage.setItem(laneStorageKey(draft), JSON.stringify(binding));
        draftState.laneSet = laneSet;
        draftState.laneBinding = binding;
        await loadLaneExecution(draft, sequence);
        draftState.laneNeedsRefresh = false;
        draftState.laneStatus = '';
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) {
            localStorage.removeItem(laneStorageKey(draft));
            draftState.laneNeedsRefresh = true;
            draftState.laneStatus = '\u65e0\u6cd5\u91cd\u65b0\u6253\u5f00\u5df2\u521d\u59cb\u5316\u7684 Lane\u3002';
        }
    }
}

async function recoverCurrentLaneSet(sequence, draft) {
    const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets?revision=${encodeURIComponent(draft.revision)}`);
    if (!laneOperationIsCurrent(sequence, draft) || response.status === 404) return;
    if (!response.ok) throw new Error('lane recovery failed');
    const laneSet = await response.json();
    const binding = responseLaneBinding(laneSet, draft);
    if (!laneOperationIsCurrent(sequence, draft) || !laneSetIsComplete(laneSet, binding, draft)) throw new Error('incomplete lane recovery');
    localStorage.setItem(laneStorageKey(draft), JSON.stringify(binding));
    draftState.laneSet = laneSet;
    draftState.laneBinding = binding;
    await loadLaneExecution(draft, sequence);
    draftState.laneNeedsRefresh = false;
    draftState.laneStatus = '';
    draftState.laneNewBuildOpen = false;
    draftState.laneNewBuildAdapterId = '';
    draftState.laneAdapterProbeSequence += 1;
    draftState.laneAdapterCheckingId = '';
}

async function loadLaneHistory(sequence, draft) {
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-set-history`);
        if (!laneOperationIsCurrent(sequence, draft)) return;
        if (!response.ok) throw new Error('lane history failed');
        const laneSets = await response.json();
        const historical = (Array.isArray(laneSets) ? laneSets : []).filter(laneSet =>
            laneSet?.draft_id === draft.id && laneSet?.initialization_state === 'ready'
            && laneSet.id !== draftState.laneSet?.id && Array.isArray(laneSet.lanes));
        const records = await Promise.all(historical.map(async laneSet => {
            const executionResponse = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(laneSet.id)}/execution`);
            if (!executionResponse.ok) return null;
            const execution = await executionResponse.json();
            return execution?.draft_id === draft.id && execution?.lane_set_id === laneSet.id
                ? {laneSet, execution} : null;
        }));
        if (!laneOperationIsCurrent(sequence, draft)) return;
        draftState.laneHistory = records.filter(Boolean);
        draftState.laneHistoryReadError = false;
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) draftState.laneHistoryReadError = true;
    }
}

function resetLaneMode() {
    stopLaneExecutionUpdates();
    stopDraftBatchUpdates();
    draftState.laneSequence += 1;
    draftState.laneMode = false;
    draftState.laneTargetId = null;
    draftState.laneTargetRevision = null;
    draftState.laneSet = null;
    draftState.laneBinding = null;
    draftState.laneExecution = null;
    draftState.laneHistory = [];
    draftState.laneHistoryReadError = false;
    draftState.lanePending = false;
    draftState.laneNeedsRefresh = false;
    draftState.laneStatus = '';
    draftState.laneNewBuildOpen = false;
    draftState.laneNewBuildAdapterId = '';
    draftState.laneBuildExpandedById = {};
    draftState.laneAdapterProbeSequence += 1;
    draftState.laneAdapterCheckingId = '';
    draftState.laneBatch = null;
    draftState.laneBatchAdapterIds = [];
    draftState.laneBatchModelByHarness = {};
    draftState.laneBatchPickerAdapterId = '';
    draftState.laneBatchThroughRound = null;
    draftState.laneBatchPending = false;
    draftState.laneBatchError = '';
    draftState.authoringReview = null;
    draftState.authoringExport = null;
}

function leaveLaneMode() {
    resetLaneMode();
    draftState.authoringStage = 'tasks';
    syncAuthoringStageShell();
    renderDraftWorkspace();
}

function laneSelections() {
    return draftState.laneSelection.map(id => draftState.laneAdapters.find(adapter => adapter.id === id)).filter(Boolean);
}

function laneScoringIsComplete(draft) {
    return Array.isArray(draft.rounds) && draft.rounds.length > 0 && draft.rounds.every(round =>
        Array.isArray(round.scoring_points) && round.scoring_points.every(point =>
            point.point_id && point.category && point.operation && point.expected_result));
}

function laneSetIsComplete(laneSet, binding, draft) {
    const namespaceKinds = ['workspace', 'state', 'log', 'checkpoint'];
    const expectedCount = binding?.expected_lane_count;
    const opaqueNamespace = value => typeof value === 'string' && value.length > 0
        && !/[\\/]|^[A-Za-z]:|(^|\\.)\\.($|\\.)/.test(value);
    const frozen = laneSet?.frozen_snapshot;
    if (!Number.isInteger(expectedCount) || expectedCount < 1 || expectedCount > MAX_HARNESS_BUILDS_PER_LANE_SET
        || binding?.version !== 1 || binding?.draft_id !== draft?.id || binding?.draft_revision !== draft?.revision
        || binding?.lane_set_id !== laneSet?.id || !Array.isArray(binding?.adapter_ids)
        || binding.adapter_ids.length !== expectedCount || new Set(binding.adapter_ids).size !== expectedCount
        || laneSet?.initialization_state !== 'ready' || laneSet?.draft_id !== draft?.id || laneSet?.draft_revision !== draft?.revision
        || laneSet?.expected_lane_count !== expectedCount || !Array.isArray(laneSet?.lanes) || laneSet.lanes.length !== expectedCount
        || !frozen || frozen.id !== draft.id || frozen.revision !== draft.revision || typeof frozen.title !== 'string' || !Array.isArray(frozen.rounds)) return false;
    const laneIds = new Set(); const adapterIds = new Set(); const namespaces = new Set();
    return laneSet.lanes.every((lane, index) => {
        const adapter = lane?.adapter;
        if (!lane || lane.ordinal !== index + 1 || lane.label !== `Lane ${index + 1}`
            || typeof lane.id !== 'string' || laneIds.has(lane.id) || typeof adapter?.id !== 'string'
            || adapterIds.has(adapter.id) || adapter.id !== binding.adapter_ids[index]
            || (adapter.display_name !== undefined && typeof adapter.display_name !== 'string')
            || (adapter.kind !== undefined && typeof adapter.kind !== 'string') || typeof adapter.version !== 'string'
            || (adapter.execution_eligible !== undefined && typeof adapter.execution_eligible !== 'boolean')
            || typeof lane.created_at !== 'string' || !lane.namespaces) return false;
        laneIds.add(lane.id); adapterIds.add(adapter.id);
        return namespaceKinds.every(kind => {
            const value = lane.namespaces[kind];
            if (!opaqueNamespace(value) || namespaces.has(value)) return false;
            namespaces.add(value); return true;
        });
    }) && namespaces.size === expectedCount * namespaceKinds.length;
}

// Visual state only, applied in place. The collapse is a CSS clip rather than a <details>, `hidden` or
// `display: none` for three independent reasons: a fixture exists whose round 1 has zero scoring points,
// so any collapse that drops text from innerText would lose an asserted point string whenever the open
// round is the empty one; `.lane-scoring-rail` precedes `.lane-selector`, so a disclosure here would
// steal the first `details summary` from two matrix rows; and a default-open disclosure would break
// those rows' single-open-details count.
function applyLaneRoundState(group) {
    const open = Number(group.dataset.round) === draftState.laneOpenRound;
    group.classList.toggle('is-collapsed', !open);
    group.querySelector('.lane-round-toggle')?.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function renderLaneScoringContext(draft) {
    const rail = document.createElement('aside'); rail.className = 'lane-scoring-rail';
    const total = (draft.rounds || []).reduce((count, round) => count + (round.scoring_points || []).length, 0);
    const heading = document.createElement('h3'); heading.textContent = `\u8bc4\u5206\u70b9\u603b\u89c8\uff08${total}\uff09`; rail.appendChild(heading);
    if (!laneScoringIsComplete(draft)) {
        const incomplete = document.createElement('p'); incomplete.className = 'lane-incomplete'; incomplete.textContent = '\u8bc4\u5206\u70b9\u4fe1\u606f\u4e0d\u5b8c\u6574\uff1b\u8bf7\u8fd4\u56de\u8349\u7a3f\u4fee\u590d\u540e\u518d\u521d\u59cb\u5316\u3002';
        rail.appendChild(incomplete); return rail;
    }
    draft.rounds.forEach((round, index) => {
        const position = index + 1;
        // Still a <section>: `.lane-scoring-rail > section` is targeted by two media queries.
        const section = document.createElement('section'); section.className = 'lane-round-group'; section.dataset.round = String(position);
        const title = document.createElement('h4');
        const toggle = document.createElement('button'); toggle.type = 'button'; toggle.className = 'lane-round-toggle';
        toggle.textContent = `\u7b2c ${position} \u8f6e \u00b7 ${round.turn_type || '\u5f85\u9009\u62e9'} \u00b7 ${round.scoring_points.length} \u9879`;
        const points = document.createElement('div'); points.className = 'lane-round-points'; points.id = `lane-round-points-${position}`;
        toggle.setAttribute('aria-controls', points.id);
        title.appendChild(toggle); section.appendChild(title);
        round.scoring_points.forEach(point => {
            const card = document.createElement('article'); card.className = 'lane-point';
            const id = document.createElement('code'); id.textContent = point.point_id;
            const category = document.createElement('p'); category.className = 'lane-point-kind'; category.textContent = `\u7c7b\u522b: ${point.category} \u00b7 \u64cd\u4f5c: ${point.operation}`;
            const result = document.createElement('p'); result.textContent = `\u9884\u671f\u53ef\u89c2\u5bdf\u7ed3\u679c: ${point.expected_result}`;
            card.append(id, category, result); points.appendChild(card);
        });
        section.appendChild(points);
        // An accordion that mutates classes in place. Re-rendering here would fight the execution poll's
        // re-render and lose focus; reading draftState.laneOpenRound at render time is what makes the
        // author's choice survive those polls.
        toggle.addEventListener('click', () => {
            draftState.laneOpenRound = position;
            rail.querySelectorAll('.lane-round-group').forEach(applyLaneRoundState);
        });
        applyLaneRoundState(section);
        rail.appendChild(section);
    });
    return rail;
}

function laneStateFor(lane, execution = draftState.laneExecution) {
    return execution?.lanes?.find(item => item.lane_id === lane.id)
        || {lane_id: lane.id, status: 'ready', attempts: [], checkpoints: [], available_actions: ['start'], next_round_position: 1, state_generation: 0};
}

function chineseLaneStatus(status, round) {
    const names = {ready: '\u5c31\u7eea', starting: '\u6b63\u5728\u542f\u52a8', running: '\u8fd0\u884c\u4e2d', cancelling: '\u6b63\u5728\u53d6\u6d88', publishing: '\u6b63\u5728\u53d1\u5e03', succeeded: '\u5df2\u5b8c\u6210', failed: '\u672a\u5b8c\u6210', cancelled: '\u5df2\u53d6\u6d88', timed_out: '\u8d85\u65f6', interrupted: '\u5df2\u4e2d\u65ad', blocked: '\u5df2\u963b\u6b62', stale: '\u72b6\u6001\u8fc7\u671f'};
    return `\u7b2c ${round} \u8f6e\uff1a${names[status] || '\u72b6\u6001\u672a\u77e5'}`;
}

function laneStatusRound(state) {
    const checkpoints = Array.isArray(state?.checkpoints) ? state.checkpoints : [];
    const completedRound = checkpoints.reduce((latest, checkpoint) => checkpoint.publish_state === 'ready'
        ? Math.max(latest, Number(checkpoint.round_position) || 0) : latest, 0);
    if (state?.status === 'succeeded' && completedRound > 0) return completedRound;
    const attemptRound = Number(state?.attempts?.[0]?.round_position);
    if (Number.isInteger(attemptRound) && attemptRound > 0) return attemptRound;
    return Math.max(1, Number(state?.next_round_position) || 1);
}

function shortHash(value) {
    return typeof value === 'string' && value.length > 12 ? `${value.slice(0, 12)}\u2026` : (value || '\u672a\u77e5');
}

function setLanePending(laneId, pending) {
    draftState.lanePendingById = {...draftState.lanePendingById, [laneId]: pending};
}

function previewUrlIsSafe(value) {
    try { return new URL(value).origin === previewOrigin; } catch (_) { return false; }
}

function checkpointEntrySegments(value) {
    if (typeof value !== 'string' || value === '' || value.startsWith('/') || value.includes('\\') || /^[A-Za-z]:/.test(value)) return null;
    const segments = value.split('/');
    return segments.every(segment => segment && segment !== '.' && segment !== '..') ? segments : null;
}

function previewUrlMatchesCheckpoint(value, checkpoint) {
    const entry = checkpoint?.entry_path;
    // A checkpoint carrying no entry value falls back to the root entry name, which is exactly the
    // check this guard has always made; an entry that is present but malformed is refused outright
    // so a hostile value can never be laundered into a match.
    const segments = typeof entry === 'string' && entry !== '' ? checkpointEntrySegments(entry) : ['index.html'];
    if (!segments) return false;
    try {
        const url = new URL(value);
        const suffix = [encodeURIComponent(checkpoint.id), ...segments.map(encodeURIComponent)].join('/');
        return url.origin === previewOrigin && url.pathname.endsWith(`/${suffix}`);
    } catch (_) { return false; }
}

function executionProjectionIsCurrent(projection, draft) {
    return projection?.draft_id === draft.id && projection?.draft_revision === draft.revision
        && projection?.lane_set_id === draftState.laneSet?.id && laneOperationIsCurrent(draftState.laneSequence, draft);
}

function appendLaneAction(row, label, ui, describedBy, onClick, destructive = false) {
    const button = document.createElement('button'); button.type = 'button'; button.textContent = label;
    button.dataset.ui = ui; button.setAttribute('aria-describedby', describedBy);
    if (destructive) button.className = 'destructive'; else button.className = 'primary';
    button.addEventListener('click', onClick); row.appendChild(button); return button;
}

function boundedBuildText(value, limit = 12000) {
    const text = typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value, null, 2);
    return text.length <= limit ? text : `[Earlier output omitted]\n${text.slice(-limit)}`;
}

function buildConversationToolLabel(item) {
    const type = String(item?.type || 'tool');
    if (type === 'command_execution') {
        let command = String(item.command || '').replace(/\s+/g, ' ').trim();
        const inner = command.match(/\s-(?:command|c)\s+(['"])(.*)\1$/i);
        if (inner) command = inner[2].trim();
        if (command.length > 72) command = `${command.slice(0, 69).trimEnd()}...`;
        return command ? `Run · ${command}` : 'Run command';
    }
    if (type === 'file_change') {
        const changes = Array.isArray(item.changes) ? item.changes : [];
        if (changes.length === 1) {
            const name = String(changes[0]?.path || 'file').split(/[\\/]/).pop();
            return `Edit · ${name}`;
        }
        return changes.length ? `Edit · ${changes.length} files` : 'Edit files';
    }
    if (type === 'mcp_tool_call') {
        const tool = String(item.tool || item.name || 'tool'); const server = String(item.server || '');
        return server ? `${server} · ${tool}` : tool;
    }
    return type.replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase());
}

function buildConversationItemState(eventType, item) {
    const status = String(item?.status || '').toLowerCase(); const exitCode = item?.exit_code;
    if (['failed', 'error', 'cancelled'].includes(status) || (Number.isInteger(exitCode) && exitCode !== 0)) return 'error';
    if (eventType === 'item.completed' || ['completed', 'complete', 'success'].includes(status)) return 'complete';
    return 'running';
}

function cursorConversationTool(event) {
    if (event?.cloud_tool && typeof event.cloud_tool === 'object' && !Array.isArray(event.cloud_tool)) {
        const cloud = event.cloud_tool; const args = cloud.args && typeof cloud.args === 'object' ? cloud.args : {};
        const name = String(cloud.name || 'tool');
        let item = {type: name, arguments: args, result: cloud.result};
        if (/shell|terminal|command/i.test(name)) item = {...item, type: 'command_execution', command: args.command || args.cmd || JSON.stringify(args)};
        else if (/write|edit|delete/i.test(name)) item = {...item, type: 'file_change', changes: [{kind: name, path: args.path || args.file || ''}]};
        return {kind: 'tool', id: String(event.call_id || `cursor-tool-${Date.now()}`), label: buildConversationToolLabel(item), state: event.subtype === 'completed' ? 'complete' : 'running', item};
    }
    const call = event?.tool_call;
    if (!call || typeof call !== 'object' || Array.isArray(call)) return null;
    const key = Object.keys(call)[0]; const payload = call[key];
    if (!key || !payload || typeof payload !== 'object' || Array.isArray(payload)) return null;
    const args = payload.args && typeof payload.args === 'object' ? payload.args : {};
    const result = payload.result;
    let item = {type: key.replace(/ToolCall$/, '_tool_call').replace(/[A-Z]/g, letter => `_${letter.toLowerCase()}`).replace(/^_/, ''), arguments: args, result};
    if (/shell|terminal|command/i.test(key)) item = {...item, type: 'command_execution', command: args.command || args.cmd || args.script || JSON.stringify(args)};
    else if (/write|edit|delete/i.test(key)) item = {...item, type: 'file_change', changes: [{kind: key.replace(/ToolCall$/, ''), path: args.path || args.file || ''}]};
    return {kind: 'tool', id: String(event.call_id || `cursor-tool-${Date.now()}`), label: buildConversationToolLabel(item), state: event.subtype === 'completed' ? 'complete' : 'running', item};
}

function parseBuildConversation(lines) {
    const entries = []; const positions = new Map(); let parsedEvent = false;
    lines.forEach((line, eventNumber) => {
        let event;
        try { event = JSON.parse(line); } catch (_) { return; }
        if (!event || typeof event !== 'object' || Array.isArray(event)) return;
        parsedEvent = true;
        const eventType = String(event.type || ''); const item = event.item;
        if (['item.started', 'item.completed'].includes(eventType) && item && typeof item === 'object' && !Array.isArray(item)) {
            const id = String(item.id || `event-${eventNumber}`); let entry;
            if (item.type === 'agent_message') {
                const text = String(item.text || '').trim(); if (!text) return;
                entry = {kind: 'assistant', id, text};
            } else {
                entry = {kind: 'tool', id, label: buildConversationToolLabel(item), state: buildConversationItemState(eventType, item), item};
            }
            if (positions.has(id)) entries[positions.get(id)] = entry;
            else { positions.set(id, entries.length); entries.push(entry); }
            return;
        }
        if (eventType === 'assistant') {
            const content = event.message?.content; const delta = Array.isArray(content)
                ? content.filter(part => part?.type === 'text' && typeof part.text === 'string').map(part => part.text).join('') : '';
            if (!delta) return;
            const id = `cursor-assistant-${event.session_id || 'session'}`;
            if (positions.has(id)) entries[positions.get(id)].text += delta;
            else { positions.set(id, entries.length); entries.push({kind: 'assistant', id, text: delta}); }
            return;
        }
        if (eventType === 'tool_call') {
            const entry = cursorConversationTool(event); if (!entry) return;
            if (positions.has(entry.id)) entries[positions.get(entry.id)] = entry;
            else { positions.set(entry.id, entries.length); entries.push(entry); }
            return;
        }
        if (eventType === 'result' && typeof event.result === 'string' && event.result.trim()
            && !entries.some(entry => entry.kind === 'assistant')) entries.push({kind: 'assistant', id: `cursor-result-${event.session_id || 'session'}`, text: event.result.trim()});
        if (['error', 'turn.failed'].includes(eventType)) entries.push({kind: 'error', text: String(event.message || event.error || 'Agent failed.')});
        else if (eventType === 'result' && event.is_error) entries.push({kind: 'error', text: String(event.result || 'Cursor failed.')});
        else if (eventType === 'goal.terminal') entries.push({kind: 'goal', state: event.goal_status === 'complete' ? 'complete' : 'error', text: String(event.message || `Goal ${event.goal_status || 'unknown'}`)});
    });
    if (!entries.length && lines.length) {
        entries.push({kind: parsedEvent ? 'notice' : 'assistant', text: parsedEvent ? 'Agent session started. Waiting for output...' : lines.join('\n'), legacy: !parsedEvent});
    }
    return entries.length > 80 ? entries.slice(-80) : entries;
}

function appendBuildCode(parent, value, className = '') {
    if (value == null || value === '') return;
    const code = document.createElement('pre'); code.className = className; code.textContent = boundedBuildText(value); parent.appendChild(code);
}

function renderBuildConversationTool(entry) {
    const details = document.createElement('details'); details.className = `build-tool build-tool-${entry.state}`; details.dataset.eventId = entry.id;
    details.open = ['running', 'error'].includes(entry.state);
    const summary = document.createElement('summary'); summary.textContent = entry.label; details.appendChild(summary);
    const item = entry.item || {};
    appendBuildCode(details, item.command, 'build-tool-command');
    if (Array.isArray(item.changes) && item.changes.length) appendBuildCode(details, item.changes.map(change => `${change?.kind || 'change'}: ${change?.path || ''}`).join('\n'));
    appendBuildCode(details, item.aggregated_output || item.output);
    for (const [label, field] of [['Arguments', 'arguments'], ['Result', 'result']]) {
        if (item[field] == null || item[field] === '') continue;
        const caption = document.createElement('span'); caption.className = 'build-tool-caption'; caption.textContent = label; details.appendChild(caption);
        appendBuildCode(details, item[field]);
    }
    if (item.error) { const error = document.createElement('p'); error.className = 'build-conversation-error'; error.textContent = boundedBuildText(item.error); details.appendChild(error); }
    if (item.exit_code != null) { const exit = document.createElement('span'); exit.className = 'build-tool-caption'; exit.textContent = `Exit code: ${item.exit_code}`; details.appendChild(exit); }
    return details;
}

function buildAttemptResultText(attempt, roundPosition) {
    const status = attempt?.status || 'ready';
    if (status === 'succeeded') return `第 ${roundPosition} 轮构建完成`;
    if (['starting', 'running'].includes(status)) return `第 ${roundPosition} 轮正在构建`;
    if (status === 'publishing') return `第 ${roundPosition} 轮正在发布 Checkpoint`;
    if (status === 'ready') return `第 ${roundPosition} 轮尚未开始`;
    if (status === 'interrupted') return `第 ${roundPosition} 轮已中断`;
    if (status === 'cancelled' || status === 'cancelling') return `第 ${roundPosition} 轮已取消`;
    if (status === 'timed_out') return `第 ${roundPosition} 轮构建超时`;
    return `第 ${roundPosition} 轮构建失败`;
}

function renderBuildConversation(draft, lane, attempt, checkpoint, roundPosition, lines, omitted, navigation = {}) {
    const section = document.createElement('section'); section.className = 'build-conversation'; section.dataset.ui = 'build-conversation';
    section.setAttribute('aria-label', `${lane.label} 第 ${roundPosition} 轮 Build conversation`);
    const heading = document.createElement('div'); heading.className = 'build-conversation-heading';
    const titleRow = document.createElement('div'); titleRow.className = 'build-conversation-title-row';
    const title = document.createElement('h4'); title.textContent = 'Build conversation'; titleRow.appendChild(title);
    const arrows = document.createElement('div'); arrows.className = 'build-conversation-arrows'; arrows.setAttribute('aria-label', '切换 Build conversation');
    const appendArrow = (label, ui, target) => {
        const button = document.createElement('button'); button.type = 'button'; button.textContent = label; button.dataset.ui = ui; button.disabled = !target;
        const targetLabel = target ? `第 ${target.round_position} 轮 Attempt ${target.attempt_ordinal || 1}` : '没有更多对话';
        button.setAttribute('aria-label', `${label === '←' ? '上一条' : '下一条'} Build conversation：${targetLabel}`); button.title = button.getAttribute('aria-label');
        if (target) button.addEventListener('click', () => navigation.onSelect?.(target.id));
        arrows.appendChild(button);
    };
    appendArrow('←', 'conversation-previous', navigation.previous);
    appendArrow('→', 'conversation-next', navigation.next);
    titleRow.appendChild(arrows);
    const parsed = parseBuildConversation(lines); const assistantCount = parsed.filter(entry => entry.kind === 'assistant').length; const toolCount = parsed.filter(entry => entry.kind === 'tool').length;
    const count = document.createElement('span'); count.textContent = `${assistantCount} 条 Agent 回复 · ${toolCount} 个工具调用`; heading.append(titleRow, count); section.appendChild(heading);
    const timeline = document.createElement('ol'); timeline.className = 'build-conversation-timeline';
    const userItem = document.createElement('li'); userItem.className = 'build-message build-message-user'; userItem.dataset.messageRole = 'user';
    const userBadge = document.createElement('span'); userBadge.className = 'build-message-badge'; userBadge.textContent = `用户 · 第 ${roundPosition} 轮`;
    const prompt = draft.rounds[roundPosition - 1]?.prompt || '暂无可显示的提示词'; const preview = document.createElement('p'); preview.textContent = prompt.length > 280 ? `${prompt.slice(0, 277)}...` : prompt;
    const fullInput = document.createElement('details'); fullInput.className = 'lane-prompt conversation-full-input';
    const fullSummary = document.createElement('summary'); fullSummary.textContent = `查看完整输入 · ${prompt.length.toLocaleString()} 字符`; const fullText = document.createElement('pre'); fullText.textContent = prompt; fullInput.append(fullSummary, fullText);
    userItem.append(userBadge, preview, fullInput); timeline.appendChild(userItem);
    parsed.forEach(entry => {
        const item = document.createElement('li');
        if (entry.kind === 'assistant') {
            item.className = 'build-message build-message-assistant'; item.dataset.messageRole = 'assistant'; if (entry.legacy) item.dataset.format = 'legacy';
            const badge = document.createElement('span'); badge.className = 'build-message-badge'; badge.textContent = entry.legacy ? 'Agent 输出' : laneAdapterConfiguration(lane.adapter).harnessLabel;
            const message = document.createElement('pre'); message.textContent = entry.text; item.append(badge, message);
        } else if (entry.kind === 'tool') { item.className = 'build-tool-row'; item.appendChild(renderBuildConversationTool(entry)); }
        else { item.className = `build-conversation-notice build-conversation-${entry.state || entry.kind}`; item.textContent = entry.text; }
        timeline.appendChild(item);
    });
    const result = document.createElement('li'); result.className = `build-conversation-result result-${attempt?.status || 'ready'}`; result.dataset.ui = 'conversation-result'; result.setAttribute('role', 'status');
    const resultTitle = document.createElement('strong'); resultTitle.textContent = buildAttemptResultText(attempt, roundPosition); result.appendChild(resultTitle);
    if (checkpoint) { const published = document.createElement('span'); published.dataset.ui = 'conversation-checkpoint'; published.textContent = `cp${roundPosition} · 已发布 · ${checkpoint.file_count ?? 0} 个文件 · ${shortHash(checkpoint.artifact_sha256)}`; result.appendChild(published); }
    timeline.appendChild(result); section.appendChild(timeline);
    const raw = document.createElement('details'); raw.className = 'raw-build-log'; raw.dataset.ui = 'raw-build-log';
    const rawSummary = document.createElement('summary'); rawSummary.textContent = `原始日志 · ${attempt?.bounded_log?.line_count ?? lines.length} 行${omitted ? ' · 已截断' : ''}`; raw.appendChild(rawSummary);
    if (omitted) { const notice = document.createElement('p'); notice.className = 'lane-log-truncated'; notice.textContent = `较早输出已省略；当前仅显示最后 ${lines.length} 行或 24 KiB。`; raw.appendChild(notice); }
    const log = document.createElement('pre'); log.className = 'lane-execution-log'; log.dataset.ui = 'live-log'; log.tabIndex = 0; log.setAttribute('role', 'log'); log.setAttribute('aria-live', 'off'); log.setAttribute('aria-label', `${lane.label} 第 ${roundPosition} 轮的原始输出`); log.textContent = lines.length ? lines.join('\n') : `正在等待第 ${roundPosition} 轮输出…`; raw.appendChild(log); section.appendChild(raw);
    return section;
}

function renderExecutionLaneCard(draft, lane, options = {}) {
    const laneSet = options.laneSet || draftState.laneSet;
    const execution = options.execution || draftState.laneExecution;
    const readOnly = Boolean(options.readOnly);
    const sourceDraft = readOnly && laneSet?.frozen_snapshot ? laneSet.frozen_snapshot : draft;
    const state = laneStateFor(lane, execution); const round = Math.max(1, state.next_round_position || 1);
    const total = sourceDraft.rounds?.length || draft.rounds.length; const attempts = Array.isArray(state.attempts) ? state.attempts : [];
    const checkpoints = Array.isArray(state.checkpoints) ? state.checkpoints : [];
    const completedRound = checkpoints.reduce((latest, checkpoint) => checkpoint.publish_state === 'ready' ? Math.max(latest, Number(checkpoint.round_position) || 0) : latest, 0);
    const statusRound = laneStatusRound(state);
    const pending = Boolean(draftState.lanePendingById[lane.id]);
    const selectedAttemptId = draftState.laneConversationAttemptById[lane.id];
    const conversationAttempt = attempts.find(attempt => attempt.id === selectedAttemptId) || attempts[0] || null;
    const conversationIndex = conversationAttempt ? attempts.findIndex(attempt => attempt.id === conversationAttempt.id) : -1;
    const previousConversation = conversationIndex >= 0 && conversationIndex < attempts.length - 1 ? attempts[conversationIndex + 1] : null;
    const nextConversation = conversationIndex > 0 ? attempts[conversationIndex - 1] : null;
    const card = document.createElement('article'); card.className = 'execution-lane-card'; card.dataset.ui = 'execution-lane'; card.dataset.lane = lane.id; card.dataset.laneId = lane.id; card.dataset.round = String(round); card.dataset.attempt = attempts[0]?.id || '';
    const header = document.createElement('header'); header.className = 'execution-lane-heading';
    const title = document.createElement('h3'); title.textContent = `Harness Build ${options.buildNumber || lane.ordinal} \u00b7 ${lane.adapter.display_name || lane.adapter.id}`;
    const meta = document.createElement('p'); meta.className = 'lane-meta'; meta.textContent = readOnly
        ? `${lane.adapter.id} \u00b7 ${lane.adapter.version || '\u7248\u672c\u672a\u77e5'} \u00b7 \u4fee\u8ba2\u7248 ${laneSet?.draft_revision ?? '?'} \u00b7 \u5df2\u5b8c\u6210 ${completedRound} / ${total} \u8f6e`
        : `${lane.adapter.id} \u00b7 ${lane.adapter.version || '\u7248\u672c\u672a\u77e5'} \u00b7 \u7b2c ${round} / ${total} \u8f6e${attempts[0] ? ` \u00b7 Attempt ${attempts[0].attempt_ordinal || attempts.length}` : ''}`;
    const status = document.createElement('p'); status.className = `lane-state-chip state-${readOnly ? 'history' : state.status}`; status.dataset.ui = 'lane-status'; status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite'); status.setAttribute('aria-atomic', 'true');
    status.textContent = readOnly ? `\u5386\u53f2\u8bb0\u5f55 \u00b7 ${checkpoints.length} \u4e2a Checkpoint` : chineseLaneStatus(state.status, statusRound); status.setAttribute('aria-label', `${lane.label}\uff1a${status.textContent}`);
    const predecessorReady = round <= 1 || checkpoints.some(checkpoint => checkpoint.round_position === round - 1 && checkpoint.publish_state === 'ready' && checkpoint.preview_url);
    const source = document.createElement('p'); source.className = 'lane-source'; source.id = `lane-source-${lane.id}`; source.dataset.ui = 'round-source'; source.dataset.lane = lane.id; source.dataset.round = String(round);
    source.textContent = readOnly ? '\u53ea\u8bfb\u5386\u53f2 Build\uff1b\u9884\u89c8\u548c\u5bf9\u8bdd\u4e0d\u4f1a\u5f71\u54cd\u5f53\u524d Build' : round <= 1 ? '\u5df2\u521d\u59cb\u5316\u5de5\u4f5c\u533a' : predecessorReady ? `\u4ece cp${round - 1} \u7ee7\u7eed` : '\u7f3a\u5c11\u5df2\u9a8c\u8bc1\u7684\u4e0a\u4e00\u8f6e Checkpoint';
    const metaRow = document.createElement('div'); metaRow.className = 'lane-meta-row'; metaRow.append(meta, source);
    header.append(title, status, metaRow); card.appendChild(header);
    if (!readOnly && (state.status === 'blocked' || state.blocking_reason?.code === 'checkpoint_invalid' || !predecessorReady)) {
        const blocked = document.createElement('p'); blocked.className = 'lane-read-error'; blocked.dataset.ui = 'blocked-round'; blocked.textContent = '\u65e0\u6cd5\u9a8c\u8bc1 Checkpoint\uff1b\u672a\u63d0\u4f9b\u9884\u89c8\u3002'; card.appendChild(blocked);
        const invalid = document.createElement('span'); invalid.dataset.ui = 'checkpoint-invalid'; invalid.textContent = '\u65e0\u6cd5\u9a8c\u8bc1 Checkpoint'; blocked.appendChild(invalid);
    } else if (!readOnly && state.status === 'stale') {
        const stale = document.createElement('p'); stale.className = 'lane-read-error'; stale.dataset.ui = 'stale-state'; stale.textContent = 'Lane \u72b6\u6001\u5df2\u53d8\u5316\u3002\u8bf7\u5237\u65b0\u540e\u518d\u6267\u884c\u64cd\u4f5c\u3002'; card.appendChild(stale);
    }
    if (!readOnly && draftState.laneReadError) { const readError = document.createElement('p'); readError.className = 'lane-read-error'; readError.dataset.ui = 'lane-read-error'; readError.textContent = '\u65e0\u6cd5\u8bfb\u53d6 Lane \u6267\u884c\u72b6\u6001\u3002\u4e0d\u4f1a\u542f\u52a8\u6216\u8986\u76d6\u4efb\u4f55\u8f6e\u6b21\uff1b\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u5237\u65b0\u3002'; card.appendChild(readError); }
    const actions = document.createElement('div'); actions.className = 'execution-lane-actions';
    const refreshOnly = draftState.laneReadError || ['publishing', 'blocked', 'stale'].includes(state.status) || state.blocking_reason?.code === 'checkpoint_invalid' || !predecessorReady;
    const busy = ['starting', 'running', 'cancelling'].includes(state.status);
    if (!readOnly) appendLaneAction(actions, '\u6253\u5f00 Workspace', 'open-workspace', source.id, trigger => openLaneWorkspace(draft, lane, trigger.currentTarget));
    if (!readOnly && (refreshOnly || state.available_actions?.includes('refresh_state'))) appendLaneAction(actions, '\u5237\u65b0 Lane \u72b6\u6001', 'refresh-lane', source.id, () => loadLaneExecution(draft));
    if (!readOnly && !refreshOnly && !pending && state.status !== 'cancelling' && state.available_actions?.includes('cancel')) appendLaneAction(actions, `\u53d6\u6d88\u7b2c ${round} \u8f6e`, 'cancel-round', source.id, trigger => showCancelDialog(trigger.currentTarget, lane, state, () => laneCommand(draft, lane, state, 'cancel')), true);
    if (!readOnly && !refreshOnly && !pending && state.status === 'interrupted') appendLaneAction(actions, `\u6062\u590d\u7b2c ${round} \u8f6e`, 'resume-round', source.id, () => laneCommand(draft, lane, state, 'resume'));
    else if (!readOnly && !refreshOnly && !pending && state.available_actions?.includes('retry')) appendLaneAction(actions, `\u91cd\u8bd5\u7b2c ${round} \u8f6e`, 'retry-round', source.id, () => laneCommand(draft, lane, state, 'retry'));
    else if (!readOnly && !refreshOnly && !busy && !pending && state.available_actions?.includes('start') && lane.adapter.execution_eligible !== false) appendLaneAction(actions, `\u8fd0\u884c\u7b2c ${round} \u8f6e`, 'start-round', source.id, () => startLaneRound(draft, lane, state));
    if (!readOnly && !refreshOnly && !busy && !pending && state.status === 'succeeded' && completedRound > 0 && lane.adapter.execution_eligible !== false) {
        const targetRound = completedRound;
        const predecessor = checkpoints.find(checkpoint => checkpoint.round_position === targetRound - 1 && checkpoint.publish_state === 'ready') || null;
        appendLaneAction(actions, `\u91cd\u6784\u5f53\u524d\u7b2c ${targetRound} \u8f6e`, 'rebuild-current-round', source.id, trigger => showRebuildDialog(
            trigger.currentTarget, lane, targetRound, predecessor,
            () => rebuildLaneRound(draft, lane, state, targetRound, predecessor),
        ));
    }
    if (!readOnly && pending) { const pendingText = document.createElement('p'); pendingText.className = 'lane-pending'; pendingText.textContent = state.status === 'running' ? `\u6b63\u5728\u7ec8\u6b62\u7b2c ${round} \u8f6e\u7684\u5b8c\u6574\u8fdb\u7a0b\u6811\u2026` : `\u6b63\u5728\u542f\u52a8\u7b2c ${round} \u8f6e\u2026`; actions.appendChild(pendingText); }
    card.appendChild(actions);
    let lines = (conversationAttempt?.log_tail || []).slice(-200); let omitted = Boolean(conversationAttempt?.bounded_log?.truncated);
    while (new TextEncoder().encode(lines.join('\n')).length > 24 * 1024) { lines = lines.slice(1); omitted = true; }
    const selectedRound = Number(conversationAttempt?.round_position);
    const conversationRound = Number.isInteger(selectedRound) && selectedRound > 0 ? selectedRound : round;
    const matchingCheckpoint = checkpoints.find(checkpoint => checkpoint.publish_state === 'ready' && (
        checkpoint.attempt_id ? checkpoint.attempt_id === conversationAttempt?.id : checkpoint.round_position === conversationRound
    ));
    card.appendChild(renderBuildConversation(sourceDraft, lane, conversationAttempt, matchingCheckpoint, conversationRound, lines, omitted, {
        previous: previousConversation,
        next: nextConversation,
        onSelect: attemptId => { draftState.laneConversationAttemptById = {...draftState.laneConversationAttemptById, [lane.id]: attemptId}; renderLaneWorkspace(); },
    }));
    // Attempts and checkpoints are short lists that read as a pair; side by side they cost one screen
    // section instead of two.
    const columns = document.createElement('div'); columns.className = 'lane-card-columns'; card.appendChild(columns);
    const ledgerColumn = document.createElement('section'); ledgerColumn.className = 'lane-card-column'; columns.appendChild(ledgerColumn);
    const ledgerTitle = document.createElement('h4'); ledgerTitle.textContent = '\u5c1d\u8bd5\u8bb0\u5f55'; ledgerColumn.appendChild(ledgerTitle);
    const ledger = document.createElement('ol'); ledger.className = 'lane-attempt-ledger';
    if (!attempts.length) { const empty = document.createElement('li'); empty.dataset.ui = 'empty-attempts'; empty.textContent = '\u5c1a\u672a\u8fd0\u884c\u4efb\u4f55\u8f6e\u6b21\uff1b\u4ece\u7b2c 1 \u8f6e\u5f00\u59cb\u3002'; ledger.appendChild(empty); }
    attempts.forEach((attempt, index) => {
        const item = document.createElement('li'); item.dataset.attempt = attempt.id; item.dataset.round = String(attempt.round_position || round);
        const time = attempt.finished_at || attempt.started_at || attempt.created_at || '';
        const label = document.createElement('span'); label.textContent = `Attempt ${attempt.attempt_ordinal || attempts.length - index}\uff1a${chineseLaneStatus(attempt.status, attempt.round_position || round)}${time ? ` \u00b7 ${time}` : ''}${attempt.terminal_reason ? ` \u00b7 ${attempt.terminal_reason}` : ''}`;
        const view = document.createElement('button'); view.type = 'button'; view.dataset.ui = 'view-build-conversation'; view.dataset.conversationAttempt = attempt.id; view.textContent = `\u67e5\u770b\u7b2c ${attempt.round_position || round} \u8f6e\u5bf9\u8bdd`;
        view.setAttribute('aria-pressed', String(conversationAttempt?.id === attempt.id));
        view.addEventListener('click', () => { draftState.laneConversationAttemptById = {...draftState.laneConversationAttemptById, [lane.id]: attempt.id}; renderLaneWorkspace(); });
        item.append(label, view); ledger.appendChild(item);
    }); ledgerColumn.appendChild(ledger);
    const checkpointColumn = document.createElement('section'); checkpointColumn.className = 'lane-card-column'; columns.appendChild(checkpointColumn);
    const checkpointTitle = document.createElement('h4'); checkpointTitle.textContent = 'Checkpoint'; checkpointColumn.appendChild(checkpointTitle);
    const checkpointList = document.createElement('ol'); checkpointList.className = 'checkpoint-list';
    if (!checkpoints.length) { const empty = document.createElement('li'); empty.textContent = '\u5c1a\u65e0\u53ef\u9884\u89c8\u7684 Checkpoint\u3002'; checkpointList.appendChild(empty); }
    checkpoints.forEach(checkpoint => {
        const item = document.createElement('li'); item.className = 'checkpoint-card'; item.dataset.ui = checkpoint.publish_state === 'ready' ? 'checkpoint-card' : 'checkpoint-invalid'; item.dataset.lane = lane.id; item.dataset.round = String(checkpoint.round_position || round); item.dataset.checkpoint = checkpoint.id;
        const cpRound = checkpoint.round_position || round; const checkpointName = document.createElement('strong'); checkpointName.textContent = `cp${cpRound} \u00b7 ${checkpoint.publish_state === 'ready' ? '\u5df2\u53d1\u5e03' : '\u65e0\u6cd5\u9a8c\u8bc1'}`; item.appendChild(checkpointName);
        const metadata = document.createElement('p'); metadata.textContent = `SHA-256 ${shortHash(checkpoint.artifact_sha256)} \u00b7 ${checkpoint.file_count ?? 0} \u4e2a\u6587\u4ef6 \u00b7 ${checkpoint.entry_path || 'index.html'}`; metadata.title = `prompt SHA-256: ${checkpoint.prompt_sha256 || ''}\nartifact SHA-256: ${checkpoint.artifact_sha256 || ''}`; item.appendChild(metadata);
        const canPreview = checkpoint.publish_state === 'ready' && checkpoint.preview_url && previewUrlMatchesCheckpoint(checkpoint.preview_url, checkpoint);
        if (canPreview) {
            const previewActions = document.createElement('div'); previewActions.className = 'checkpoint-actions';
            appendLaneAction(previewActions, `\u52a0\u8f7d cp${cpRound} \u9884\u89c8`, 'load-preview', source.id, () => mountCheckpointPreview(item, lane, checkpoint, checkpoint.preview_url));
            if (!readOnly && !refreshOnly && !busy && !pending && cpRound < total && lane.adapter.execution_eligible !== false) appendLaneAction(previewActions, `\u57fa\u4e8e cp${cpRound} \u6784\u5efa\u7b2c ${cpRound + 1} \u8f6e`, 'build-from-checkpoint', source.id, trigger => showRebuildDialog(
                trigger.currentTarget, lane, cpRound + 1, checkpoint,
                () => rebuildLaneRound(draft, lane, state, cpRound + 1, checkpoint),
            ));
            const open = document.createElement('a'); open.href = checkpoint.preview_url; open.target = '_blank'; open.rel = 'noopener'; open.textContent = `\u5728\u65b0\u6807\u7b7e\u9875\u6253\u5f00 cp${cpRound}`; open.className = 'preview-open'; previewActions.appendChild(open); item.appendChild(previewActions);
        } else if (checkpoint.publish_state !== 'ready') { const invalid = document.createElement('p'); invalid.textContent = 'Checkpoint \u65e0\u6cd5\u9a8c\u8bc1\uff1b\u672a\u63d0\u4f9b\u9884\u89c8\u3002'; item.appendChild(invalid); }
        checkpointList.appendChild(item);
    }); checkpointColumn.appendChild(checkpointList);
    return card;
}

function mountCheckpointPreview(checkpointCard, lane, checkpoint, url) {
    if (!previewUrlMatchesCheckpoint(url, checkpoint)) return;
    checkpointCard.closest('.execution-lane-card')?.querySelectorAll('.checkpoint-preview').forEach(item => item.remove());
    const preview = document.createElement('section'); preview.className = 'checkpoint-preview';
    const identity = document.createElement('p'); identity.textContent = `\u9884\u89c8\uff1a${lane.label} \u00b7 cp${checkpoint.round_position} \u00b7 ${shortHash(checkpoint.artifact_sha256)}`;
    const frame = document.createElement('iframe'); frame.title = `${lane.label} cp${checkpoint.round_position} \u9884\u89c8`; frame.loading = 'lazy'; frame.setAttribute('sandbox', 'allow-scripts allow-pointer-lock'); frame.src = url;
    const overlay = document.createElement('button'); overlay.type = 'button'; overlay.className = 'iframe-overlay'; overlay.textContent = '\u70b9\u51fb\u540e\u805a\u7126\u6e38\u620f\u4ee5\u4f7f\u7528\u952e\u76d8\u8f93\u5165'; overlay.addEventListener('click', () => { frame.focus(); overlay.remove(); });
    preview.append(identity, frame, overlay); checkpointCard.appendChild(preview);
}

function harnessBuildEntries() {
    const entries = draftState.laneHistory.flatMap(record => record.laneSet.lanes.map(lane => ({
        lane, laneSet: record.laneSet, execution: record.execution, readOnly: true,
        createdAt: lane.created_at || record.laneSet.created_at || '',
    })));
    if (draftState.laneSet) draftState.laneSet.lanes.forEach(lane => entries.push({
        lane, laneSet: draftState.laneSet, execution: draftState.laneExecution, readOnly: false,
        createdAt: lane.created_at || draftState.laneSet.created_at || '',
    }));
    return entries.sort((left, right) => left.createdAt.localeCompare(right.createdAt) || left.lane.ordinal - right.lane.ordinal)
        .map((entry, index) => ({...entry, buildNumber: index + 1}));
}

function renderHarnessBuildItem(draft, entry) {
    const state = laneStateFor(entry.lane, entry.execution);
    const checkpoints = Array.isArray(state.checkpoints) ? state.checkpoints : [];
    const item = document.createElement('details'); item.className = 'harness-build-item'; item.dataset.ui = 'harness-build-item'; item.dataset.lane = entry.lane.id;
    item.open = Object.hasOwn(draftState.laneBuildExpandedById, entry.lane.id)
        ? Boolean(draftState.laneBuildExpandedById[entry.lane.id])
        : !entry.readOnly;
    item.addEventListener('toggle', () => { draftState.laneBuildExpandedById[entry.lane.id] = item.open; });
    const summary = document.createElement('summary'); summary.className = 'harness-build-item-summary'; summary.dataset.ui = 'harness-build-item-summary';
    const identity = document.createElement('span'); identity.className = 'harness-build-item-identity'; identity.textContent = `Harness Build ${entry.buildNumber} · ${entry.lane.adapter.display_name || entry.lane.adapter.id}`;
    const status = document.createElement('span'); status.className = `lane-state-chip state-${entry.readOnly ? 'history' : state.status}`;
    status.textContent = entry.readOnly ? `历史记录 · ${checkpoints.length} 个 Checkpoint` : chineseLaneStatus(state.status, laneStatusRound(state));
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'destructive harness-build-delete'; remove.dataset.ui = 'delete-harness-build'; remove.textContent = '删除 Build'; remove.disabled = Boolean(draftState.lanePendingById[entry.lane.id]);
    remove.addEventListener('click', event => {
        event.preventDefault(); event.stopPropagation();
        showDeleteHarnessBuildDialog(remove, entry, () => deleteHarnessBuild(draft, entry));
    });
    summary.append(identity, status, remove); item.append(summary, renderExecutionLaneCard(draft, entry.lane, entry));
    return item;
}

function renderExecutionLanes(draft) {
    const section = document.createElement('section'); section.className = 'execution-lanes';
    harnessBuildEntries().forEach(entry => section.appendChild(renderHarnessBuildItem(draft, entry)));
    return section;
}

function showDeleteHarnessBuildDialog(returnFocus, entry, confirm) {
    const host = document.createElement('div'); host.className = 'draft-dialog-backdrop';
    const dialog = document.createElement('section'); dialog.className = 'draft-dialog'; dialog.dataset.ui = 'delete-harness-build-dialog'; dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true');
    const title = document.createElement('h3'); title.id = 'delete-harness-build-title'; title.textContent = `删除 Harness Build ${entry.buildNumber}？`;
    const body = document.createElement('p'); body.id = 'delete-harness-build-body'; body.textContent = '该 Build 的 Workspace、Attempt、Checkpoint 和人工复核都会被删除；其他 Build 与题目不会受影响。此操作无法撤销。';
    dialog.setAttribute('aria-labelledby', title.id); dialog.setAttribute('aria-describedby', body.id);
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '取消';
    const confirmButton = document.createElement('button'); confirmButton.type = 'button'; confirmButton.className = 'destructive'; confirmButton.textContent = '确认删除 Build';
    const dismiss = () => { host.remove(); returnFocus?.focus(); };
    close.addEventListener('click', dismiss); confirmButton.addEventListener('click', async () => { confirmButton.disabled = true; await confirm(); dismiss(); });
    dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); dismiss(); return; }
        if (event.key === 'Tab') { event.preventDefault(); (document.activeElement === close ? confirmButton : close).focus(); }
    });
    dialog.append(title, body, close, confirmButton); host.appendChild(dialog); document.body.appendChild(host); close.focus();
}

async function deleteHarnessBuild(draft, entry) {
    if (draftState.lanePendingById[entry.lane.id]) return;
    draftState.lanePendingById[entry.lane.id] = true;
    draftState.laneStatus = `正在删除 Harness Build ${entry.buildNumber}…`;
    renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(entry.laneSet.id)}/lanes/${encodeURIComponent(entry.lane.id)}`, {method: 'DELETE'});
        if (!response.ok) {
            const payload = await response.json().catch(() => ({}));
            const code = payload?.detail?.code;
            if (code === 'harness_build_active') throw new Error('active');
            if (code === 'harness_build_exported') throw new Error('exported');
            throw new Error('delete failed');
        }
        if (entry.laneSet.id === draftState.laneSet?.id) localStorage.removeItem(laneStorageKey(draft));
        await enterLaneMode();
    } catch (error) {
        delete draftState.lanePendingById[entry.lane.id];
        draftState.laneBuildExpandedById[entry.lane.id] = true;
        draftState.laneStatus = error.message === 'active'
            ? '该 Build 正在运行；请先取消当前轮次，再删除。'
            : error.message === 'exported'
            ? '该 Build 已用于冻结导出，为保留不可变来源，不能删除。'
            : '删除 Build 失败；现有 Build 与 Checkpoint 未被修改。';
        renderLaneWorkspace();
    }
}

function showCancelDialog(returnFocus, lane, state, confirm) {
    const host = document.createElement('div'); host.className = 'draft-dialog-backdrop';
    const dialog = document.createElement('section'); dialog.className = 'draft-dialog'; dialog.dataset.ui = 'cancel-dialog'; dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true');
    const round = state.next_round_position || state.attempts?.[0]?.round_position || 1;
    const title = document.createElement('h3'); title.id = 'cancel-dialog-title'; title.textContent = `\u53d6\u6d88\u7b2c ${round} \u8f6e\uff1f`;
    const body = document.createElement('p'); body.id = 'cancel-dialog-body'; body.textContent = `\u8fd9\u4f1a\u7ec8\u6b62 ${lane.label} \u5f53\u524d Attempt \u7684\u5b8c\u6574\u8fdb\u7a0b\u6811\u3002\u672a\u5b8c\u6210\u6587\u4ef6\u4e0d\u4f1a\u6210\u4e3a Checkpoint\uff0c\u5df2\u6709 Attempt \u548c Checkpoint \u4f1a\u4fdd\u7559\u3002`;
    dialog.setAttribute('aria-labelledby', title.id); dialog.setAttribute('aria-describedby', body.id);
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '\u5173\u95ed';
    const confirmButton = document.createElement('button'); confirmButton.type = 'button'; confirmButton.className = 'destructive'; confirmButton.textContent = `\u786e\u8ba4\u53d6\u6d88\u7b2c ${round} \u8f6e`;
    const dismiss = () => { host.remove(); returnFocus?.focus(); };
    close.addEventListener('click', dismiss); confirmButton.addEventListener('click', async () => { confirmButton.disabled = true; await confirm(); dismiss(); });
    dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); dismiss(); return; }
        if (event.key === 'Tab') { event.preventDefault(); (document.activeElement === close ? confirmButton : close).focus(); }
    });
    dialog.append(title, body, close, confirmButton); host.appendChild(dialog); document.body.appendChild(host); close.focus();
}

function showRebuildDialog(returnFocus, lane, roundPosition, predecessor, confirm) {
    const host = document.createElement('div'); host.className = 'draft-dialog-backdrop';
    const dialog = document.createElement('section'); dialog.className = 'draft-dialog'; dialog.dataset.ui = 'rebuild-dialog'; dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true');
    const title = document.createElement('h3'); title.id = 'rebuild-dialog-title'; title.textContent = `\u91cd\u65b0\u6784\u5efa\u7b2c ${roundPosition} \u8f6e\uff1f`;
    const base = predecessor ? `cp${predecessor.round_position}` : '\u521d\u59cb\u5de5\u4f5c\u533a';
    const body = document.createElement('p'); body.id = 'rebuild-dialog-body'; body.textContent = `\u5c06\u4ece${base}\u542f\u52a8\u65b0 Attempt\u3002\u7b2c ${roundPosition} \u8f6e\u53ca\u4e4b\u540e\u7684 Checkpoint \u548c\u4eba\u5de5\u590d\u6838\u4f1a\u5931\u6548\uff1b\u65e7 Attempt \u4e0e Build conversation \u4ecd\u4fdd\u7559\u53ef\u67e5\u3002`;
    dialog.setAttribute('aria-labelledby', title.id); dialog.setAttribute('aria-describedby', body.id);
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '\u5173\u95ed';
    const confirmButton = document.createElement('button'); confirmButton.type = 'button'; confirmButton.className = 'destructive'; confirmButton.textContent = `\u786e\u8ba4\u91cd\u6784\u7b2c ${roundPosition} \u8f6e`;
    const dismiss = () => { host.remove(); returnFocus?.focus(); };
    close.addEventListener('click', dismiss); confirmButton.addEventListener('click', async () => { confirmButton.disabled = true; await confirm(); dismiss(); });
    dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); dismiss(); return; }
        if (event.key === 'Tab') { event.preventDefault(); (document.activeElement === close ? confirmButton : close).focus(); }
    });
    dialog.append(title, body, close, confirmButton); host.appendChild(dialog); document.body.appendChild(host); close.focus();
}

function reviewState() {
    if (!draftState.authoringReview) draftState.authoringReview = {
        generation: 0, activeKey: null, projection: null, selected: null, previewLoaded: false,
        selectedBuildKey: '',
        forms: {}, pending: {}, stale: {}, reviewerName: '', reviewerError: '', status: '', statusKind: '', readError: false, loading: null, returnFocus: null,
    };
    return draftState.authoringReview;
}

function exportState() {
    if (!draftState.authoringExport) draftState.authoringExport = {generation: 0, selectedLaneIds: [], candidates: null, preflight: null, version: null, versionSourceKey: undefined, pending: {}, status: '', error: '', handoffSeed: null, focusControl: ''};
    return draftState.authoringExport;
}

function exportOperation() {
    const draft = draftState.active; const state = exportState();
    return {generation: state.generation, draftId: draft?.id, revision: draft?.revision, laneSetId: draftState.laneSet?.id, laneSetRevision: draftState.laneSet?.draft_revision};
}

function exportIsCurrent(operation) {
    const state = exportState(); const draft = draftState.active;
    return draftState.laneMode && draftState.longHorizonMode !== 'history' && operation.generation === state.generation
        && operation.draftId === draft?.id && operation.revision === draft?.revision && operation.laneSetId === draftState.laneSet?.id
        && operation.laneSetRevision === draftState.laneSet?.draft_revision;
}

function exportUrl(suffix = '') {
    return `${API}/api/drafts/${encodeURIComponent(draftState.active.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}/export${suffix}`;
}

function exportText(parent, tag, text, className = '') {
    const node = document.createElement(tag); if (className) node.className = className; node.textContent = text; parent.appendChild(node); return node;
}

async function loadExportCandidates() {
    const state = exportState(); const operation = exportOperation(); const key = `candidates:${operation.generation}`;
    if (state.pending.candidates) return;
    state.pending.candidates = key;
    try {
        const response = await fetch(exportUrl('/candidates'));
        const payload = await response.json(); if (!response.ok) throw new Error('candidates');
        if (!exportIsCurrent(operation)) return;
        state.candidates = Array.isArray(payload.candidates) ? payload.candidates : [];
    } catch (_) { if (exportIsCurrent(operation)) { state.candidates = []; state.error = '\u65e0\u6cd5\u8bfb\u53d6\u5bfc\u51fa\u5de5\u4f5c\u533a\u3002\u4e0d\u4f1a\u731c\u6d4b\u6765\u6e90\u3001\u590d\u7528\u65e7 ZIP \u6216\u63d0\u4ea4\u4efb\u4f55\u8def\u5f84\uff1b\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u5237\u65b0\u3002'; } }
    finally { if (state.pending.candidates === key) delete state.pending.candidates; if (exportIsCurrent(operation)) renderLaneWorkspace(); }
}

class AuthoringExportStaleError extends Error {}

const EXPORT_FINDING_GROUPS = [
    {id: 'round', label: '\u8f6e\u6b21', codes: ['missing_rounds']},
    {id: 'checkpoint', label: 'Checkpoint', codes: ['checkpoint_not_ready']},
    {id: 'scoring_point', label: '\u8bc4\u5206\u70b9', codes: ['review_unsaved']},
    {id: 'final_regression', label: '\u7ec8\u5c40\u56de\u5f52', codes: ['final_regression_unsaved']},
];

const EXPORT_FINDING_REASONS = {
    missing_rounds: '\u4efb\u52a1\u8349\u7a3f\u6ca1\u6709\u4efb\u4f55\u8f6e\u6b21',
    checkpoint_not_ready: '\u7f3a\u5c11\u5df2\u9a8c\u8bc1 Checkpoint',
    review_unsaved: '\u4eba\u5de5\u7ed3\u8bba\u672a\u4fdd\u5b58',
    final_regression_unsaved: '\u4eba\u5de5\u7ed3\u8bba\u672a\u4fdd\u5b58',
};

const EXPORT_RETURN_LABELS = {
    return_to_authoring: '\u8fd4\u56de\u8349\u7a3f',
    return_to_execution: '\u8fd4\u56de Lane \u8fd0\u884c',
    return_to_review: '\u8fd4\u56de\u4eba\u5de5\u590d\u6838',
};

function exportReturnControl(parent, action, laneId) {
    if (!EXPORT_RETURN_LABELS[action]) return null;
    const back = document.createElement('button'); back.type = 'button'; back.dataset.ui = 'export-lane-return'; back.dataset.returnAction = action; back.textContent = EXPORT_RETURN_LABELS[action];
    // Findings only choose a trusted local destination; no server-provided value becomes a selector or URL.
    back.addEventListener('click', () => {
        if (action === 'return_to_review') { showView('authoring-review'); return; }
        const target = action === 'return_to_authoring'
            ? document.querySelector('.lane-header button')
            : document.querySelector(laneId ? `[data-ui="execution-lane"][data-lane="${CSS.escape(laneId)}"]` : '[data-ui="execution-lane"]');
        if (!target) return;
        target.scrollIntoView({block: 'start'}); target.tabIndex = -1; target.focus();
    });
    parent.appendChild(back); return back;
}

function exportFindingText(issue, laneById) {
    const location = issue.location || {}; const lane = laneById.get(location.lane_id); const parts = [];
    if (lane) parts.push(lane.label);
    if (location.round_position) parts.push(`\u7b2c ${location.round_position} \u8f6e`);
    if (issue.code === 'final_regression_unsaved') parts.push('\u7ec8\u5c40\u56de\u5f52');
    if (location.scoring_point_id) parts.push(`\u8bc4\u5206\u70b9 ${shortHash(location.scoring_point_id)}`);
    parts.push(EXPORT_FINDING_REASONS[issue.code] || issue.code);
    return parts.join(' \u00b7 ');
}

function exportBlockedReasonCopy(candidate) {
    const missing = Array.from({length: candidate.total_rounds || 0}, (_, index) => index + 1).find(position => !(candidate.ready_round_positions || []).includes(position));
    if (candidate.reason === 'checkpoint_not_ready') return `\u7b2c ${missing || candidate.total_rounds} \u8f6e\u8fd8\u6ca1\u6709\u5df2\u9a8c\u8bc1\u7684 Checkpoint\uff1b\u8bf7\u5148\u5b8c\u6210\u8be5\u8f6e\u8fd0\u884c\u3002`;
    if (candidate.reason === 'final_regression_unsaved') return '\u7ec8\u5c40\u56de\u5f52\u8fd8\u6709\u672a\u4fdd\u5b58\u7684\u4eba\u5de5\u7ed3\u8bba\uff1b\u8bf7\u5148\u5b8c\u6210\u4eba\u5de5\u590d\u6838\u3002';
    return '\u8fd8\u6709\u8bc4\u5206\u70b9\u7684\u4eba\u5de5\u7ed3\u8bba\u6ca1\u6709\u4fdd\u5b58\uff1b\u8bf7\u5148\u5b8c\u6210\u4eba\u5de5\u590d\u6838\u3002';
}

function renderExportBlockedCandidate(parent, candidate, lane) {
    const card = document.createElement('div'); card.className = 'export-lane-blocked'; card.dataset.ui = 'export-lane-blocked'; card.dataset.lane = candidate.lane_id;
    exportText(card, 'p', `${lane.label} \u00b7 ${lane.adapter.display_name || lane.adapter.id} \u00b7 ${lane.adapter.id} \u00b7 ${lane.adapter.version || '\u7248\u672c\u672a\u77e5'} \u00b7 \u4e0d\u53ef\u5bfc\u51fa`, 'export-lane-blocked-identity');
    exportText(card, 'p', exportBlockedReasonCopy(candidate), 'export-lane-blocked-reason');
    exportReturnControl(card, candidate.return_action, candidate.lane_id); parent.appendChild(card);
}

function changeExportSelection(laneId, checked, input) {
    const state = exportState(); const selected = state.selectedLaneIds.filter(id => id !== laneId);
    const capped = checked && selected.length >= 2;
    if (capped) state.status = '\u6700\u591a\u9009\u62e9 2 \u4e2a\u6f14\u793a Lane\u3002';
    else { state.selectedLaneIds = checked ? [...selected, laneId] : selected; state.generation += 1; state.preflight = null; state.status = '\u5df2\u66f4\u6539\u6f14\u793a Lane\uff1b\u8bf7\u91cd\u65b0\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6\u3002'; }
    renderLaneWorkspace();
    // The cap disables the checkbox the author just used, so focus moves to the line saying why.
    if (capped) document.querySelector('[data-ui="authoring-export-workspace"] .export-operation-status')?.focus();
    else document.getElementById(input.id)?.focus();
}

async function preflightAuthoringExport() {
    const state = exportState(); if (!state.selectedLaneIds.length || state.pending.preflight) return;
    const operation = exportOperation(); const key = `preflight:${operation.generation}`; state.pending.preflight = key; state.preflight = {state: 'validating'}; state.error = ''; state.status = '\u6b63\u5728\u6838\u5bf9\u5df2\u51bb\u7ed3\u7684\u6765\u6e90\u3001Checkpoint \u548c\u4eba\u5de5\u590d\u6838\u2026'; renderLaneWorkspace();
    try {
        const response = await fetch(exportUrl('/preflight'), {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({selected_lane_ids: state.selectedLaneIds})});
        const payload = await response.json(); if (!response.ok) throw new Error('preflight');
        if (!exportIsCurrent(operation)) return;
        state.preflight = {...payload, selected_lane_ids: [...state.selectedLaneIds], source_key: exportSourceKey()}; state.status = payload.state === 'ready_to_freeze' ? '\u5bfc\u51fa\u6761\u4ef6\u5df2\u6ee1\u8db3\u3002\u53ef\u4ee5\u51bb\u7ed3\u4e3a\u4e0d\u53ef\u53d8\u7248\u672c\u3002' : '\u5bfc\u51fa\u6761\u4ef6\u5c1a\u672a\u6ee1\u8db3';
    } catch (_) { if (exportIsCurrent(operation)) { state.preflight = null; state.error = '\u65e0\u6cd5\u8bfb\u53d6\u5bfc\u51fa\u5de5\u4f5c\u533a\u3002\u4e0d\u4f1a\u731c\u6d4b\u6765\u6e90\u3001\u590d\u7528\u65e7 ZIP \u6216\u63d0\u4ea4\u4efb\u4f55\u8def\u5f84\uff1b\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u5237\u65b0\u3002'; } }
    finally { if (state.pending.preflight === key) delete state.pending.preflight; if (exportIsCurrent(operation)) renderLaneWorkspace(); }
}

async function freezeAuthoringExport() {
    const state = exportState(); const operation = exportOperation(); const preflight = state.preflight;
    if (!exportFreezeIsAllowed(state)) return;
    const key = `freeze:${operation.generation}`; state.pending.freeze = key; state.status = '\u6b63\u5728\u51bb\u7ed3\u5f53\u524d\u6765\u6e90\u6307\u7eb9\u2026'; renderLaneWorkspace();
    try {
        const response = await fetch(exportUrl('/freeze'), {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({selected_lane_ids: state.selectedLaneIds, expected_source_fingerprint: preflight.source_fingerprint_sha256})});
        const payload = await response.json();
        // The server owns the last word on currentness: a fingerprint it rejects makes this report stale.
        if (response.status === 409 && payload?.detail?.code === 'stale_fingerprint') throw new AuthoringExportStaleError();
        if (!response.ok) throw new Error('freeze'); if (!exportIsCurrent(operation)) return;
        // A version for a fingerprint we did not ask to freeze describes another source; it is never current.
        if (payload.source_fingerprint_sha256 !== preflight.source_fingerprint_sha256) throw new AuthoringExportStaleError();
        const repeated = state.version?.id === payload.id;
        state.version = payload; state.versionSourceKey = exportSourceKey();
        state.status = repeated
            ? `\u5f53\u524d\u6765\u6e90\u5df2\u5bf9\u5e94\u4e0d\u53ef\u53d8\u7248\u672c ${shortHash(payload.id)}\u3002`
            : `\u5df2\u51bb\u7ed3\u4e0d\u53ef\u53d8\u4efb\u52a1\u7248\u672c\uff1a${shortHash(payload.id)}`;
    } catch (error) {
        if (!exportIsCurrent(operation)) { /* discarded */ }
        else if (error instanceof AuthoringExportStaleError) { state.preflight = {...state.preflight, stale: true}; state.error = '\u6765\u6e90\u5df2\u53d8\u5316\uff0c\u5f53\u524d\u68c0\u67e5\u7ed3\u679c\u4e0d\u80fd\u518d\u7528\u4e8e\u51bb\u7ed3\u3002\u8bf7\u91cd\u65b0\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6\u3002'; }
        else state.error = '\u51bb\u7ed3\u5931\u8d25\uff1b\u8bf7\u91cd\u65b0\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6\u3002';
    }
    finally { if (state.pending.freeze === key) delete state.pending.freeze; if (exportIsCurrent(operation)) renderLaneWorkspace(); }
}

async function buildAuthoringExport() {
    const state = exportState(); const version = state.version; const operation = exportOperation(); if (!version?.id || state.pending.build) return;
    const key = `build:${operation.generation}:${version.id}`; state.pending.build = key; state.version = {...version, state: 'building'}; state.status = '\u6b63\u5728\u4f9d\u636e\u5df2\u9a8c\u8bc1 manifest \u6784\u5efa ZIP\u2026'; renderLaneWorkspace();
    try {
        const response = await fetch(exportUrl(`/${encodeURIComponent(version.id)}/build`), {method: 'POST'}); const payload = await response.json();
        if (!response.ok) { const failure = new Error('build'); failure.failureCode = payload?.detail?.code || null; throw failure; }
        if (!exportIsCurrent(operation) || state.version?.id !== version.id) return; state.version = payload; state.status = '\u5df2\u9a8c\u8bc1\u7684 Author-Kit ZIP \u5df2\u5c31\u7eea\u3002';
    } catch (error) { if (exportIsCurrent(operation) && state.version?.id === version.id) { // The failure card is the single alert for this error, so the live region stays a neutral status line.
        state.version = {...version, state: 'failed', failure_code: error?.failureCode || null}; state.status = 'ZIP \u5c1a\u672a\u751f\u6210\u3002\u4e0d\u53ef\u53d8\u7248\u672c\u4ecd\u7136\u4fdd\u7559\uff1b\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u91cd\u8bd5\u6784\u5efa\u3002'; } }
    finally { if (state.pending.build === key) delete state.pending.build; if (exportIsCurrent(operation)) renderLaneWorkspace(); }
}

function openAuthoringExportHandoff() {
    // Carry only the immutable version identity; New Eval must stay an explicit, separate submission.
    const state = exportState(); if (!state.version?.id) return;
    state.handoffSeed = {versionId: state.version.id}; showView('create');
    // The view changes under the author; without this the keyboard lands silently at the document top.
    const seeded = document.querySelector('[data-ui="new-eval-version"]');
    if (seeded) { seeded.tabIndex = -1; seeded.focus(); }
}

function renderNewEvalVersionContext() {
    const seed = exportState().handoffSeed; const prompt = document.getElementById('prompt');
    document.querySelector('[data-ui="new-eval-version"]')?.remove();
    if (prompt) prompt.disabled = Boolean(seed);
    if (!seed) return;
    const card = document.createElement('section'); card.className = 'new-eval-version'; card.dataset.ui = 'new-eval-version';
    const identity = exportText(card, 'p', `\u4e0d\u53ef\u53d8\u4efb\u52a1\u7248\u672c\uff1a${shortHash(seed.versionId)}`, 'export-identity'); identity.title = seed.versionId;
    exportText(card, 'p', '\u63d0\u793a\u8bcd\u4e0e\u8bc4\u5206\u70b9\u6765\u81ea\u51bb\u7ed3\u6765\u6e90\uff0c\u4e0d\u53ef\u5728\u6b64\u7f16\u8f91\u3002\u8bf7\u9009\u62e9\u65b0\u7684\u6a21\u578b/\u9002\u914d\u5668\u540e\u518d\u5f00\u59cb\u8bc4\u6d4b\u3002');
    const clear = document.createElement('button'); clear.type = 'button'; clear.dataset.ui = 'new-eval-version-clear'; clear.textContent = '\u6539\u7528\u81ea\u7531\u63d0\u793a\u8bcd';
    clear.addEventListener('click', () => { exportState().handoffSeed = null; renderNewEvalVersionContext(); });
    card.appendChild(clear);
    const section = document.getElementById('create-section'); section.insertBefore(card, document.getElementById('eval-form'));
}

function exportSourceKey() {
    const draft = draftState.active; const state = exportState();
    return [draft?.id, draft?.revision, draftState.laneSet?.id, draftState.laneSet?.draft_revision, state.selectedLaneIds.join('|')].join('::');
}

function exportPreflightIsStale(preflight) {
    return Boolean(preflight) && (preflight.stale === true || (preflight.source_key !== undefined && preflight.source_key !== exportSourceKey()));
}

function exportFreezeIsAllowed(state) {
    const preflight = state.preflight;
    return Boolean(preflight)
        && preflight.state === 'ready_to_freeze'
        && typeof preflight.source_fingerprint_sha256 === 'string' && preflight.source_fingerprint_sha256.length > 0
        && preflight.selected_lane_ids?.join('|') === state.selectedLaneIds.join('|')
        && !exportPreflightIsStale(preflight)
        && !state.pending.freeze;
}

function renderExportPreflightCard(state, laneById) {
    const preflight = state.preflight; const stale = exportPreflightIsStale(preflight);
    const card = document.createElement('section'); card.className = 'export-card'; card.dataset.ui = 'export-preflight';
    exportText(card, 'h3', '\u5bfc\u51fa\u6761\u4ef6');
    exportText(card, 'p', stale ? 'stale/refresh_required' : (preflight?.state || '\u5c1a\u672a\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6'), 'export-state-chip');
    if (preflight?.source_fingerprint_sha256) { const id = exportText(card, 'p', `\u6765\u6e90\u6307\u7eb9 SHA-256 ${shortHash(preflight.source_fingerprint_sha256)}`, 'export-identity'); id.title = preflight.source_fingerprint_sha256; }
    if (!preflight) return card;
    const blockers = preflight.blockers || []; const warnings = preflight.warnings || [];
    exportText(card, 'p', `\u963b\u585e\u9879\uff1a${blockers.length}`, 'export-blocker-count');
    exportText(card, 'p', `\u8b66\u544a\uff1a${warnings.length}`, 'export-warning-count');
    if (stale) { const notice = exportText(card, 'p', '\u6765\u6e90\u5df2\u53d8\u5316\uff0c\u5f53\u524d\u68c0\u67e5\u7ed3\u679c\u4e0d\u80fd\u518d\u7528\u4e8e\u51bb\u7ed3\u3002\u8bf7\u91cd\u65b0\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6\u3002', 'export-stale-notice'); notice.dataset.ui = 'export-stale'; notice.setAttribute('role', 'alert'); return card; }
    if (warnings.some(issue => issue.code === 'review_untested')) exportText(card, 'p', '\u5df2\u4fdd\u5b58\u7684 untested \u4f1a\u968f\u7248\u672c\u4fdd\u7559\uff0c\u4f46\u9700\u8981\u4f5c\u8005\u7559\u610f\uff1b\u5b83\u4e0d\u4f1a\u963b\u6b62\u51bb\u7ed3\u3002', 'export-untested-warning');
    if (!blockers.length) return card;
    exportText(card, 'h4', '\u5bfc\u51fa\u6761\u4ef6\u5c1a\u672a\u6ee1\u8db3', 'export-blocked-heading');
    exportText(card, 'p', '\u6309\u4e0b\u5217\u9879\u76ee\u8fd4\u56de\u8349\u7a3f\u3001\u8fd0\u884c\u6216\u590d\u6838\u540e\u518d\u6b21\u68c0\u67e5\uff1b\u4e0d\u4f1a\u51bb\u7ed3\u7248\u672c\u6216\u751f\u6210 ZIP\u3002', 'export-blocked-body');
    EXPORT_FINDING_GROUPS.forEach(group => {
        const issues = blockers.filter(issue => group.codes.includes(issue.code));
        if (!issues.length) return;
        const groupNode = document.createElement('div'); groupNode.className = 'export-finding-group'; groupNode.dataset.ui = 'export-finding-group'; groupNode.dataset.group = group.id;
        exportText(groupNode, 'h5', `${group.label}\uff1a${issues.length}`, 'export-finding-group-heading');
        issues.forEach(issue => {
            const finding = document.createElement('div'); finding.className = 'export-finding'; finding.dataset.ui = 'export-finding';
            exportText(finding, 'p', exportFindingText(issue, laneById), 'export-finding-text');
            exportReturnControl(finding, issue.recovery_actions?.[0], issue.location?.lane_id);
            groupNode.appendChild(finding);
        });
        card.appendChild(groupNode);
    });
    const other = blockers.filter(issue => !EXPORT_FINDING_GROUPS.some(group => group.codes.includes(issue.code)));
    other.forEach(issue => exportText(card, 'p', exportFindingText(issue, laneById), 'export-finding-text'));
    return card;
}

const EXPORT_PACKAGE_CONTENTS = [
    '\u89c4\u8303\u5316\u4efb\u52a1\u5143\u6570\u636e',
    '\u6309\u8f6e\u6b21\u6392\u5e8f\u7684\u63d0\u793a\u8bcd\u4e0e\u4eba\u5de5\u8bc4\u5206\u70b9\u7248\u672c',
    '\u516c\u5f00\u7684\u51bb\u7ed3\u9002\u914d\u5668/\u6a21\u578b\u6765\u6e90',
    '\u9009\u5b9a Lane \u4e0e Checkpoint \u5f15\u7528',
    '\u4e00\u4efd\u5408\u5e76\u4eba\u5de5\u590d\u6838\u5bf9\u7167\u6587\u6863',
    '\u673a\u5668\u53ef\u8bfb\u7684\u6839\u5bfc\u51fa manifest',
];

const EXPORT_PACKAGE_EXCLUSIONS = [
    '\u5de5\u5177\u6b8b\u7559\uff1a.git/.hg/.svn\u3001node_modules\u3001__pycache__\u3001.env\u3001.DS_Store\u3001Thumbs.db',
    '\u7b26\u53f7\u94fe\u63a5\u3001\u786c\u94fe\u63a5\u3001\u91cd\u89e3\u6790\u70b9\u3001\u8bbe\u5907\u4e0e\u5957\u63a5\u5b57',
    '\u4e0d\u5b89\u5168\u8def\u5f84\u4e0e\u672a\u901a\u8fc7\u6821\u9a8c\u7684\u6587\u4ef6',
    '\u88ab\u4e22\u5f03\u7684\u6587\u4ef6\u9010\u6761\u8bb0\u5728\u6bcf\u4e2a Checkpoint \u7684 excluded.json \u4e2d',
    '\u6ce8\u610f\uff1a\u4e0d\u505a\u51ed\u636e\u626b\u63cf\uff1bCheckpoint \u5185\u7684\u5176\u4ed6\u6587\u4ef6\u90fd\u4f1a\u6253\u5305',
];

function exportList(parent, items, ui) {
    const list = document.createElement('ul'); list.dataset.ui = ui;
    items.forEach(text => { const item = document.createElement('li'); item.textContent = text; list.appendChild(item); });
    parent.appendChild(list); return list;
}

function exportDisclosure(parent, label, ui) {
    const details = document.createElement('details'); details.dataset.ui = ui; details.open = true;
    const summary = document.createElement('summary'); summary.textContent = label; details.appendChild(summary);
    parent.appendChild(details); return details;
}

function renderExportPackageInventory(parent, version) {
    const source = version.frozen_source || {}; const lanes = (source.lanes || []).slice().sort((left, right) => left.ordinal - right.ordinal);
    const contents = exportDisclosure(parent, 'Author-Kit \u5185\u5bb9\uff08\u7531\u51bb\u7ed3\u7248\u672c\u548c manifest \u51b3\u5b9a\uff09', 'package-contents');
    const trees = lanes.map(lane => `Lane ${lane.ordinal} \u7684\u5b8c\u6574 cp1\u2026cp${(lane.checkpoints || []).length} manifest \u6811`);
    exportList(contents, [...EXPORT_PACKAGE_CONTENTS, ...trees], 'package-contents-list');
    const exclusions = exportDisclosure(parent, '\u4e0d\u4f1a\u5305\u542b\u7684\u5185\u5bb9\uff08\u53ea\u8bfb\u8bf4\u660e\uff09', 'package-exclusions');
    exportList(exclusions, EXPORT_PACKAGE_EXCLUSIONS, 'package-exclusions-list');
}

function exportManualCell(parent, head) {
    const cell = document.createElement('td'); cell.dataset.ui = 'export-manual-cell'; cell.dataset.lane = head ? head.lane_id : '';
    if (!head) { exportText(cell, 'p', '\u672a\u4fdd\u5b58\uff1auntested', 'export-cell-verdict'); parent.appendChild(cell); return cell; }
    exportText(cell, 'p', `\u5df2\u4fdd\u5b58\uff1a${head.verdict}`, 'export-cell-verdict');
    if (head.note) exportText(cell, 'p', head.note, 'export-cell-note');
    exportText(cell, 'p', `\u590d\u6838\u7f72\u540d\uff1a${head.reviewer || '\u672a\u586b\u5199'}\uff08\u4ec5\u4f5c\u5f52\u5c5e\uff0c\u4e0d\u4ee3\u8868\u5df2\u9a8c\u8bc1\u8eab\u4efd\uff09`, 'export-cell-reviewer');
    const identity = exportText(cell, 'p', `Checkpoint ${shortHash(head.checkpoint_id)} \u00b7 \u5236\u54c1 SHA-256 ${shortHash(head.artifact_sha256 || '')}`, 'export-cell-identity');
    identity.title = `Checkpoint ${head.checkpoint_id}`;
    parent.appendChild(cell); return cell;
}

function exportComparisonTable(parent, caption, points, lanes, headFor) {
    // A keyboard-reachable local scroller keeps a wide comparison from overflowing the document at narrow widths.
    const scroll = document.createElement('div'); scroll.className = 'export-table-scroll'; scroll.dataset.ui = 'export-table-scroll'; scroll.tabIndex = 0; scroll.setAttribute('role', 'region'); scroll.setAttribute('aria-label', caption);
    const table = document.createElement('table'); table.className = 'export-comparison-table'; table.dataset.ui = 'export-comparison-table';
    const captionNode = document.createElement('caption'); captionNode.textContent = caption; table.appendChild(captionNode);
    const head = document.createElement('thead'); const headRow = document.createElement('tr');
    const lead = document.createElement('th'); lead.scope = 'col'; lead.textContent = '\u8bc4\u5206\u70b9'; headRow.appendChild(lead);
    lanes.forEach(lane => { const column = document.createElement('th'); column.scope = 'col'; column.dataset.lane = lane.id; column.textContent = `Lane ${lane.ordinal} \u00b7 ${lane.adapter_id} ${lane.adapter_version || ''}`.trim(); headRow.appendChild(column); });
    head.appendChild(headRow); table.appendChild(head);
    const body = document.createElement('tbody');
    points.forEach(point => {
        const row = document.createElement('tr'); row.dataset.point = point.id;
        const rowHead = document.createElement('th'); rowHead.scope = 'row'; rowHead.textContent = `${point.point_id} \u00b7 ${point.operation}`; row.appendChild(rowHead);
        lanes.forEach(lane => { const cell = exportManualCell(row, headFor(lane, point)); cell.dataset.lane = lane.id; cell.dataset.laneLabel = `Lane ${lane.ordinal}`; });
        body.appendChild(row);
    });
    table.appendChild(body); scroll.appendChild(table); parent.appendChild(scroll); return table;
}

function renderExportComparison(parent, version) {
    const source = version.frozen_source || {}; const rounds = source.task?.rounds || [];
    const lanes = (source.lanes || []).slice().sort((left, right) => left.ordinal - right.ordinal);
    const heads = source.review_heads || [];
    const section = document.createElement('section'); section.className = 'export-comparison'; section.dataset.ui = 'export-comparison';
    exportText(section, 'h4', '\u5408\u5e76\u4eba\u5de5\u590d\u6838\u5bf9\u7167\uff08\u53ea\u8bfb\u9884\u89c8\uff09');
    rounds.forEach(round => {
        const roundSection = document.createElement('section'); roundSection.className = 'export-comparison-round'; roundSection.dataset.ui = 'export-comparison-round'; roundSection.dataset.round = String(round.position);
        exportText(roundSection, 'h5', `\u7b2c ${round.position} \u8f6e`);
        exportText(roundSection, 'p', round.prompt || '', 'export-round-prompt');
        exportComparisonTable(roundSection, `\u7b2c ${round.position} \u8f6e \u00b7 \u4eba\u5de5\u590d\u6838\u5bf9\u7167`, round.scoring_points || [], lanes,
            (lane, point) => heads.find(item => item.lane_id === lane.id && item.scoring_point_id === point.id && item.scope === 'original_round' && item.round_position === round.position));
        section.appendChild(roundSection);
    });
    const regression = heads.filter(item => item.scope === 'final_regression');
    if (regression.length) {
        const finalSection = document.createElement('section'); finalSection.className = 'export-final-regression'; finalSection.dataset.ui = 'export-final-regression';
        exportText(finalSection, 'h5', '\u7ec8\u5c40\u56de\u5f52\uff08\u4fdd\u7559\u539f\u8bc4\u5206\u70b9\u8eab\u4efd\uff09');
        const finalCheckpoints = Array.from(new Set(regression.map(item => item.checkpoint_id)));
        exportText(finalSection, 'p', `\u7ec8\u5c40 Checkpoint\uff1a${finalCheckpoints.map(id => shortHash(id)).join(' \u00b7 ')}`, 'export-final-checkpoint');
        const points = rounds.flatMap(round => (round.scoring_points || []).filter(point => regression.some(item => item.scoring_point_id === point.id)));
        exportComparisonTable(finalSection, '\u7ec8\u5c40\u56de\u5f52 \u00b7 \u4eba\u5de5\u590d\u6838\u5bf9\u7167', points, lanes,
            (lane, point) => regression.find(item => item.lane_id === lane.id && item.scoring_point_id === point.id));
        section.appendChild(finalSection);
    }
    const appendix = document.createElement('section'); appendix.className = 'export-evidence-appendix'; appendix.dataset.ui = 'export-evidence-appendix';
    exportText(appendix, 'h5', '\u81ea\u52a8\u5316\u8bc1\u636e\u9644\u5f55\uff08\u53ea\u8bfb\uff0c\u4e0d\u4f5c\u4e3a\u4eba\u5de5\u7ed3\u8bba\u6216\u65b0\u8bc4\u6d4b\u7ed3\u679c\uff09');
    const evidence = source.evidence || [];
    if (!evidence.length) exportText(appendix, 'p', '\u6682\u65e0\u5df2\u5173\u8054\u8bc1\u636e', 'export-evidence-empty');
    else exportList(appendix, evidence.map(item => `${item.kind || '\u8bc1\u636e'} \u00b7 \u5236\u54c1 SHA-256 ${shortHash(item.artifact_sha256 || '')} \u00b7 ${item.summary || ''}`), 'export-evidence-list');
    section.appendChild(appendix);
    parent.appendChild(section); return section;
}

const EXPORT_BUILD_FAILURES = {
    archive_quota: '\u5185\u5bb9\u8d85\u51fa\u5bfc\u51fa\u914d\u989d\u4e0a\u9650\u3002',
    archive_timeout: '\u6784\u5efa\u8d85\u65f6\u3002',
    artifact_unsafe: '\u6709\u5236\u54c1\u672a\u901a\u8fc7\u5b89\u5168\u6821\u9a8c\u3002',
    archive_collision: '\u5df2\u6709\u540c\u540d\u5f52\u6863\u6b63\u5728\u6784\u5efa\u3002',
    archive_verification_failed: '\u5f52\u6863\u6821\u9a8c\u672a\u901a\u8fc7\u3002',
    stale_state: '\u7248\u672c\u72b6\u6001\u5df2\u53d8\u5316\u3002',
};

function exportArchiveIsTrustworthy(version) {
    // The archive is named by the server from the version id; anything else describes a file we never asked for.
    return version?.state === 'ready' && Boolean(version.archive_sha256)
        && version.download_name === `author-kit-${String(version.id).slice(0, 12)}.zip`;
}

function renderExportArchiveState(parent, state) {
    const version = state.version; if (!version) return;
    if (version.state === 'building') { const progress = exportText(parent, 'p', '\u6b63\u5728\u6784\u5efa Author-Kit ZIP\u2026\uff08\u4e0d\u4f1a\u79bb\u5f00\u672c\u9875\u9762\uff09', 'export-build-progress'); progress.dataset.ui = 'export-build-progress'; progress.setAttribute('role', 'status'); return; }
    if (version.state === 'failed') {
        const failure = exportText(parent, 'p', `\u6784\u5efa\u5931\u8d25\uff1a${EXPORT_BUILD_FAILURES[version.failure_code] || '\u6784\u5efa\u672a\u5b8c\u6210\u3002'}\u4e0d\u4f1a\u63d0\u4f9b\u90e8\u5206\u6216\u8fc7\u671f\u7684 ZIP \u94fe\u63a5\u3002`, 'export-build-failure');
        failure.dataset.ui = 'export-build-failure'; failure.setAttribute('role', 'alert'); return;
    }
    if (!exportArchiveIsTrustworthy(version)) return;
    const archive = document.createElement('div'); archive.className = 'export-archive-identity'; archive.dataset.ui = 'export-archive-identity';
    if (version.archive_sha256) { const sha = exportText(archive, 'p', `\u5f52\u6863 SHA-256 ${shortHash(version.archive_sha256)}`, 'export-archive-sha'); sha.title = version.archive_sha256; }
    if (version.download_name) exportText(archive, 'p', `\u6587\u4ef6\u540d\uff1a${version.download_name}`, 'export-archive-name');
    if (typeof version.manifest_entry_count === 'number') exportText(archive, 'p', `manifest \u6761\u76ee\uff1a${version.manifest_entry_count}`, 'export-archive-entries');
    if (version.ready_at) exportText(archive, 'p', `\u5c31\u7eea\u65f6\u95f4\uff1a${version.ready_at}`, 'export-archive-ready-at');
    parent.appendChild(archive);
}

function exportVersionIsOld(state) {
    return Boolean(state.version) && state.versionSourceKey !== undefined && state.versionSourceKey !== exportSourceKey();
}

function renderExportVersionCard(state) {
    const version = state.version; const old = exportVersionIsOld(state);
    const card = document.createElement('section'); card.className = 'export-card'; card.dataset.ui = 'export-version'; if (version) card.dataset.version = version.id;
    exportText(card, 'h3', old ? '\u65e7\u7248\u672c\uff08\u6765\u6e90\u5df2\u53d8\u5316\uff09' : '\u4e0d\u53ef\u53d8\u7248\u672c');
    const freeze = document.createElement('button'); freeze.type = 'button'; freeze.className = 'primary'; freeze.dataset.ui = 'export-freeze';
    freeze.textContent = state.pending.freeze ? '\u6b63\u5728\u51bb\u7ed3\u2026' : '\u51bb\u7ed3\u4e3a\u4e0d\u53ef\u53d8\u7248\u672c';
    freeze.disabled = !exportFreezeIsAllowed(state); freeze.addEventListener('click', freezeAuthoringExport); card.appendChild(freeze);
    if (!version) { exportText(card, 'p', '\u5148\u901a\u8fc7\u5bfc\u51fa\u6761\u4ef6\u68c0\u67e5\uff0c\u624d\u80fd\u51bb\u7ed3\u4e3a\u4e0d\u53ef\u53d8\u7248\u672c\u3002', 'export-version-prerequisite'); return card; }
    const id = exportText(card, 'p', `\u4e0d\u53ef\u53d8\u4efb\u52a1\u7248\u672c\uff1a${shortHash(version.id)}`, 'export-identity'); id.title = version.id;
    if (version.source_fingerprint_sha256) { const fingerprint = exportText(card, 'p', `\u6765\u6e90\u6307\u7eb9 SHA-256 ${shortHash(version.source_fingerprint_sha256)}`, 'export-version-fingerprint'); fingerprint.title = version.source_fingerprint_sha256; }
    if (version.frozen_at) exportText(card, 'p', `\u51bb\u7ed3\u65f6\u95f4\uff1a${version.frozen_at}`, 'export-version-frozen-at');
    const laneIds = version.selected_lane_ids || [];
    exportText(card, 'p', `\u6f14\u793a Lane\uff1a${laneIds.length} \u4e2a \u00b7 ${laneIds.map((laneId, index) => `Lane ${index + 1} ${shortHash(laneId)}`).join(' \u00b7 ')}`, 'export-version-lanes');
    exportText(card, 'p', old
        ? '\u5f53\u524d\u6765\u6e90\u4e0e\u6b64\u7248\u672c\u4e0d\u540c\u3002\u8bf7\u5148\u91cd\u65b0\u68c0\u67e5\uff0c\u518d\u201c\u51bb\u7ed3\u4e3a\u65b0\u7248\u672c\u201d\u3002\u65e7\u7248\u672c\u4e0d\u4f1a\u88ab\u6539\u5199\u3002'
        : '\u5df2\u51bb\u7ed3\uff1a\u6b64\u7248\u672c\u4e0d\u4f1a\u968f\u8349\u7a3f\u3001Lane\u3001Checkpoint \u6216\u590d\u6838\u53d8\u5316\u800c\u53d8\u5316\u3002', old ? 'export-new-version-prompt' : 'export-version-immutable');
    return card;
}

function exportWorkspaceIsCapable(draft) {
    // Any lane with a ready checkpoint for every round makes this an export-capable workspace, which is
    // what turns the frozen-provenance summary into its export-safe public form. The selectable inventory
    // itself comes from the server projection, which also knows whether the manual review is complete.
    const rounds = draft?.rounds?.length || 0; const execution = draftState.laneExecution?.lanes || [];
    if (!rounds) return false;
    return (draftState.laneSet?.lanes || []).some(lane => {
        const ready = (execution.find(item => item.lane_id === lane.id)?.checkpoints || []).filter(checkpoint => checkpoint.publish_state === 'ready');
        return Array.from({length: rounds}, (_, index) => index + 1).every(position => ready.some(checkpoint => checkpoint.round_position === position));
    });
}

function renderAuthoringExportWorkspace(draft) {
    const state = exportState();
    if (state.candidates === null && !state.pending.candidates) queueMicrotask(() => loadExportCandidates());
    const candidates = state.candidates || [];
    const laneById = new Map((draftState.laneSet?.lanes || []).map(lane => [lane.id, lane]));
    const section = document.createElement('section'); section.className = 'authoring-export-workspace'; section.dataset.ui = 'authoring-export-workspace'; section.dataset.draft = draft.id; section.dataset.laneSet = draftState.laneSet?.id || ''; section.dataset.exportGeneration = String(state.generation);
    exportText(section, 'h2', '\u5bfc\u51fa\u53ef\u590d\u6838 Author-Kit'); const live = exportText(section, 'p', state.error || state.status, 'export-operation-status'); live.setAttribute('role', state.error ? 'alert' : 'status'); live.setAttribute('aria-live', state.error ? 'assertive' : 'polite'); live.tabIndex = -1;
    const select = document.createElement('fieldset'); select.className = 'export-card export-lane-selection'; select.dataset.ui = 'export-lane-selection'; const legend = document.createElement('legend'); legend.textContent = '\u9009\u62e9\u5df2\u590d\u6838\u7684\u6f14\u793a Lane'; select.appendChild(legend); exportText(select, 'p', `\u5df2\u9009\u62e9 ${state.selectedLaneIds.length} \u4e2a\u6f14\u793a Lane\uff08\u53ea\u80fd\u9009\u62e9 1 \u6216 2 \u4e2a\uff09`, 'export-selection-count');
    if (!candidates.some(candidate => candidate.selectable)) { exportText(select, 'h3', '\u8fd8\u6ca1\u6709\u53ef\u5bfc\u51fa\u7684\u6f14\u793a Lane', 'export-empty-heading'); exportText(select, 'p', '\u5148\u5b8c\u6210\u81f3\u5c11\u4e00\u4e2a Lane \u7684\u5168\u90e8\u8f6e\u6b21\u548c\u4eba\u5de5\u590d\u6838\uff0c\u7136\u540e\u56de\u5230\u8fd9\u91cc\u9009\u62e9 1 \u6216 2 \u4e2a Lane\u3002', 'export-empty-body'); }
    candidates.forEach(candidate => {
        const lane = laneById.get(candidate.lane_id); if (!lane) return;
        if (!candidate.selectable) { renderExportBlockedCandidate(select, candidate, lane); return; }
        const label = document.createElement('label'); label.className = 'export-lane-card'; const input = document.createElement('input'); input.type = 'checkbox'; input.id = `export-lane-${lane.id}`; input.checked = state.selectedLaneIds.includes(lane.id); input.disabled = !input.checked && state.selectedLaneIds.length >= 2; input.addEventListener('change', () => changeExportSelection(lane.id, input.checked, input)); const text = document.createElement('span'); text.textContent = `${lane.label} · ${lane.adapter.display_name || lane.adapter.id} · ${lane.adapter.id} · ${lane.adapter.version || '\u7248\u672c\u672a\u77e5'} · cp1–cp${candidate.total_rounds}`; label.append(input, text); select.appendChild(label);
    });
    const validate = document.createElement('button'); validate.type = 'button'; validate.className = 'primary'; validate.dataset.ui = 'export-validate'; validate.textContent = state.pending.preflight ? '\u6b63\u5728\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6\u2026' : '\u68c0\u67e5\u5bfc\u51fa\u6761\u4ef6'; validate.disabled = !state.selectedLaneIds.length || Boolean(state.pending.preflight); validate.addEventListener('click', preflightAuthoringExport); select.appendChild(validate); section.appendChild(select);
    section.appendChild(renderExportPreflightCard(state, laneById));
    section.appendChild(renderExportVersionCard(state));
    const packageCard = document.createElement('section'); packageCard.className = 'export-card'; packageCard.dataset.ui = 'author-kit-package'; exportText(packageCard, 'h3', 'Author-Kit \u5185\u5bb9\uff08\u7531\u51bb\u7ed3\u7248\u672c\u548c manifest \u51b3\u5b9a\uff09'); if (state.version) { renderExportPackageInventory(packageCard, state.version); renderExportComparison(packageCard, state.version); } else exportText(packageCard, 'p', '\u5c1a\u672a\u6784\u5efa ZIP\u3002\u51bb\u7ed3\u7248\u672c\u5df2\u5c31\u7eea\u540e\u53ef\u5f00\u59cb\u6784\u5efa\u3002', 'export-package-prerequisite'); const build = document.createElement('button'); build.type = 'button'; build.className = 'primary'; build.dataset.ui = 'export-build'; build.textContent = state.version?.state === 'failed' ? '\u91cd\u8bd5\u6784\u5efa ZIP' : (state.pending.build ? '\u6b63\u5728\u6784\u5efa Author-Kit ZIP\u2026' : '\u6784\u5efa Author-Kit ZIP'); build.disabled = !state.version?.id || state.version.state === 'ready' || Boolean(state.pending.build); build.addEventListener('click', buildAuthoringExport); packageCard.appendChild(build); renderExportArchiveState(packageCard, state); if (exportArchiveIsTrustworthy(state.version)) { const link = document.createElement('a'); link.className = 'primary export-download'; link.dataset.ui = 'export-download'; link.href = exportUrl(`/${encodeURIComponent(state.version.id)}/download`); link.download = ''; link.textContent = '\u4e0b\u8f7d\u5df2\u9a8c\u8bc1\u7684 Author-Kit ZIP'; packageCard.appendChild(link); } section.appendChild(packageCard);
    const handoff = document.createElement('section'); handoff.className = 'export-card'; handoff.dataset.ui = 'author-kit-handoff'; exportText(handoff, 'h3', 'New Eval'); exportText(handoff, 'p', '\u5c06\u53ea\u628a\u4e0d\u53ef\u53d8\u4efb\u52a1\u7248\u672c\u4ea4\u7ed9 New Eval\u3002\u8bf7\u9009\u62e9\u65b0\u7684\u6a21\u578b/\u9002\u914d\u5668\u540e\uff0c\u518d\u660e\u786e\u5f00\u59cb\u8bc4\u6d4b\uff1b\u6f14\u793a Lane \u548c\u4eba\u5de5\u7ed3\u8bba\u4e0d\u4f1a\u6210\u4e3a\u65b0\u6a21\u578b\u7ed3\u679c\u3002'); const open = document.createElement('button'); open.type = 'button'; open.dataset.ui = 'export-handoff'; open.textContent = '\u5728 New Eval \u4e2d\u4f7f\u7528\u6b64\u7248\u672c'; open.disabled = !state.version?.id; open.addEventListener('click', openAuthoringExportHandoff); handoff.append(open); section.appendChild(handoff);
    return section;
}

function reviewActiveKeyEquals(left, right) {
    return Boolean(left && right) && ['draft_id', 'lane_set_id', 'frozen_revision', 'lane_id', 'round_position', 'checkpoint_id', 'artifact_sha256']
        .every(key => left[key] === right[key]);
}

function reviewOperationIsCurrent(sequence, draft, key) {
    const review = reviewState();
    const build = selectedAuthoringReviewBuild();
    return draftState.longHorizonMode !== 'history' && draftState.laneMode && laneOperationIsCurrent(draftState.laneSequence, draft)
        && (!build || (key?.lane_set_id === build.laneSet.id && key?.frozen_revision === build.laneSet.draft_revision))
        && sequence === review.generation
        && reviewActiveKeyEquals(key, review.activeKey || key);
}

function reviewPreviewUrlMatchesCheckpoint(value, checkpoint) {
    return previewUrlMatchesCheckpoint(value, checkpoint);
}

function unloadAuthoringReviewPreview(returnFocus = true) {
    const review = reviewState();
    document.querySelectorAll('[data-ui="checkpoint-review-preview"] iframe').forEach(frame => frame.remove());
    review.previewLoaded = false;
    if (returnFocus && review.returnFocus?.isConnected) review.returnFocus.focus();
}

function reviewCellKey(cell) {
    return [cell.lane_id, cell.original_round_position, cell.checkpoint_id, cell.scoring_point_id, cell.review_scope].join(':');
}

function reviewSelectionFromExecution() {
    return reviewTargetsFromExecution()[0] || null;
}

function authoringReviewBuildKey(entry) {
    return `${entry.laneSet.id}:${entry.lane.id}`;
}

function selectedAuthoringReviewBuild() {
    const key = reviewState().selectedBuildKey;
    return key ? harnessBuildEntries().find(entry => authoringReviewBuildKey(entry) === key) || null : null;
}

function reviewTargetsFromExecution() {
    const build = selectedAuthoringReviewBuild();
    const lanes = build
        ? (build.execution?.lanes || []).filter(lane => lane.lane_id === build.lane.id)
        : (draftState.laneExecution?.lanes || []);
    return lanes.flatMap((lane, index) => (lane.checkpoints || [])
        .filter(checkpoint => checkpoint.publish_state === 'ready' && checkpoint.preview_url)
        .map(checkpoint => ({lane_id: lane.lane_id, lane_ordinal: lane.ordinal ?? index + 1,
            round_position: checkpoint.round_position, checkpoint_id: checkpoint.id})))
        .sort((left, right) => left.round_position - right.round_position
            || left.lane_ordinal - right.lane_ordinal || left.checkpoint_id.localeCompare(right.checkpoint_id));
}

function renderAuthoringReviewBuildSelector() {
    const review = reviewState();
    const section = document.createElement('section'); section.className = 'review-build-selector'; section.dataset.ui = 'review-build-selector';
    appendReviewText(section, 'h2', '选择要人工复核的 Harness Build');
    appendReviewText(section, 'p', '每次只复核一个 Build；其他 Build 尚未生成 Checkpoint 不会阻止复核。');
    const list = document.createElement('div'); list.className = 'harness-build-list review-build-list';
    harnessBuildEntries().forEach(entry => {
        const state = laneStateFor(entry.lane, entry.execution);
        const checkpoints = (state.checkpoints || []).filter(checkpoint => checkpoint.publish_state === 'ready' && checkpoint.preview_url);
        const key = authoringReviewBuildKey(entry);
        const item = document.createElement('article'); item.className = 'harness-build-item'; item.dataset.ui = 'review-build-item'; item.dataset.lane = entry.lane.id; item.classList.toggle('is-selected', review.selectedBuildKey === key);
        const summary = document.createElement('div'); summary.className = 'harness-build-item-summary';
        const identity = document.createElement('span'); identity.className = 'harness-build-item-identity'; identity.textContent = `Harness Build ${entry.buildNumber} · ${entry.lane.adapter.display_name || entry.lane.adapter.id}`;
        const status = document.createElement('span'); status.className = `lane-state-chip state-${entry.readOnly ? 'history' : state.status}`; status.textContent = `${checkpoints.length} 个可复核 Checkpoint`;
        const choose = document.createElement('button'); choose.type = 'button'; choose.dataset.ui = 'select-review-build'; choose.textContent = review.selectedBuildKey === key ? '已选择' : '复核这个 Build'; choose.disabled = !checkpoints.length || review.selectedBuildKey === key;
        choose.addEventListener('click', () => selectAuthoringReviewBuild(entry, choose));
        summary.append(identity, status, choose); item.appendChild(summary); list.appendChild(item);
    });
    section.appendChild(list); return section;
}

function selectAuthoringReviewBuild(entry, trigger) {
    const review = reviewState(); const change = () => {
        unloadAuthoringReviewPreview(false); review.generation += 1; review.selectedBuildKey = authoringReviewBuildKey(entry);
        review.selected = null; review.projection = null; review.activeKey = null; review.forms = {}; review.stale = {}; review.readError = false; review.returnFocus = trigger;
        review.selected = reviewSelectionFromExecution(); renderAuthoringReviewPage(); if (review.selected) loadAuthoringReview();
    };
    if (Object.values(review.forms).some(form => form.dirty)) showReviewDirtyDialog(trigger, change, '切换 Harness Build？', '存在未保存的人工结论。留在当前 Build，或丢弃本地修改后切换。'); else change();
}

function reviewSelectionMatchesActiveKey(selection, activeKey) {
    return Boolean(selection && activeKey) && selection.lane_id === activeKey.lane_id
        && selection.round_position === activeKey.round_position && selection.checkpoint_id === activeKey.checkpoint_id;
}

function authoringReviewViewIsVisible() {
    const section = document.getElementById('authoring-section');
    const panel = document.getElementById('authoring-review-panel');
    return draftState.authoringStage === 'review' && Boolean(section && panel
        && !section.classList.contains('hidden') && !panel.classList.contains('hidden'));
}

function renderAuthoringReviewPage(draft = draftState.active) {
    const host = document.getElementById('authoring-review-host');
    if (!host) return;
    host.replaceChildren();
    const prerequisite = (title, message) => {
        const card = document.createElement('section');
        card.className = 'authoring-review-prerequisite';
        appendReviewText(card, 'p', 'REVIEW PREREQUISITE', 'authoring-review-prerequisite-state');
        appendReviewText(card, 'h3', title);
        appendReviewText(card, 'p', message);
        const action = document.createElement('button');
        action.type = 'button'; action.textContent = '返回 Harness 构建';
        action.addEventListener('click', () => returnToAuthoringBuild());
        card.appendChild(action); host.appendChild(card);
    };
    if (!draft) {
        prerequisite('先选择一个轮次任务', '选择并保存任务草稿后，才能初始化 Lane、生成 Checkpoint 并开始人工复核。');
        return;
    }
    if (!draftState.laneMode || !harnessBuildEntries().length) {
        prerequisite('先初始化 Lane', 'Harness 构建工作区尚未初始化。先在第二步选择 Harness 并初始化 Lane。');
        return;
    }
    host.appendChild(renderAuthoringReviewBuildSelector());
    if (!selectedAuthoringReviewBuild()) {
        appendReviewText(host, 'p', '请先从上面的 Build 列表选择一个已有可预览 Checkpoint 的 Build。', 'authoring-review-build-prompt');
        return;
    }
    if (!reviewSelectionFromExecution()) {
        appendReviewText(host, 'p', '所选 Build 还没有已验证的 Checkpoint。请返回构建并等待至少一个 Checkpoint 发布。', 'authoring-review-build-prompt');
        return;
    }
    host.appendChild(renderAuthoringReviewWorkspace(draft));
    const review = reviewState();
    if (!review.projection && !review.loading && !review.readError && reviewSelectionFromExecution()) {
        queueMicrotask(() => loadAuthoringReview(draft));
    }
}

function refreshAuthoringReviewSurface(draft = draftState.active) {
    const workspace = document.querySelector('[data-ui="authoring-review-workspace"]');
    if (workspace && draft) {
        workspace.replaceWith(renderAuthoringReviewWorkspace(draft));
        return;
    }
    if (authoringReviewViewIsVisible()) renderAuthoringReviewPage(draft);
    else renderLaneWorkspace();
}

function returnToAuthoringBuild(laneId = '') {
    unloadAuthoringReviewPreview(false);
    draftState.authoringStage = 'build';
    showViewNow('authoring');
    queueMicrotask(() => {
        const selector = laneId
            ? `[data-ui="execution-lane"][data-lane="${CSS.escape(laneId)}"]`
            : '#authoring-build-tab';
        const target = document.querySelector(selector);
        if (target) {
            if (!target.matches('button, a, input, select, textarea, [tabindex]')) target.tabIndex = -1;
            target.focus();
        }
    });
}

async function loadAuthoringReview(draft = draftState.active) {
    const review = reviewState(); const selected = review.selected || reviewSelectionFromExecution(); const build = selectedAuthoringReviewBuild();
    if (!draft || !selected || !build) { review.readError = true; refreshAuthoringReviewSurface(draft); return; }
    review.selected = selected; review.readError = false; const sequence = ++review.generation; review.loading = sequence;
    const query = new URLSearchParams({lane_id: selected.lane_id, round_position: String(selected.round_position), checkpoint_id: selected.checkpoint_id});
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(build.laneSet.id)}/review?${query}`);
        if (!response.ok) throw new Error('review projection failed');
        const projection = await response.json();
        if (!reviewOperationIsCurrent(sequence, draft, projection.active_key) || !reviewSelectionMatchesActiveKey(selected, projection.active_key)) return;
        review.projection = projection; review.activeKey = projection.active_key; review.status = ''; review.statusKind = ''; refreshAuthoringReviewSurface(draft);
    } catch (_) {
        if (reviewOperationIsCurrent(sequence, draft, review.activeKey || {draft_id: draft.id, lane_set_id: build.laneSet.id, frozen_revision: build.laneSet.draft_revision, ...selected})) {
            review.readError = true; review.status = '无法读取复核工作区。不会加载其他 Lane 的文件，也不会覆盖已有人工结论；请检查连接后刷新。'; review.statusKind = 'error'; refreshAuthoringReviewSurface(draft);
        }
    } finally {
        if (review.loading === sequence) review.loading = null;
    }
}

function showReviewDirtyDialog(trigger, proceed, titleText = '切换 Checkpoint？', bodyText = '存在未保存的人工结论。留在当前 Checkpoint，或丢弃本地修改后切换。') {
    const host = document.createElement('div'); host.className = 'draft-dialog-backdrop';
    const dialog = document.createElement('section'); dialog.className = 'draft-dialog'; dialog.setAttribute('role', 'dialog'); dialog.setAttribute('aria-modal', 'true');
    const title = document.createElement('h3'); title.id = 'review-switch-title'; title.textContent = titleText;
    const body = document.createElement('p'); body.id = 'review-switch-body'; body.textContent = bodyText; dialog.setAttribute('aria-labelledby', title.id); dialog.setAttribute('aria-describedby', body.id);
    const stay = document.createElement('button'); stay.type = 'button'; stay.textContent = '留在当前 Checkpoint';
    const discard = document.createElement('button'); discard.type = 'button'; discard.className = 'destructive'; discard.textContent = '丢弃并切换';
    const dismiss = () => { host.remove(); trigger?.focus(); };
    stay.addEventListener('click', dismiss); discard.addEventListener('click', () => { host.remove(); proceed(); });
    dialog.addEventListener('keydown', event => { if (event.key === 'Escape') { event.preventDefault(); dismiss(); } else if (event.key === 'Tab') { event.preventDefault(); (document.activeElement === stay ? discard : stay).focus(); } });
    dialog.append(title, body, stay, discard); host.appendChild(dialog); document.body.appendChild(host); stay.focus();
}

function requestReviewSelectionChange(selection, trigger) {
    const review = reviewState(); const change = () => {
        unloadAuthoringReviewPreview(false); review.generation += 1; review.selected = selection; review.projection = null; review.activeKey = null; review.forms = {}; review.stale = {}; review.returnFocus = trigger; refreshAuthoringReviewSurface(); loadAuthoringReview();
    };
    if (Object.values(review.forms).some(form => form.dirty)) showReviewDirtyDialog(trigger, change); else change();
}

function selectAuthoringReviewTarget(selection, trigger) {
    requestReviewSelectionChange(selection, trigger);
}

function appendReviewText(parent, tag, text, className = '') {
    const element = document.createElement(tag); if (className) element.className = className; element.textContent = text; parent.appendChild(element); return element;
}

function mountAuthoringReviewPreview(host, checkpoint, url, loadButton) {
    if (!reviewPreviewUrlMatchesCheckpoint(url, checkpoint)) return;
    unloadAuthoringReviewPreview(false); const review = reviewState(); review.returnFocus = loadButton; review.previewLoaded = true;
    const frame = document.createElement('iframe'); frame.loading = 'lazy'; frame.title = `${checkpoint.lane_label} cp${checkpoint.round_position} 预览`; frame.setAttribute('sandbox', 'allow-scripts allow-pointer-lock'); frame.src = url;
    const overlay = document.createElement('button'); overlay.type = 'button'; overlay.className = 'iframe-overlay'; overlay.textContent = '点击后聚焦游戏以使用键盘输入'; overlay.addEventListener('click', () => { frame.focus(); overlay.remove(); }); host.append(frame, overlay);
    host.closest('[data-ui="checkpoint-review-preview"]')?.querySelector('.review-preview-unloaded')?.remove();
}

function renderBlockedReviewCell(item) {
    const article = document.createElement('section'); article.className = 'manual-verdict-cell blocked-review-cell'; article.dataset.ui = 'blocked-review-cell'; article.dataset.lane = item.lane_id;
    appendReviewText(article, 'p', `阻断原因：${item.blocking?.code || 'checkpoint_not_ready'}`, 'review-blocking-code');
    appendReviewText(article, 'p', '此处缺少可追溯的 Lane、评分点版本或制品哈希。请返回运行对比并刷新。');
    const refresh = document.createElement('button'); refresh.type = 'button'; refresh.textContent = '刷新复核'; refresh.addEventListener('click', () => loadAuthoringReview());
    const returnToExecution = document.createElement('button'); returnToExecution.type = 'button'; returnToExecution.textContent = '返回运行对比'; returnToExecution.addEventListener('click', () => returnToAuthoringBuild(item.lane_id));
    article.append(refresh, returnToExecution); return article;
}

function renderReviewCell(item, expanded = true) {
    return item?.writable && item.cell ? renderManualReviewCell(item, expanded) : renderBlockedReviewCell(item);
}

const VERDICT_GLYPH = {pass: '\u2713', fail: '\u2717', untested: '\u2014', unfilled: '?'};

// Six points per round put the verdict forms metres apart, so only the point being judged keeps its
// form open; everything else collapses to its identity, state and a disclosure.
function reviewActiveRowIndex(rows) {
    return (rows || []).findIndex(row => (row.cells || []).some(item => item?.writable && item.cell && !item.cell.latest_revision));
}

function renderManualReviewCell(item, expanded = true) {
    const cell = item.cell; const review = reviewState(); const key = reviewCellKey(cell); const formState = review.forms[key] || (review.forms[key] = {verdict: cell.latest_revision?.verdict || 'untested', note: cell.latest_revision?.note || '', dirty: false});
    const article = document.createElement('section'); article.className = 'manual-verdict-cell'; article.dataset.ui = 'manual-verdict-cell'; article.dataset.lane = cell.lane_id;
    article.classList.toggle('is-dirty', Boolean(formState.dirty)); article.classList.add(`verdict-${formState.verdict}`);
    // The collapsed row has to answer "is this point judged, and how" from across the desk, so the saved
    // verdict gets a badge; the status line beside it keeps the wording screen readers announce.
    const state = cell.latest_revision?.verdict || 'unfilled';
    const badge = appendReviewText(article, 'span', VERDICT_GLYPH[state], 'verdict-state'); badge.dataset.ui = 'verdict-state'; badge.dataset.state = state; badge.setAttribute('aria-hidden', 'true');
    const identity = appendReviewText(article, 'p', `Lane ${cell.lane_ordinal} · ${cell.adapter_id} ${cell.adapter_version} · cp${cell.original_round_position} · Checkpoint ${shortHash(cell.checkpoint_id)} · 制品 SHA-256 ${shortHash(cell.artifact_sha256)} · 评分点 SHA-256 ${shortHash(cell.scoring_point_content_sha256)}`, 'review-cell-identity'); identity.id = `review-cell-${key}`; identity.title = `Checkpoint ${cell.checkpoint_id}\n制品 SHA-256 ${cell.artifact_sha256}\n评分点 SHA-256 ${cell.scoring_point_content_sha256}`;
    const meta = document.createElement('div'); meta.className = 'review-cell-meta'; article.appendChild(meta);
    const source = appendReviewText(meta, 'span', '人工结论', 'review-source-chip'); source.dataset.ui = 'manual-source';
    const statusText = review.pending[key] ? '正在保存本格人工结论…' : (cell.latest_revision ? `已保存：${cell.latest_revision.verdict}` : '未保存：untested');
    const status = appendReviewText(meta, 'p', statusText, 'review-save-status'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite'); status.setAttribute('aria-atomic', 'true');
    if (formState.dirty && !review.pending[key]) appendReviewText(meta, 'p', '有未保存的人工结论', 'review-dirty-status');
    const stale = review.stale[key];
    const panel = document.createElement('details'); panel.className = 'verdict-form'; panel.dataset.ui = 'verdict-form';
    panel.open = Boolean(stale || formState.dirty || review.pending[key] || (formState.expanded ?? expanded));
    const disclosure = document.createElement('summary'); disclosure.dataset.reviewSummary = key; disclosure.textContent = cell.latest_revision ? '修改人工结论' : '记录人工结论';
    panel.appendChild(disclosure); article.appendChild(panel);
    panel.addEventListener('toggle', () => { formState.expanded = panel.open; });
    if (stale) {
        article.classList.add('is-stale'); appendReviewText(panel, 'p', '服务器上的人工结论已更新。已显示服务器版本；请明确选择“按当前选择重新填写”后再保存。').setAttribute('role', 'alert');
        const apply = document.createElement('button'); apply.type = 'button'; apply.dataset.ui = 'review-reapply'; apply.textContent = '按当前选择重新填写'; apply.addEventListener('click', () => applyStaleReviewChoice(item)); panel.appendChild(apply);
    } else if (item.writable) {
        const fieldset = document.createElement('fieldset'); fieldset.setAttribute('role', 'radiogroup'); fieldset.disabled = Boolean(review.pending[key]);
        const legend = document.createElement('legend'); legend.textContent = `人工结论：${cell.scoring_point_id} / Lane ${cell.lane_ordinal} / cp${cell.original_round_position}`; fieldset.appendChild(legend);
        const markDirty = () => { formState.dirty = true; article.classList.add('is-dirty'); if (!article.querySelector('.review-dirty-status')) appendReviewText(meta, 'p', '有未保存的人工结论', 'review-dirty-status'); };
        // The glyph is decoration over the verdict word, so the control's accessible name stays the
        // verdict itself rather than a symbol screen readers would have to interpret.
        ['pass', 'fail', 'untested'].forEach(verdict => { const label = document.createElement('label'); const radio = document.createElement('input'); radio.type = 'radio'; radio.name = `review-${key}`; radio.value = verdict; radio.checked = formState.verdict === verdict; radio.addEventListener('change', () => { formState.verdict = verdict; markDirty(); updateAuthoringReviewProgress(); }); const glyph = document.createElement('span'); glyph.className = 'verdict-glyph'; glyph.setAttribute('aria-hidden', 'true'); glyph.textContent = VERDICT_GLYPH[verdict]; label.append(radio, glyph, document.createTextNode(verdict)); fieldset.appendChild(label); });
        const noteLabel = document.createElement('label'); noteLabel.className = 'review-note-label'; noteLabel.textContent = '观察备注'; const note = document.createElement('textarea'); note.dataset.ui = 'review-note'; note.value = formState.note; note.addEventListener('input', () => { formState.note = note.value; markDirty(); }); noteLabel.appendChild(note);
        const save = document.createElement('button'); save.type = 'button'; save.className = 'primary'; save.textContent = review.pending[key] ? '正在保存本格人工结论…' : '保存本格人工结论'; save.dataset.reviewKey = key; save.setAttribute('aria-describedby', identity.id); save.disabled = review.pending[key]; save.addEventListener('click', () => saveAuthoringReviewCell(item, save)); panel.append(fieldset, noteLabel, save);
    } else appendReviewText(panel, 'p', '此结论当前不可写；请刷新或返回执行。');
    const history = document.createElement('details'); history.className = 'review-history'; history.dataset.ui = 'manual-history'; const historyTitle = document.createElement('summary'); historyTitle.textContent = '人工结论历史（只读）'; history.appendChild(historyTitle); const list = document.createElement('ol'); if (!cell.history.length) appendReviewText(list, 'li', '暂无人工结论历史。'); cell.history.forEach(entry => appendReviewText(list, 'li', `${entry.generation} · ${entry.reviewer_display_name} · ${entry.verdict} · ${entry.note || '无备注'} · ${entry.server_recorded_at}`)); history.appendChild(list);
    const drawers = document.createElement('div'); drawers.className = 'review-cell-drawers'; drawers.append(history, ...renderAutomatedEvidence(cell.evidence));
    panel.append(drawers); return article;
}

function renderAutomatedEvidence(evidence) {
    const items = Array.isArray(evidence?.items) ? evidence.items : [];
    const groups = new Map();
    items.forEach(item => {
        const source = item?.source === 'model_judge' || item?.kind === 'model_judge' ? 'model_judge' : 'deterministic';
        if (!groups.has(source)) groups.set(source, []); groups.get(source).push(item);
    });
    if (!groups.size) groups.set('deterministic', []);
    return [...groups].map(([source, sourceItems]) => {
        const drawer = document.createElement('details'); drawer.className = `automated-evidence ${source}`; drawer.dataset.ui = 'automated-evidence'; drawer.dataset.evidenceSource = source;
        const title = document.createElement('summary'); title.textContent = source === 'model_judge' ? '模型裁判证据（只读）' : '确定性证据（只读）'; drawer.appendChild(title);
        if (!sourceItems.length) appendReviewText(drawer, 'p', '没有可显示的自动化证据。人工结论不受影响。');
        else { const list = document.createElement('ol'); sourceItems.forEach(item => appendReviewText(list, 'li', `${item.evidence_id || item.id || item.kind || source} · ${item.summary || item.timestamp || '只读证据'}`)); drawer.appendChild(list); }
        return drawer;
    });
}

function applyStaleReviewChoice(item) {
    const review = reviewState(); const key = reviewCellKey(item.cell); const stale = review.stale[key] || review.forms[key];
    if (!stale) return;
    review.forms[key] = {...stale, dirty: true}; delete review.stale[key];
    refreshAuthoringReviewSurface();
    document.querySelector(`[data-review-key="${key}"]`)?.focus();
}

async function saveAuthoringReviewCell(item, button) {
    const cell = item.cell; const review = reviewState(); const key = reviewCellKey(cell); const form = review.forms[key]; if (!review.reviewerName.trim()) { review.reviewerError = '请先填写复核署名，再保存人工结论。'; refreshAuthoringReviewSurface(); document.querySelector('[data-ui="reviewer-input"]')?.focus(); return; }
    review.pending[key] = true; refreshAuthoringReviewSurface(); const draft = draftState.active; const sequence = review.generation; const activeKey = review.activeKey;
    const checkpointRoundPosition = activeKey?.round_position;
    if (!Number.isInteger(checkpointRoundPosition)) { delete review.pending[key]; review.status = '保存失败；当前 Checkpoint 已变化。'; refreshAuthoringReviewSurface(draft); return; }
    const path = `/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(cell.lane_set_id)}/review/cells/${encodeURIComponent(cell.lane_id)}/${checkpointRoundPosition}/${encodeURIComponent(cell.checkpoint_id)}/${encodeURIComponent(cell.scoring_point_id)}/${cell.review_scope}`;
    try {
        const response = await fetch(`${API}${path}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({reviewer_display_name: review.reviewerName.trim(), verdict: form.verdict, note: form.note, expected_generation: cell.generation})});
        const truth = await response.json(); if (!reviewOperationIsCurrent(sequence, draft, activeKey)) return;
        if (response.status === 409) {
            const current = truth?.detail?.code === 'stale_generation' ? truth.detail.current : null;
            if (!current || reviewCellKey(current) !== key) throw new Error('stale response did not contain this cell');
            Object.assign(cell, current);
            review.stale[key] = {
                verdict: current.latest_revision?.verdict || form.verdict,
                note: current.latest_revision?.note || form.note,
                dirty: true,
            };
        } else if (!response.ok) throw new Error('save failed'); else { Object.assign(cell, truth); review.forms[key] = {...form, dirty: false, expanded: false}; review.status = '人工结论已保存，并保留了本次复核归属与 Checkpoint 证据。'; review.statusKind = 'success'; }
    } catch (_) { if (reviewOperationIsCurrent(sequence, draft, activeKey)) { review.status = '未能保存人工结论。当前选择和观察备注仍保留在此处；请检查连接后重试。'; review.statusKind = 'error'; } }
    finally {
        const stillCurrent = reviewOperationIsCurrent(sequence, draft, activeKey);
        delete review.pending[key];
        if (!stillCurrent) return;
        refreshAuthoringReviewSurface(draft);
        // A saved cell collapses its form, so focus lands on the disclosure that now holds it.
        const saveButton = document.querySelector(`[data-review-key="${key}"]`);
        (saveButton?.offsetParent ? saveButton : document.querySelector(`[data-review-summary="${key}"]`))?.focus();
    }
}

function renderFinalRegressionReview(projection) {
    if (!projection.final_regression_rows?.length) return null; const section = document.createElement('section'); section.className = 'final-regression-review'; section.dataset.ui = 'final-regression-review'; appendReviewText(section, 'h3', '最终 Checkpoint 回归清单'); appendReviewText(section, 'p', '在最终 Checkpoint 上重新核对前序轮次的保留要求；这些结论不会改写原轮次结论。'); const activeRow = reviewActiveRowIndex(projection.final_regression_rows); projection.final_regression_rows.forEach((row, index) => { const item = document.createElement('article'); item.className = 'manual-review-row'; item.classList.toggle('single-lane', row.cells.length === 1); const lead = document.createElement('header'); lead.className = 'manual-review-lead'; appendReviewText(lead, 'h4', `${row.point.point_id} · 原第 ${row.point.original_round_position} 轮保留要求`); appendReviewText(lead, 'p', `评分点 SHA-256 ${shortHash(row.point.content_sha256)}`, 'review-point-hash').title = row.point.content_sha256 || ''; item.appendChild(lead); row.cells.forEach(cell => item.appendChild(renderReviewCell(cell, index === activeRow))); section.appendChild(item); }); return section;
}

function renderReviewTargetSelector(selector, selected) {
    const targets = reviewTargetsFromExecution(); if (!targets.length) return;
    const laneTargets = [...new Map(targets.map(target => [target.lane_id, target])).values()];
    const selectedLane = laneTargets.find(target => target.lane_id === selected?.lane_id) || laneTargets[0];
    const rounds = [...new Set(targets.filter(target => target.lane_id === selectedLane.lane_id).map(target => target.round_position))].sort((left, right) => left - right);
    const selectedRound = rounds.includes(selected?.round_position) ? selected.round_position : rounds[0];
    const checkpoints = targets.filter(target => target.lane_id === selectedLane.lane_id && target.round_position === selectedRound);
    const selectedCheckpoint = checkpoints.find(target => target.checkpoint_id === selected?.checkpoint_id) || checkpoints[0];
    const makeSelect = (labelText, ui, options, value, text, choose) => {
        const label = document.createElement('label'); label.textContent = labelText;
        const select = document.createElement('select'); select.dataset.ui = ui;
        options.forEach(optionValue => { const option = document.createElement('option'); option.value = value(optionValue); option.textContent = text(optionValue); option.selected = option.value === value(choose); select.appendChild(option); });
        label.appendChild(select); selector.appendChild(label); return select;
    };
    const laneSelect = makeSelect('选择 Lane', 'review-lane-selector', laneTargets, target => target.lane_id, target => `Lane ${target.lane_ordinal}`, selectedLane);
    const roundSelect = makeSelect('选择轮次', 'review-round-selector', rounds, round => String(round), round => `第 ${round} 轮`, selectedRound);
    const checkpointSelect = makeSelect('选择已发布 Checkpoint', 'review-checkpoint-selector', checkpoints, target => target.checkpoint_id, target => `cp${target.round_position} · ${shortHash(target.checkpoint_id)}`, selectedCheckpoint);
    laneSelect.addEventListener('change', () => { const next = targets.find(target => target.lane_id === laneSelect.value && target.round_position === selectedRound) || targets.find(target => target.lane_id === laneSelect.value); if (next) selectAuthoringReviewTarget(next, laneSelect); });
    roundSelect.addEventListener('change', () => { const next = targets.find(target => target.lane_id === selectedLane.lane_id && target.round_position === Number(roundSelect.value)); if (next) selectAuthoringReviewTarget(next, roundSelect); });
    checkpointSelect.addEventListener('change', () => { const next = checkpoints.find(target => target.checkpoint_id === checkpointSelect.value); if (next) selectAuthoringReviewTarget(next, checkpointSelect); });
}

function renderReviewAttribution(selector) {
    const review = reviewState(); const label = document.createElement('label'); label.textContent = '复核署名（仅作归属，不代表已验证身份）';
    const input = document.createElement('input'); input.dataset.ui = 'reviewer-input'; input.placeholder = '输入本次复核显示名'; input.required = true; input.value = review.reviewerName;
    input.addEventListener('input', () => { review.reviewerName = input.value; review.reviewerError = ''; selector.querySelector('[data-ui="reviewer-required"]')?.remove(); }); label.appendChild(input); selector.appendChild(label);
    if (review.reviewerError) { const error = appendReviewText(selector, 'p', review.reviewerError, 'reviewer-required'); error.dataset.ui = 'reviewer-required'; error.setAttribute('role', 'alert'); input.setAttribute('aria-describedby', 'reviewer-required-message'); error.id = 'reviewer-required-message'; }
}

function authoringReviewProgress(projection = reviewState().projection) {
    const review = reviewState(); const counts = {total: 0, pass: 0, fail: 0, untested: 0};
    (projection?.ordinary_rows || []).flatMap(row => row.cells || []).forEach(item => {
        if (!item?.writable || !item.cell) return;
        const verdict = review.forms[reviewCellKey(item.cell)]?.verdict || item.cell.latest_revision?.verdict || 'untested';
        counts.total += 1; counts[verdict] += 1;
    });
    return counts;
}

function authoringReviewProgressText(projection = reviewState().projection) {
    const counts = authoringReviewProgress(projection);
    return `人工复核 ${counts.total} 项 · pass ${counts.pass} · fail ${counts.fail} · untested ${counts.untested}`;
}

function updateAuthoringReviewProgress(projection = reviewState().projection) {
    const text = authoringReviewProgressText(projection);
    document.querySelectorAll('[data-ui="review-progress"]').forEach(element => { element.textContent = text; });
}

function renderAuthoringReviewWorkspace(draft, projection = reviewState().projection) {
    const review = reviewState(); if (projection) review.projection = projection;
    const section = document.createElement('section'); section.className = 'authoring-review-workspace'; section.dataset.ui = 'authoring-review-workspace'; appendReviewText(section, 'h2', 'Checkpoint 回放与人工复核');
    const build = selectedAuthoringReviewBuild(); const lanes = build ? [build.lane] : (draftState.laneSet?.lanes || projection?.lanes || []); const laneCount = lanes.length; const header = document.createElement('header'); header.className = 'review-workspace-header'; header.dataset.ui = 'review-workspace-header';
    appendReviewText(header, 'p', '长程 Long-Horizon / 任务模式 / Checkpoint 回放与人工复核', 'review-breadcrumb');
    appendReviewText(header, 'p', `冻结任务：${draft.title} · 修订版 ${build?.laneSet?.draft_revision ?? draftState.laneSet?.draft_revision ?? draft.revision}`, 'review-frozen-task');
    appendReviewText(header, 'p', laneCount === 1 ? '1 Lane' : `${laneCount} Lanes`, 'review-lane-count');
    const workspaceStatus = appendReviewText(header, 'p', review.loading ? '复核工作区正在加载。' : (review.readError ? '复核工作区读取失败。' : '复核工作区已就绪。'), 'review-workspace-status'); workspaceStatus.setAttribute('role', 'status'); workspaceStatus.setAttribute('aria-live', 'polite'); section.appendChild(header);
    const selector = document.createElement('section'); selector.className = 'review-selector'; selector.dataset.ui = 'review-selector'; const selected = review.selected || reviewSelectionFromExecution(); renderReviewAttribution(selector); appendReviewText(selector, 'p', '选择 Lane、轮次和已发布 Checkpoint', 'review-selector-title');
    if (selected) { const summary = appendReviewText(selector, 'p', `已选 Lane / 第 ${selected.round_position} 轮 / ${selected.checkpoint_id}`); summary.dataset.ui = 'review-selected-key'; renderReviewTargetSelector(selector, selected); const refresh = document.createElement('button'); refresh.type = 'button'; refresh.textContent = '刷新复核'; refresh.addEventListener('click', () => loadAuthoringReview(draft)); selector.appendChild(refresh); }
    else appendReviewText(selector, 'p', `该 Lane 的第 ${draft.rounds?.[0]?.position ?? 1} 轮没有已验证的 Checkpoint，不能加载预览或保存人工结论。`); section.appendChild(selector);
    if (!projection?.active_key || review.readError) { appendReviewText(section, 'p', review.status || (selected ? 'Checkpoint 无法验证；未提供预览或人工复核入口。' : `该 Lane 的第 ${draft.rounds?.[0]?.position ?? 1} 轮没有已验证的 Checkpoint，不能加载预览或保存人工结论。`), 'lane-read-error'); const refresh = document.createElement('button'); refresh.type = 'button'; refresh.textContent = '刷新复核'; refresh.addEventListener('click', () => loadAuthoringReview(draft)); section.appendChild(refresh); return section; }
    review.activeKey = projection.active_key; if (review.status) { const status = appendReviewText(section, 'p', review.status, 'review-operation-status'); status.setAttribute('role', review.statusKind === 'error' ? 'alert' : 'status'); status.setAttribute('aria-live', review.statusKind === 'error' ? 'assertive' : 'polite'); }
    const lane = projection.lanes?.find(item => item.id === projection.active_key.lane_id);
    const checkpoint = {id: projection.active_key.checkpoint_id, round_position: projection.active_key.round_position, entry_path: projection.active_key.entry_path, lane_label: `Lane ${lane?.ordinal ?? projection.active_key.lane_ordinal ?? projection.active_key.lane_id}`};
    const frozenRound = (build?.laneSet?.frozen_snapshot?.rounds || draftState.laneSet?.frozen_snapshot?.rounds || []).find(round => round.position === checkpoint.round_position || round.id === projection.active_key.original_round_id);
    const turnType = frozenRound?.turn_type || 'build'; const card = document.createElement('article'); card.className = 'round-card'; card.dataset.ui = 'authoring-review-round-card';
    const cardHeader = document.createElement('header'); cardHeader.className = 'round-header'; const cardTitle = document.createElement('div'); cardTitle.className = 'round-title';
    appendReviewText(cardTitle, 'span', `第 ${checkpoint.round_position} 轮`, 'round-no'); appendReviewText(cardTitle, 'span', TURN_LABEL[turnType] || turnType, `turn-badge turn-${turnType}`);
    appendReviewText(cardTitle, 'code', checkpoint.lane_label, 'lb-sub'); appendReviewText(cardTitle, 'code', `Checkpoint ${shortHash(checkpoint.id)}`, 'lb-sub');
    const cardScore = document.createElement('div'); cardScore.className = 'round-score'; const progress = appendReviewText(cardScore, 'span', authoringReviewProgressText(projection), 'lb-sub'); progress.dataset.ui = 'review-progress'; cardHeader.append(cardTitle, cardScore); card.appendChild(cardHeader);
    const cardBody = document.createElement('div'); cardBody.className = 'round-body'; const left = document.createElement('div'); left.className = 'round-left'; const right = document.createElement('div'); right.className = 'round-right';
    const preview = document.createElement('section'); preview.className = 'checkpoint-review-preview'; preview.dataset.ui = 'checkpoint-review-preview'; appendReviewText(preview, 'h3', `预览：${checkpoint.lane_label} · 第 ${checkpoint.round_position} 轮 · ${shortHash(checkpoint.id)} · ${shortHash(projection.active_key.artifact_sha256)} · 独立预览源`); appendReviewText(preview, 'p', `冻结适配器：${lane?.adapter_id || '未知'} ${lane?.adapter_version || '版本未知'}`, 'review-frozen-adapter'); const host = document.createElement('div'); host.className = 'review-preview-host'; preview.appendChild(host);
    const load = document.createElement('button'); load.type = 'button'; load.textContent = '加载预览'; load.disabled = !reviewPreviewUrlMatchesCheckpoint(projection.selected_preview_url, checkpoint); load.addEventListener('click', () => mountAuthoringReviewPreview(host, checkpoint, projection.selected_preview_url, load)); preview.appendChild(load); if (load.disabled) appendReviewText(preview, 'p', 'Checkpoint 无法验证；未提供预览或人工复核入口。'); else { if (!review.previewLoaded) appendReviewText(preview, 'p', '尚未加载预览。确认下面的 Lane、轮次和 Checkpoint 后，选择“加载预览”。', 'review-preview-unloaded'); const open = document.createElement('a'); open.href = projection.selected_preview_url; open.target = '_blank'; open.rel = 'noopener'; open.textContent = '在新标签页打开预览'; preview.appendChild(open); if (review.previewLoaded) mountAuthoringReviewPreview(host, checkpoint, projection.selected_preview_url, load); }
    left.appendChild(preview); const message = document.createElement('div'); message.className = 'round-message'; appendReviewText(message, 'span', '本轮冻结用户消息', 'lb-sub'); appendReviewText(message, 'span', frozenRound?.prompt || '冻结快照中没有本轮提示词。'); left.appendChild(message);
    const grid = document.createElement('section'); grid.className = 'manual-review-grid'; grid.dataset.ui = 'manual-review-grid'; const activeRow = reviewActiveRowIndex(projection.ordinary_rows); projection.ordinary_rows.forEach((row, index) => { const item = document.createElement('article'); item.className = 'manual-review-row judge-item'; item.dataset.ui = 'manual-review-row'; item.classList.toggle('single-lane', row.cells.length === 1); const lead = document.createElement('header'); lead.className = 'manual-review-lead'; appendReviewText(lead, 'h3', row.point.point_id); appendReviewText(lead, 'p', `${row.point.category} · ${row.point.operation}`, 'review-point-kind'); appendReviewText(lead, 'p', row.point.expected_result, 'review-point-expected'); appendReviewText(lead, 'p', `原第 ${row.point.original_round_position} 轮 · 评分点 SHA-256 ${shortHash(row.point.content_sha256)}`, 'review-point-hash').title = row.point.content_sha256 || ''; item.appendChild(lead); row.cells.forEach(cell => item.appendChild(renderReviewCell(cell, index === activeRow))); grid.appendChild(item); }); if (!projection.ordinary_rows.length) appendReviewText(grid, 'p', '本轮没有可复核的评分点。'); right.appendChild(grid); cardBody.append(left, right); card.append(cardBody); section.appendChild(card); updateAuthoringReviewProgress(projection); const final = renderFinalRegressionReview(projection); if (final) section.appendChild(final); return section;
}

function laneAdapterIsolationGap(adapter) {
    if (adapter.kind !== 'custom' || adapter.eligible) return '';
    const missing = Object.entries(adapter.isolation_controls || {}).filter(([, state]) => state !== 'enforced').map(([control]) => control);
    return missing.length ? `\u7f3a\u5c11\u9694\u79bb\u63a7\u5236\uff1a${missing.join(', ')}` : '\u5b89\u5168\u72b6\u6001\u672a\u77e5\uff0c\u65e0\u6cd5\u542f\u7528\u81ea\u5b9a\u4e49\u9002\u914d\u5668\u3002';
}

// Registered local CLIs run as the current OS user, so keep that execution boundary visible.
function laneAdapterTrustNotice(adapter) {
    if (adapter.kind !== 'local_trusted' || !adapter.eligible) return null;
    const safety = document.createElement('span'); safety.className = 'lane-adapter-trust'; safety.dataset.ui = 'adapter-trust-notice';
    safety.textContent = '\u672c\u673a CLI \u4f1a\u4ee5\u5f53\u524d Windows \u7528\u6237\u8eab\u4efd\u8fd0\u884c\u3002';
    return safety;
}

function laneAdapterUnavailableReason(adapter) {
    if (adapter.checked === false || adapter.reason === 'not_checked') return '\u9009\u62e9\u540e\u68c0\u6d4b';
    const reasons = {
        version_probe_failed: '\u672a\u627e\u5230 Harness \u547d\u4ee4\uff0c\u6216\u7248\u672c\u68c0\u6d4b\u547d\u4ee4\u6267\u884c\u5931\u8d25',
        version_probe_timeout: '\u7248\u672c\u68c0\u6d4b\u8d85\u65f6',
        version_probe_output_limited: '\u7248\u672c\u68c0\u6d4b\u8f93\u51fa\u8d85\u8fc7\u9650\u5236',
        isolation_unknown: '\u81ea\u5b9a\u4e49 Harness \u7684\u9694\u79bb\u8bc1\u636e\u4e0d\u5b8c\u6574',
    };
    if (adapter.reason === 'authentication_required') {
        return adapter.id?.startsWith('cursor-backend+')
            ? '\u9700\u8981\u4e3a Arena \u670d\u52a1\u914d\u7f6e CURSOR_API_KEY'
            : '\u5df2\u5b89\u88c5\uff0c\u4f46\u5c1a\u672a\u767b\u5f55\u6216\u51ed\u636e\u65e0\u6548';
    }
    return reasons[adapter.reason] || adapter.reason;
}

function laneAdapterChecked(adapter) {
    return adapter?.checked !== false && adapter?.reason !== 'not_checked';
}

function laneAdapterSelectable(adapter) {
    return Boolean(adapter?.eligible || !laneAdapterChecked(adapter));
}

function laneAdapterIdentity(adapter) {
    if (draftState.laneAdapterCheckingId === adapter.id) return `${adapter.id} \u00b7 \u6b63\u5728\u68c0\u6d4b\u2026`;
    const reason = laneAdapterUnavailableReason(adapter);
    return `${adapter.id} \u00b7 ${adapter.version || reason || '\u4e0d\u53ef\u7528'}${adapter.version && reason ? ` \u00b7 ${reason}` : ''}`;
}

async function probeLaneAdapter(adapterId, focusSelector = '') {
    const draft = draftState.active;
    const adapter = draftState.laneAdapters.find(item => item.id === adapterId);
    if (!draft || !adapter || draftState.laneAdapterCheckingId) return;
    const laneSequence = draftState.laneSequence;
    const probeSequence = ++draftState.laneAdapterProbeSequence;
    draftState.laneAdapterCheckingId = adapterId;
    draftState.laneStatus = `\u6b63\u5728\u68c0\u6d4b ${adapter.display_name || adapter.id}\u2026`;
    renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/adapters/${encodeURIComponent(adapterId)}?revision=${encodeURIComponent(draft.revision)}`);
        if (!response.ok) throw new Error('adapter probe failed');
        const checked = await response.json();
        if (probeSequence !== draftState.laneAdapterProbeSequence || !laneOperationIsCurrent(laneSequence, draft)) return;
        draftState.laneAdapters = draftState.laneAdapters.map(item => item.id === adapterId ? checked : item);
        const reason = laneAdapterUnavailableReason(checked);
        draftState.laneStatus = checked.eligible
            ? `${checked.display_name || checked.id} \u68c0\u6d4b\u901a\u8fc7\u3002`
            : `${checked.display_name || checked.id} \u4e0d\u53ef\u7528\uff1a${reason || '\u5f53\u524d\u4e0d\u53ef\u6267\u884c'}\u3002`;
    } catch (_) {
        if (probeSequence === draftState.laneAdapterProbeSequence && laneOperationIsCurrent(laneSequence, draft)) {
            draftState.laneStatus = `\u65e0\u6cd5\u68c0\u6d4b ${adapter.display_name || adapter.id}\uff1b\u672a\u521b\u5efa\u4efb\u4f55 Build\u3002`;
        }
    } finally {
        if (probeSequence === draftState.laneAdapterProbeSequence && laneOperationIsCurrent(laneSequence, draft)) {
            draftState.laneAdapterCheckingId = '';
            renderLaneWorkspace();
            if (focusSelector) queueMicrotask(() => document.querySelector(focusSelector)?.focus());
        }
    }
}

function selectLaneAdapter(adapterId, focusSelector) {
    draftState.laneSelection = adapterId ? [adapterId] : [];
    const adapter = draftState.laneAdapters.find(item => item.id === adapterId);
    if (adapter && !laneAdapterChecked(adapter)) probeLaneAdapter(adapter.id, focusSelector);
    else {
        renderLaneWorkspace();
        if (focusSelector) document.querySelector(focusSelector)?.focus();
    }
}

// The option label carries the same provenance the card used to show, so an unavailable harness
// cannot look ready and the picked adapter's identity is legible without opening a disclosure.
function laneAdapterOptionText(adapter) {
    const gap = laneAdapterIsolationGap(adapter);
    return `${adapter.display_name} \u00b7 ${laneAdapterIdentity(adapter)}${gap ? ` \u00b7 ${gap}` : ''}`;
}

function laneAdapterOptionGroup(label, adapters, decorate) {
    if (!adapters.length) return null;
    const group = document.createElement('optgroup'); group.label = label;
    adapters.forEach(adapter => {
        const option = document.createElement('option'); option.value = adapter.id; option.textContent = laneAdapterOptionText(adapter);
        decorate(option, adapter); group.appendChild(option);
    });
    return group;
}

function renderLaneAdapterDetail(adapter) {
    const detail = document.createElement('div'); detail.className = 'lane-adapter-picked';
    const name = document.createElement('strong'); name.textContent = adapter.display_name;
    const identity = document.createElement('span'); identity.className = 'lane-adapter-detail'; identity.id = `adapter-reason-${adapter.id}`; identity.textContent = laneAdapterIdentity(adapter);
    detail.append(name, identity);
    const trust = laneAdapterTrustNotice(adapter); if (trust) detail.appendChild(trust);
    const disclosure = document.createElement('details'); const summary = document.createElement('summary'); summary.textContent = '\u7ed3\u6784\u5316\u9002\u914d\u5668\u914d\u7f6e'; disclosure.appendChild(summary);
    [['name', adapter.display_name], ['id', adapter.id], ['version', adapter.version || '\u672a\u77e5'], ['capabilities', Object.keys(adapter.capabilities || {}).join(', ') || '\u65e0']].forEach(([title, value]) => { const row = document.createElement('p'); row.textContent = `${title}: ${value}`; disclosure.appendChild(row); });
    detail.appendChild(disclosure); return detail;
}

function renderLaneAdapterSetupGuide(adapter) {
    const guide = adapter?.setup;
    if (!guide) return null;
    const card = document.createElement('section'); card.className = 'lane-adapter-setup'; card.dataset.ui = 'adapter-setup-guide';
    const heading = document.createElement('strong'); heading.textContent = `\u5982\u4f55\u914d\u7f6e ${guide.harness_label || laneAdapterConfiguration(adapter).harnessLabel}`; card.appendChild(heading);
    const diagnostic = document.createElement('p'); diagnostic.className = adapter.eligible ? 'lane-adapter-setup-ready' : 'lane-adapter-setup-warning';
    diagnostic.textContent = adapter.eligible
        ? `\u5f53\u524d\u72b6\u6001\uff1a\u68c0\u6d4b\u901a\u8fc7\uff08${adapter.version || '\u7248\u672c\u672a\u77e5'}\uff09`
        : `\u5f53\u524d\u72b6\u6001\uff1a${laneAdapterUnavailableReason(adapter) || '\u5f53\u524d\u4e0d\u53ef\u6267\u884c'}`;
    card.appendChild(diagnostic);
    const appendCommands = (title, commands, ui) => {
        if (!commands?.length) return;
        const label = document.createElement('span'); label.className = 'lane-adapter-setup-label'; label.textContent = title; card.appendChild(label);
        commands.forEach(command => { const code = document.createElement('code'); code.dataset.ui = ui; code.textContent = command; card.appendChild(code); });
    };
    const appendSteps = (title, steps, className = '') => {
        if (!steps?.length) return;
        const label = document.createElement('span'); label.className = 'lane-adapter-setup-label'; label.textContent = title; card.appendChild(label);
        const list = document.createElement('ol'); if (className) list.className = className;
        steps.forEach(step => { const item = document.createElement('li'); item.textContent = step; list.appendChild(item); });
        card.appendChild(list);
    };
    appendCommands('\u5b89\u88c5', guide.install_commands, 'adapter-install-command');
    appendSteps('\u767b\u5f55 / \u914d\u7f6e', guide.configuration_steps);
    appendCommands('\u9a8c\u8bc1', guide.verification_commands, 'adapter-verify-command');
    if (guide.notes?.length) appendSteps('\u6ce8\u610f', guide.notes, 'lane-adapter-setup-notes');
    if (guide.docs_url) {
        const link = document.createElement('a'); link.href = guide.docs_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.textContent = '\u6253\u5f00\u5b98\u65b9\u914d\u7f6e\u6587\u6863'; card.appendChild(link);
    }
    return card;
}

function laneAdapterConfiguration(adapter) {
    const id = String(adapter?.id || '');
    const displayName = String(adapter?.display_name || id);
    const idSeparator = id.indexOf('+');
    const displayParts = displayName.split(/\s+\+\s+/);
    if (idSeparator > 0) {
        return {
            harnessId: id.slice(0, idSeparator),
            harnessLabel: displayParts.length > 1 ? displayParts[0] : id.slice(0, idSeparator),
            modelLabel: displayParts.length > 1 ? displayParts.slice(1).join(' + ') : id.slice(idSeparator + 1),
        };
    }
    if (adapterIsCodex(adapter)) {
        return {
            harnessId: 'codex',
            harnessLabel: 'Codex',
            modelLabel: displayName.replace(/^Codex(?:\s+\+)?\s*/i, '') || '\u9ed8\u8ba4\u6a21\u578b',
        };
    }
    return {harnessId: id, harnessLabel: displayName, modelLabel: '\u9ed8\u8ba4\u6a21\u578b'};
}

const TERMINAL_DRAFT_BATCH_STATES = new Set(['completed', 'partial', 'failed', 'cancelled']);
const DRAFT_BATCH_STATUS_LABELS = {
    queued: '排队中', preparing: '准备中', running: '运行中', completed: '已完成',
    partial: '部分完成', failed: '失败', cancelled: '已停止', skipped: '已跳过',
};

function draftBatchOperationIsCurrent(draft) {
    return Boolean(draft && draftState.laneMode && draftState.active?.id === draft.id
        && draftState.active?.revision === draft.revision
        && draftState.laneTargetId === draft.id && draftState.laneTargetRevision === draft.revision);
}

function draftBatchIsActive() {
    return Boolean(draftState.laneBatch && !TERMINAL_DRAFT_BATCH_STATES.has(draftState.laneBatch.status));
}

function stopDraftBatchUpdates() {
    if (draftState.laneBatchPollTimer !== null) clearTimeout(draftState.laneBatchPollTimer);
    draftState.laneBatchPollTimer = null;
}

function scheduleDraftBatchPoll(draft, batchId = draftState.laneBatch?.id) {
    stopDraftBatchUpdates();
    if (!batchId || !draftBatchOperationIsCurrent(draft) || TERMINAL_DRAFT_BATCH_STATES.has(draftState.laneBatch?.status)) return;
    draftState.laneBatchPollTimer = setTimeout(() => {
        draftState.laneBatchPollTimer = null;
        loadDraftBatch(batchId, draft);
    }, 1500);
}

function draftBatchSelectedAdapters() {
    return draftState.laneBatchAdapterIds
        .map(id => draftState.laneAdapters.find(adapter => adapter.id === id && adapter.eligible))
        .filter(Boolean);
}

function draftBatchHasCapacity(adapterIds = draftState.laneBatchAdapterIds) {
    const existing = (draftState.laneSet?.lanes || []).map(lane => lane.adapter.id);
    return new Set([...existing, ...adapterIds]).size <= MAX_HARNESS_BUILDS_PER_LANE_SET;
}

function draftBatchHarnessGroups() {
    const groups = new Map();
    draftState.laneAdapters.forEach(adapter => {
        const configuration = laneAdapterConfiguration(adapter);
        if (!groups.has(configuration.harnessId)) groups.set(configuration.harnessId, {
            id: configuration.harnessId,
            label: configuration.harnessLabel,
            adapters: [],
        });
        groups.get(configuration.harnessId).adapters.push(adapter);
    });
    return [...groups.values()];
}

async function draftBatchSetHarnessSelection(group, checked) {
    const existing = draftState.laneBatchAdapterIds.filter(id => !group.adapters.some(adapter => adapter.id === id));
    if (!checked) {
        draftState.laneBatchAdapterIds = existing;
        draftState.laneBatchError = '';
        renderLaneWorkspace();
        return;
    }
    let preferred = group.adapters.find(adapter => adapter.id === draftState.laneBatchModelByHarness[group.id] && laneAdapterSelectable(adapter))
        || group.adapters.find(laneAdapterSelectable);
    if (!preferred) return;
    draftState.laneBatchModelByHarness[group.id] = preferred.id;
    if (!laneAdapterChecked(preferred)) {
        await probeLaneAdapter(preferred.id);
        preferred = group.adapters.map(adapter => draftState.laneAdapters.find(item => item.id === adapter.id) || adapter)
            .find(adapter => adapter.id === preferred.id);
        if (!preferred?.eligible) return;
    }
    const next = [...existing, preferred.id];
    if (!draftBatchHasCapacity(next)) {
        draftState.laneBatchError = `当前任务最多保留 ${MAX_HARNESS_BUILDS_PER_LANE_SET} 个 Harness Build。`;
        renderLaneWorkspace();
        return;
    }
    draftState.laneBatchAdapterIds = next;
    draftState.laneBatchError = '';
    renderLaneWorkspace();
}

async function draftBatchSetModel(group, adapterId) {
    draftState.laneBatchModelByHarness[group.id] = adapterId;
    const selected = draftState.laneBatchAdapterIds.some(id => group.adapters.some(adapter => adapter.id === id));
    if (!selected) return;
    let adapter = draftState.laneAdapters.find(item => item.id === adapterId);
    if (!laneAdapterChecked(adapter)) {
        await probeLaneAdapter(adapterId);
        adapter = draftState.laneAdapters.find(item => item.id === adapterId);
        if (!adapter?.eligible) return;
    }
    const next = [...draftState.laneBatchAdapterIds.filter(id => !group.adapters.some(item => item.id === id)), adapterId];
    if (!draftBatchHasCapacity(next)) {
        draftState.laneBatchError = `当前任务最多保留 ${MAX_HARNESS_BUILDS_PER_LANE_SET} 个 Harness Build。`;
        renderLaneWorkspace();
        return;
    }
    draftState.laneBatchAdapterIds = next;
    draftState.laneBatchError = '';
    renderLaneWorkspace();
}

async function draftBatchAddPickedAdapter(adapterId) {
    const adapter = draftState.laneAdapters.find(item => item.id === adapterId);
    if (!adapter) return;
    const configuration = laneAdapterConfiguration(adapter);
    const group = draftBatchHarnessGroups().find(item => item.id === configuration.harnessId);
    if (!group) return;
    draftState.laneBatchModelByHarness[group.id] = adapter.id;
    await draftBatchSetHarnessSelection(group, true);
    if (draftState.laneBatchAdapterIds.includes(adapter.id)) {
        draftState.laneBatchPickerAdapterId = '';
        renderLaneWorkspace();
    }
}

async function refreshDraftBatchAdapters(draft = draftState.active) {
    if (!draft || draftState.laneAdapterCheckingId || draftState.laneBatchPending || draftBatchIsActive()) return;
    const sequence = draftState.laneSequence;
    draftState.laneAdapterCheckingId = '__all__';
    draftState.laneStatus = '正在重新检测全部 Harness…';
    renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/adapters?revision=${encodeURIComponent(draft.revision)}&refresh=true`);
        if (!response.ok) throw new Error('adapter refresh failed');
        const data = await response.json();
        if (!laneOperationIsCurrent(sequence, draft)) return;
        draftState.laneAdapters = data.adapters || [];
        const eligible = draftState.laneAdapters.filter(adapter => adapter.eligible).length;
        draftState.laneStatus = `Harness 检测完成：${eligible} 个配置可执行。`;
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) draftState.laneStatus = '无法刷新 Harness 状态；现有 Build 与 Checkpoint 未受影响。';
    } finally {
        if (laneOperationIsCurrent(sequence, draft)) {
            draftState.laneAdapterCheckingId = '';
            renderLaneWorkspace();
        }
    }
}

async function adoptDraftBatchLaneSet(batch, draft) {
    const laneSetId = batch?.targets?.find(target => target.lane_set_id)?.lane_set_id;
    if (!laneSetId || !draftBatchOperationIsCurrent(draft)) return;
    await reopenLaneSet(laneSetId, draftState.laneSequence, draft);
}

async function applyDraftBatch(batch, draft) {
    const valid = batch?.parser_adapter_id === '__existing_draft__'
        && Array.isArray(batch.targets) && batch.targets.length > 0
        && batch.targets.every(target => target.draft_id === draft.id && Number(target.source_fingerprint) === draft.revision);
    if (!valid) throw new Error('batch_mismatch');
    draftState.laneBatch = batch;
    draftState.laneBatchError = '';
    localStorage.setItem(draftBatchStorageKey(draft), batch.id);
    await adoptDraftBatchLaneSet(batch, draft);
    if (!draftBatchOperationIsCurrent(draft)) return;
    if (TERMINAL_DRAFT_BATCH_STATES.has(batch.status)) {
        stopDraftBatchUpdates();
        if (draftState.laneSet && batch.targets.some(target => target.lane_set_id === draftState.laneSet.id)) {
            await loadLaneExecution(draft, draftState.laneSequence);
        }
    } else {
        scheduleDraftBatchPoll(draft, batch.id);
    }
}

async function loadDraftBatch(batchId, draft = draftState.active) {
    if (!batchId || !draftBatchOperationIsCurrent(draft)) return;
    try {
        const response = await fetch(`${API}/api/drafts/batches/${encodeURIComponent(batchId)}`);
        if (response.status === 404) {
            localStorage.removeItem(draftBatchStorageKey(draft));
            draftState.laneBatch = null;
            draftState.laneBatchError = '';
            renderLaneWorkspace();
            return;
        }
        const payload = await response.json();
        if (!response.ok) throw new Error(payload?.detail?.code || 'batch_read_failed');
        await applyDraftBatch(payload, draft);
    } catch (error) {
        if (!draftBatchOperationIsCurrent(draft)) return;
        draftState.laneBatchError = error.message === 'batch_mismatch'
            ? '保存的批次不属于当前任务或修订版。'
            : '暂时无法读取批量构建进度；稍后会自动重试。';
        scheduleDraftBatchPoll(draft, batchId);
    }
    if (draftBatchOperationIsCurrent(draft)) renderLaneWorkspace();
}

async function recoverDraftBatch(draft) {
    const batchId = localStorage.getItem(draftBatchStorageKey(draft));
    if (batchId) await loadDraftBatch(batchId, draft);
}

async function startDraftBatch(draft = draftState.active) {
    const adapters = draftBatchSelectedAdapters();
    const throughRound = draftState.laneBatchThroughRound;
    if (!draft || draftState.laneBatchPending || draftBatchIsActive() || !adapters.length
        || !draftBatchHasCapacity() || (throughRound !== null && (throughRound < 1 || throughRound > draft.rounds.length))) return;
    draftState.laneBatchPending = true;
    draftState.laneBatchError = '';
    renderLaneWorkspace();
    try {
        const payload = {
            base_revision: draft.revision,
            target_adapter_ids: adapters.map(adapter => adapter.id),
            concurrency: adapters.length,
        };
        if (throughRound !== null) payload.through_round = throughRound;
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/batch-builds`, {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
        });
        const batch = await response.json();
        if (!response.ok) throw new Error(batch?.detail?.code || 'batch_start_failed');
        if (!draftBatchOperationIsCurrent(draft)) return;
        await applyDraftBatch(batch, draft);
    } catch (error) {
        if (draftBatchOperationIsCurrent(draft)) {
            const messages = {
                target_already_active: '所选 Harness 已在另一个批次中运行。',
                build_capacity: `当前任务最多保留 ${MAX_HARNESS_BUILDS_PER_LANE_SET} 个 Harness Build。`,
                stale_revision: '任务修订版已变化，请返回步骤 1 刷新后重试。',
                target_adapter_unavailable: '所选 Harness 当前不可执行，请刷新 Harness 状态。',
            };
            draftState.laneBatchError = messages[error.message] || '无法启动批量构建；已有 Build 与 Checkpoint 未被修改。';
        }
    } finally {
        if (draftBatchOperationIsCurrent(draft)) {
            draftState.laneBatchPending = false;
            renderLaneWorkspace();
        }
    }
}

async function cancelDraftBatch(draft = draftState.active) {
    if (!draft || draftState.laneBatchPending || !draftBatchIsActive()) return;
    draftState.laneBatchPending = true;
    draftState.laneBatchError = '';
    renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/batches/${encodeURIComponent(draftState.laneBatch.id)}/cancel`, {method: 'POST'});
        const batch = await response.json();
        if (!response.ok) throw new Error(batch?.detail?.code || 'batch_cancel_failed');
        if (draftBatchOperationIsCurrent(draft)) await applyDraftBatch(batch, draft);
    } catch (_) {
        if (draftBatchOperationIsCurrent(draft)) draftState.laneBatchError = '停止请求未送达；批次状态保持不变。';
    } finally {
        if (draftBatchOperationIsCurrent(draft)) {
            draftState.laneBatchPending = false;
            renderLaneWorkspace();
        }
    }
}

function renderDraftBatchProgress() {
    const batch = draftState.laneBatch;
    if (!batch) return null;
    const section = document.createElement('section'); section.className = 'authoring-batch-progress harness-batch-progress'; section.dataset.ui = 'draft-batch-progress';
    const head = document.createElement('div'); head.className = 'authoring-batch-progress-head';
    const heading = document.createElement('h4'); heading.textContent = `批次 ${batch.id.slice(0, 8)}`;
    const status = document.createElement('span'); status.className = `authoring-batch-status is-${batch.status}`; status.textContent = DRAFT_BATCH_STATUS_LABELS[batch.status] || batch.status;
    head.append(heading, status);
    if (!TERMINAL_DRAFT_BATCH_STATES.has(batch.status)) {
        const cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'destructive'; cancel.textContent = '停止批次'; cancel.disabled = draftState.laneBatchPending; cancel.addEventListener('click', () => cancelDraftBatch()); head.appendChild(cancel);
    }
    section.appendChild(head);
    const wrap = document.createElement('div'); wrap.className = 'authoring-batch-table-wrap';
    const table = document.createElement('table');
    const tableHead = document.createElement('thead'); const headRow = document.createElement('tr');
    ['Harness / Model', '轮次', '状态'].forEach(label => { const cell = document.createElement('th'); cell.textContent = label; headRow.appendChild(cell); });
    tableHead.appendChild(headRow); table.appendChild(tableHead);
    const body = document.createElement('tbody');
    batch.targets.forEach(target => {
        const adapter = draftState.laneAdapters.find(item => item.id === target.adapter_id);
        const row = document.createElement('tr'); row.dataset.status = target.status;
        const adapterCell = document.createElement('td'); adapterCell.textContent = adapter?.display_name || target.adapter_id;
        const roundCell = document.createElement('td'); roundCell.textContent = `${target.current_round}/${target.total_rounds}`;
        const statusCell = document.createElement('td'); statusCell.textContent = `${DRAFT_BATCH_STATUS_LABELS[target.status] || target.status}${target.error_code ? ` · ${target.error_code}` : ''}`;
        row.append(adapterCell, roundCell, statusCell); body.appendChild(row);
    });
    table.appendChild(body); wrap.appendChild(table); section.appendChild(wrap);
    return section;
}

function renderHarnessBatchBuilder(draft) {
    const selected = draftBatchSelectedAdapters();
    const effectiveRound = draftState.laneBatchThroughRound ?? draft.rounds.length;
    const busy = draftState.laneBatchPending || draftBatchIsActive() || Boolean(draftState.laneAdapterCheckingId);
    const section = document.createElement('section'); section.className = 'harness-batch-builder'; section.dataset.ui = 'harness-batch-builder';
    const heading = document.createElement('div'); heading.className = 'harness-batch-heading';
    const copy = document.createElement('div');
    const title = document.createElement('h2'); title.textContent = '批量 Harness 构建';
    const note = document.createElement('p'); note.textContent = '选择多个 Harness（每个 Harness 指定一个 Model），同时从各自缺失的轮次继续构建。';
    copy.append(title, note);
    const headingActions = document.createElement('div'); headingActions.className = 'harness-batch-heading-actions';
    const concurrency = document.createElement('span'); concurrency.className = 'authoring-batch-status'; concurrency.textContent = selected.length ? `并发 ${selected.length}` : '请选择 Harness';
    const refresh = document.createElement('button'); refresh.type = 'button'; refresh.dataset.ui = 'refresh-draft-batch-adapters'; refresh.textContent = draftState.laneAdapterCheckingId === '__all__' ? '正在检测…' : '刷新 Harness 状态'; refresh.disabled = busy; refresh.addEventListener('click', () => refreshDraftBatchAdapters(draft));
    headingActions.append(concurrency, refresh); heading.append(copy, headingActions); section.appendChild(heading);

    const groups = draftBatchHarnessGroups();
    const pickerPanel = document.createElement('div'); pickerPanel.className = 'harness-batch-picker';
    const pickerLabel = document.createElement('label');
    const pickerCaption = document.createElement('span'); pickerCaption.className = 'field-caption'; pickerCaption.textContent = 'Harness / Model';
    const picker = document.createElement('select'); picker.dataset.ui = 'draft-batch-adapter-picker'; picker.setAttribute('aria-label', 'Harness / Model'); picker.disabled = busy;
    const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = '请选择 Harness / Model'; picker.appendChild(placeholder);
    groups.forEach(group => {
        const optionGroup = document.createElement('optgroup'); optionGroup.label = group.label;
        group.adapters.forEach(adapter => {
            const configuration = laneAdapterConfiguration(adapter);
            const option = document.createElement('option'); option.value = adapter.id; option.dataset.harness = group.id;
            const reason = laneAdapterIsolationGap(adapter) || laneAdapterUnavailableReason(adapter);
            const status = adapter.eligible ? '' : !laneAdapterChecked(adapter) ? ' · 选择后检测' : ` · 不可用${reason ? `：${reason}` : ''}`;
            const existing = draftState.laneSet?.lanes?.some(lane => lane.adapter.id === adapter.id) ? ' · 已有 Build' : '';
            option.textContent = `${configuration.harnessLabel} / ${configuration.modelLabel}${status}${existing}`;
            optionGroup.appendChild(option);
        });
        picker.appendChild(optionGroup);
    });
    if (draftState.laneAdapters.some(adapter => adapter.id === draftState.laneBatchPickerAdapterId)) picker.value = draftState.laneBatchPickerAdapterId;
    else draftState.laneBatchPickerAdapterId = '';
    picker.addEventListener('change', () => {
        draftState.laneBatchPickerAdapterId = picker.value;
        renderLaneWorkspace();
        queueMicrotask(() => document.querySelector('[data-ui="draft-batch-adapter-picker"]')?.focus());
    });
    pickerLabel.append(pickerCaption, picker);

    const picked = draftState.laneAdapters.find(adapter => adapter.id === draftState.laneBatchPickerAdapterId) || null;
    const pickedConfiguration = picked ? laneAdapterConfiguration(picked) : null;
    const pickedGroup = pickedConfiguration ? groups.find(group => group.id === pickedConfiguration.harnessId) : null;
    const selectedInGroup = pickedGroup?.adapters.find(adapter => draftState.laneBatchAdapterIds.includes(adapter.id)) || null;
    const candidateIds = pickedGroup
        ? [...draftState.laneBatchAdapterIds.filter(id => !pickedGroup.adapters.some(adapter => adapter.id === id)), picked.id]
        : draftState.laneBatchAdapterIds;
    const add = document.createElement('button'); add.type = 'button'; add.className = 'primary'; add.dataset.ui = 'add-draft-batch-harness';
    add.textContent = picked && !laneAdapterChecked(picked) ? '检测并添加' : selectedInGroup ? '更新 Model' : '添加 Harness';
    add.disabled = busy || !picked || selectedInGroup?.id === picked.id || (laneAdapterChecked(picked) && !picked.eligible) || !draftBatchHasCapacity(candidateIds);
    add.addEventListener('click', () => { if (picked) draftBatchAddPickedAdapter(picked.id); });
    pickerPanel.append(pickerLabel, add);
    if (picked) {
        const status = document.createElement('p'); status.className = picked.eligible ? 'harness-batch-picker-status' : 'lane-read-error';
        const reason = laneAdapterIsolationGap(picked) || laneAdapterUnavailableReason(picked);
        status.textContent = picked.eligible
            ? `${pickedConfiguration.harnessLabel} · ${pickedConfiguration.modelLabel} 可执行。`
            : !laneAdapterChecked(picked) ? '添加时会先检测该配置。' : `当前不可用${reason ? `：${reason}` : ''}`;
        pickerPanel.appendChild(status);
        const setupGuide = renderLaneAdapterSetupGuide(picked); if (setupGuide && !picked.eligible) pickerPanel.appendChild(setupGuide);
    }
    section.appendChild(pickerPanel);

    const selectedList = document.createElement('div'); selectedList.className = 'harness-batch-selected'; selectedList.dataset.ui = 'draft-batch-selected-list';
    if (selected.length) {
        const selectedTitle = document.createElement('p'); selectedTitle.textContent = `已选择 ${selected.length} 个 Harness`; selectedList.appendChild(selectedTitle);
        selected.forEach(adapter => {
            const configuration = laneAdapterConfiguration(adapter);
            const row = document.createElement('div'); row.className = 'harness-batch-selected-row'; row.dataset.ui = 'draft-batch-selected-harness'; row.dataset.harness = configuration.harnessId;
            const identity = document.createElement('span'); identity.textContent = `${configuration.harnessLabel} · ${configuration.modelLabel}`;
            const remove = document.createElement('button'); remove.type = 'button'; remove.dataset.ui = 'remove-draft-batch-harness'; remove.textContent = '移除'; remove.disabled = busy;
            remove.setAttribute('aria-label', `移除 ${configuration.harnessLabel}`);
            remove.addEventListener('click', () => draftBatchSetHarnessSelection(groups.find(group => group.id === configuration.harnessId), false));
            row.append(identity, remove); selectedList.appendChild(row);
        });
    }
    section.appendChild(selectedList);

    const launch = document.createElement('div'); launch.className = 'authoring-batch-launch-row harness-batch-launch';
    const roundLabel = document.createElement('label');
    const roundCaption = document.createElement('span'); roundCaption.className = 'field-caption'; roundCaption.textContent = '运行至轮次（留空 = 全部）';
    const roundInput = document.createElement('input'); roundInput.type = 'number'; roundInput.min = '1'; roundInput.max = String(draft.rounds.length); roundInput.step = '1'; roundInput.placeholder = `全部 ${draft.rounds.length} 轮`; roundInput.dataset.ui = 'draft-batch-through-round';
    if (draftState.laneBatchThroughRound !== null) roundInput.value = String(draftState.laneBatchThroughRound);
    roundLabel.append(roundCaption, roundInput);
    const start = document.createElement('button'); start.type = 'button'; start.className = 'primary'; start.dataset.ui = 'start-draft-batch';
    const updateStart = () => {
        const value = roundInput.value.trim();
        const parsed = value ? Number(value) : null;
        const valid = parsed === null || (Number.isInteger(parsed) && parsed >= 1 && parsed <= draft.rounds.length);
        draftState.laneBatchThroughRound = valid ? parsed : draftState.laneBatchThroughRound;
        const rounds = valid ? (parsed ?? draft.rounds.length) : effectiveRound;
        start.textContent = draftState.laneBatchPending ? '正在创建批次…' : `批量构建（${selected.length} Harness × ${rounds} 轮）`;
        start.disabled = busy || !selected.length || !valid || !draftBatchHasCapacity() || !laneScoringIsComplete(draft);
    };
    roundInput.disabled = busy;
    roundInput.addEventListener('input', updateStart);
    start.addEventListener('click', () => startDraftBatch(draft));
    updateStart();
    launch.append(roundLabel, start); section.appendChild(launch);
    const message = document.createElement('p'); message.className = draftState.laneBatchError ? 'draft-error' : 'harness-batch-message'; message.setAttribute('aria-live', 'polite');
    message.textContent = draftState.laneBatchError || (selected.length ? `将同时运行 ${selected.length} 个 Harness；已完成的轮次会自动跳过。` : '可选择 1–10 个 Harness；轮次默认跑完整任务。');
    section.appendChild(message);
    const progress = renderDraftBatchProgress(); if (progress) section.appendChild(progress);
    return section;
}

function renderLaneAdapterChoice(eligible, blocked) {
    const chosen = draftState.laneSelection[0] || '';
    const adapter = chosen ? draftState.laneAdapters.find(item => item.id === chosen) : null;
    const configuration = adapter ? laneAdapterConfiguration(adapter) : null;
    const card = document.createElement('section'); card.className = 'lane-adapter-choice';
    const caption = document.createElement('strong'); caption.className = 'lane-config-title'; caption.textContent = '\u6784\u5efa\u914d\u7f6e'; card.appendChild(caption);
    const harnessLabel = document.createElement('label'); harnessLabel.className = 'lane-config-field'; harnessLabel.textContent = 'Harness';
    const harnessSelect = document.createElement('select'); harnessSelect.id = 'lane-harness-select-1'; harnessSelect.dataset.ui = 'lane-harness-select-1';
    const harnessPlaceholder = document.createElement('option'); harnessPlaceholder.value = ''; harnessPlaceholder.textContent = '\u8bf7\u9009\u62e9 Harness'; harnessSelect.appendChild(harnessPlaceholder);
    const harnesses = new Map();
    [...eligible, ...blocked].forEach(item => {
        const itemConfiguration = laneAdapterConfiguration(item);
        if (!harnesses.has(itemConfiguration.harnessId)) harnesses.set(itemConfiguration.harnessId, {label: itemConfiguration.harnessLabel, selectable: false});
        if (laneAdapterSelectable(item)) harnesses.get(itemConfiguration.harnessId).selectable = true;
    });
    harnesses.forEach((entry, harnessId) => {
        const option = document.createElement('option'); option.value = harnessId; option.textContent = entry.selectable ? entry.label : `${entry.label}\uff08\u9700\u914d\u7f6e\uff09`; harnessSelect.appendChild(option);
    });
    harnessSelect.value = configuration?.harnessId || '';
    harnessSelect.addEventListener('change', () => {
        const matches = [...eligible, ...blocked].filter(item => laneAdapterConfiguration(item).harnessId === harnessSelect.value);
        const first = matches.find(laneAdapterSelectable) || matches[0];
        selectLaneAdapter(first?.id || '', '[data-ui="lane-harness-select-1"]');
    });
    harnessLabel.appendChild(harnessSelect); card.appendChild(harnessLabel);
    const modelLabel = document.createElement('label'); modelLabel.className = 'lane-config-field'; modelLabel.textContent = 'Model';
    const select = document.createElement('select'); select.id = 'lane-adapter-select-1'; select.dataset.ui = 'lane-adapter-select-1';
    const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = '\u8bf7\u9009\u62e9 Model'; select.appendChild(placeholder);
    const selectedHarness = configuration?.harnessId || '';
    const visibleEligible = selectedHarness ? eligible.filter(item => laneAdapterConfiguration(item).harnessId === selectedHarness) : eligible;
    const visibleUnchecked = blocked.filter(item => !laneAdapterChecked(item) && (!selectedHarness || laneAdapterConfiguration(item).harnessId === selectedHarness));
    const visibleBlocked = blocked.filter(item => laneAdapterChecked(item) && (!selectedHarness || laneAdapterConfiguration(item).harnessId === selectedHarness));
    const available = laneAdapterOptionGroup('\u53ef\u7528', visibleEligible, (option, item) => {
        option.textContent = laneAdapterConfiguration(item).modelLabel;
    });
    if (available) select.appendChild(available);
    const unchecked = laneAdapterOptionGroup('\u9009\u62e9\u540e\u68c0\u6d4b', visibleUnchecked, (option, item) => {
        option.textContent = laneAdapterConfiguration(item).modelLabel;
    });
    if (unchecked) select.appendChild(unchecked);
    const unavailable = laneAdapterOptionGroup('\u4e0d\u53ef\u7528', visibleBlocked, (option, item) => {
        const gap = laneAdapterIsolationGap(item);
        option.textContent = `${laneAdapterConfiguration(item).modelLabel} \u00b7 ${laneAdapterIdentity(item)}${gap ? ` \u00b7 ${gap}` : ''}`;
        option.disabled = true;
    });
    if (unavailable) select.appendChild(unavailable);
    select.value = chosen;
    const hint = document.createElement('span'); hint.className = 'lane-adapter-detail'; hint.id = 'lane-adapter-hint-1';
    hint.textContent = '\u9009\u62e9 Harness \u540e\u6307\u5b9a\u6a21\u578b\u3002\u9996\u4e2a Build \u521b\u5efa\u540e\uff0c\u53ef\u518d\u65b0\u5efa\u5176\u4ed6 Harness Build\u3002';
    select.setAttribute('aria-describedby', adapter ? `adapter-reason-${adapter.id}` : hint.id);
    select.addEventListener('change', () => {
        selectLaneAdapter(select.value, '[data-ui="lane-adapter-select-1"]');
    });
    modelLabel.appendChild(select); card.append(modelLabel, hint);
    if (adapter) card.appendChild(renderLaneAdapterDetail(adapter));
    const setupGuide = renderLaneAdapterSetupGuide(adapter); if (setupGuide) card.appendChild(setupGuide);
    return card;
}

// The disabled options explain themselves only once the dropdown is open, so the same reasons stay
// readable as plain text next to it. The list now sits inside a closed disclosure so ~13 rows stop
// separating the two selects from the primary action; nothing is removed from the DOM, and the same
// identity and isolation-gap text keeps reaching visible page text through the select's
// `\u4e0d\u53ef\u7528` optgroup, whose disabled options Chromium still includes in innerText.
function renderLaneBlockedAdapters(blocked) {
    const list = document.createElement('ul'); list.className = 'lane-adapter-blocked'; list.dataset.ui = 'adapter-blocked-list';
    blocked.forEach(adapter => {
        const item = document.createElement('li'); item.textContent = `${adapter.display_name} \u00b7 ${laneAdapterIdentity(adapter)}`;
        const gap = laneAdapterIsolationGap(adapter);
        if (gap) { const safety = document.createElement('span'); safety.textContent = gap; item.appendChild(safety); }
        const trust = laneAdapterTrustNotice(adapter); if (trust) item.appendChild(trust);
        list.appendChild(item);
    });
    // Never `open`: two matrix rows click the first summary and then require exactly one open details.
    const disclosure = document.createElement('details'); disclosure.className = 'lane-adapter-blocked-disclosure'; disclosure.dataset.ui = 'adapter-blocked-disclosure';
    const reveal = document.createElement('summary'); reveal.textContent = `\u4e0d\u53ef\u9009\u9002\u914d\u5668\uff08${blocked.length}\uff09`;
    disclosure.append(reveal, list); return disclosure;
}


function renderNewHarnessBuildCreator(draft) {
    const existing = new Set(draftState.laneSet.lanes.map(lane => lane.adapter.id));
    const candidates = draftState.laneAdapters.filter(adapter => !existing.has(adapter.id));
    const selectable = candidates.filter(laneAdapterSelectable);
    const selected = candidates.find(adapter => adapter.id === draftState.laneNewBuildAdapterId) || null;
    const selectedConfiguration = selected ? laneAdapterConfiguration(selected) : null;
    const creator = document.createElement('section'); creator.className = 'new-harness-build'; creator.dataset.ui = 'new-harness-build';
    const heading = document.createElement('h3'); heading.textContent = `新建 Harness Build ${draftState.laneSet.lanes.length + 1}`;
    const note = document.createElement('p'); note.textContent = '新 Build 会使用独立 Workspace、Attempt 与 Checkpoint，并从第 1 轮开始；已有 Build 不会被修改。';
    creator.append(heading, note);

    const harnessLabel = document.createElement('label'); harnessLabel.className = 'lane-config-field'; harnessLabel.textContent = 'Harness';
    const harnessSelect = document.createElement('select'); harnessSelect.dataset.ui = 'new-build-harness-select'; harnessSelect.disabled = Boolean(draftState.laneAdapterCheckingId);
    const harnessPlaceholder = document.createElement('option'); harnessPlaceholder.value = ''; harnessPlaceholder.textContent = '请选择 Harness'; harnessSelect.appendChild(harnessPlaceholder);
    const harnesses = new Map();
    candidates.forEach(adapter => {
        const configuration = laneAdapterConfiguration(adapter);
        if (!harnesses.has(configuration.harnessId)) harnesses.set(configuration.harnessId, {label: configuration.harnessLabel, adapters: []});
        harnesses.get(configuration.harnessId).adapters.push(adapter);
    });
    harnesses.forEach((group, id) => {
        const option = document.createElement('option'); const canSelect = group.adapters.some(laneAdapterSelectable);
        const reason = laneAdapterUnavailableReason(group.adapters[0]);
        option.value = id;
        option.textContent = canSelect ? group.label : `${group.label}（不可用：${reason || '当前不可执行'}）`;
        harnessSelect.appendChild(option);
    });
    harnessSelect.value = selectedConfiguration?.harnessId || '';
    harnessSelect.addEventListener('change', () => {
        const matches = candidates.filter(adapter => laneAdapterConfiguration(adapter).harnessId === harnessSelect.value);
        const first = matches.find(laneAdapterSelectable) || matches[0];
        draftState.laneNewBuildAdapterId = first?.id || '';
        if (first && !laneAdapterChecked(first)) probeLaneAdapter(first.id, '[data-ui="new-build-harness-select"]');
        else { renderLaneWorkspace(); document.querySelector('[data-ui="new-build-harness-select"]')?.focus(); }
    });
    harnessLabel.appendChild(harnessSelect);

    const modelLabel = document.createElement('label'); modelLabel.className = 'lane-config-field'; modelLabel.textContent = 'Model';
    const modelSelect = document.createElement('select'); modelSelect.dataset.ui = 'new-build-model-select'; modelSelect.disabled = Boolean(draftState.laneAdapterCheckingId) || !selectedConfiguration?.harnessId;
    const modelPlaceholder = document.createElement('option'); modelPlaceholder.value = ''; modelPlaceholder.textContent = '请选择 Model'; modelSelect.appendChild(modelPlaceholder);
    candidates.filter(adapter => !selectedConfiguration?.harnessId || laneAdapterConfiguration(adapter).harnessId === selectedConfiguration.harnessId).forEach(adapter => {
        const option = document.createElement('option'); const reason = laneAdapterUnavailableReason(adapter);
        option.value = adapter.id;
        option.textContent = adapter.eligible || !laneAdapterChecked(adapter)
            ? `${laneAdapterConfiguration(adapter).modelLabel}${laneAdapterChecked(adapter) ? '' : '（选择后检测）'}`
            : `${laneAdapterConfiguration(adapter).modelLabel}（不可用：${reason || '当前不可执行'}）`;
        modelSelect.appendChild(option);
    });
    modelSelect.value = selected?.id || '';
    modelSelect.addEventListener('change', () => {
        draftState.laneNewBuildAdapterId = modelSelect.value;
        const adapter = candidates.find(item => item.id === modelSelect.value);
        if (adapter && !laneAdapterChecked(adapter)) probeLaneAdapter(adapter.id, '[data-ui="new-build-model-select"]');
        else renderLaneWorkspace();
    });
    modelLabel.appendChild(modelSelect);
    creator.append(harnessLabel, modelLabel);
    const setupGuide = renderLaneAdapterSetupGuide(selected); if (setupGuide) creator.appendChild(setupGuide);

    if (!selectable.length) { const empty = document.createElement('p'); empty.className = 'lane-read-error'; empty.textContent = candidates.length ? '其他 Harness 当前不可执行，请根据下拉框提示完成登录或配置。' : '当前没有其他 Harness / Model。'; creator.appendChild(empty); }
    const actions = document.createElement('div'); actions.className = 'new-harness-build-actions';
    const cancel = document.createElement('button'); cancel.type = 'button'; cancel.textContent = '取消'; cancel.disabled = draftState.lanePending; cancel.addEventListener('click', () => { draftState.laneNewBuildOpen = false; draftState.laneNewBuildAdapterId = ''; renderLaneWorkspace(); });
    const recheck = document.createElement('button'); recheck.type = 'button'; recheck.textContent = draftState.laneAdapterCheckingId ? '正在检测…' : '重新检测当前选择'; recheck.disabled = draftState.lanePending || Boolean(draftState.laneAdapterCheckingId) || !selected; recheck.addEventListener('click', () => probeLaneAdapter(selected.id));
    const create = document.createElement('button'); create.type = 'button'; create.className = 'primary'; create.dataset.ui = 'create-harness-build'; create.textContent = draftState.lanePending ? '正在创建…' : '创建 Harness Build'; create.disabled = draftState.lanePending || draftBatchIsActive() || Boolean(draftState.laneAdapterCheckingId) || !selected?.eligible; create.addEventListener('click', () => createHarnessBuild(draft));
    actions.append(cancel, recheck, create); creator.appendChild(actions);
    return creator;
}


function renderHarnessBuildControls(draft) {
    const controls = document.createElement('section'); controls.className = 'harness-build-controls'; controls.dataset.ui = 'harness-build-controls';
    const currentCount = draftState.laneSet?.lanes?.length || 0;
    if (currentCount < MAX_HARNESS_BUILDS_PER_LANE_SET && !draftState.laneNewBuildOpen) {
        const add = document.createElement('button'); add.type = 'button'; add.className = 'primary'; add.dataset.ui = 'new-harness-build-button'; add.textContent = '新建 Harness Build'; add.disabled = draftState.lanePending || draftBatchIsActive();
        add.addEventListener('click', () => { draftState.laneNewBuildOpen = true; draftState.laneNewBuildAdapterId = ''; renderLaneWorkspace(); });
        controls.appendChild(add);
    } else if (draftState.laneNewBuildOpen) controls.appendChild(renderNewHarnessBuildCreator(draft));
    return controls;
}


function renderHarnessBuildWorkspace(draft) {
    const section = document.createElement('section'); section.className = 'harness-build-workspace';
    const header = document.createElement('div'); header.className = 'harness-build-list-header';
    const count = harnessBuildEntries().length;
    const heading = document.createElement('h2'); heading.textContent = `Harness Builds（${count}）`;
    const summary = document.createElement('p'); summary.textContent = '每一项都是一套可独立访问、独立逐轮构建的记录。';
    header.append(heading, summary);
    const list = renderExecutionLanes(draft); list.classList.add('harness-build-list'); list.dataset.ui = 'harness-build-list';
    if (!count) {
        const empty = document.createElement('p'); empty.className = 'lane-read-error'; empty.dataset.ui = 'harness-build-empty'; empty.textContent = '尚无 Harness Build；请从右侧选择 Harness 开始构建。'; list.appendChild(empty);
    }
    if (draftState.laneHistoryReadError) { const warning = document.createElement('p'); warning.className = 'lane-read-error'; warning.textContent = '无法读取部分历史 Harness Build；当前 Build 未受影响。'; list.appendChild(warning); }
    section.append(header, list);
    return section;
}


function taskPackageState() {
    if (!draftState.taskPackage) draftState.taskPackage = {pending: false, result: null, status: '', error: ''};
    return draftState.taskPackage;
}

async function exportCompleteTaskPackage() {
    const draft = draftState.active; const state = taskPackageState();
    if (!draft?.id || state.pending) return;
    const operation = captureWorkspaceOperation(); state.pending = true; state.error = ''; state.status = '\u6b63\u5728\u6821\u9a8c\u5168\u90e8 Harness Build\u3001Checkpoint\u3001\u5bf9\u8bdd\u548c\u8bc4\u5206\u8bb0\u5f55\u2026'; renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/task-package/export`, {method: 'POST'});
        const payload = await response.json();
        if (!response.ok) throw new Error(payload?.detail?.code || '\u5bfc\u51fa\u5931\u8d25');
        if (!workspaceOperationIsCurrent(operation)) return;
        state.result = payload; state.status = `\u6574\u5957\u4efb\u52a1\u5305\u5df2\u751f\u6210\uff1a${payload.build_count} \u4e2a Build\uff0c${payload.checkpoint_count} \u4e2a Checkpoint\u3002`;
    } catch (error) { if (workspaceOperationIsCurrent(operation)) state.error = `\u6574\u5957\u4efb\u52a1\u5305\u5bfc\u51fa\u5931\u8d25\uff1a${error.message}`; }
    finally { state.pending = false; if (workspaceOperationIsCurrent(operation)) renderLaneWorkspace(); }
}

function renderTaskPackageWorkspace(draft) {
    const state = taskPackageState(); const result = state.result;
    const section = document.createElement('section'); section.className = 'authoring-export-workspace task-package-workspace'; section.dataset.ui = 'task-package-workspace';
    exportText(section, 'h2', '\u6574\u5957\u4efb\u52a1\u5305');
    exportText(section, 'p', '\u5305\u542b\u4efb\u52a1\u548c\u8bc4\u5206\u70b9\u3001Assets\u3001\u5168\u90e8\u5386\u53f2 Harness Builds\u3001\u6a21\u578b\u914d\u7f6e\u3001Token\u3001\u9010 Attempt \u5bf9\u8bdd/Logs\u3001Checkpoint \u548c\u4eba\u5de5\u8bc4\u5206\u3002\u5bfc\u5165\u65f6\u4f1a\u521b\u5efa\u65b0\u4efb\u52a1\uff0c\u4e0d\u8986\u76d6\u5df2\u6709\u6570\u636e\u3002');
    const live = exportText(section, 'p', state.error || state.status, 'export-operation-status'); live.setAttribute('role', state.error ? 'alert' : 'status');
    const build = document.createElement('button'); build.type = 'button'; build.className = 'primary'; build.dataset.ui = 'task-package-export'; build.disabled = state.pending; build.textContent = state.pending ? '\u6b63\u5728\u751f\u6210\u2026' : '\u5bfc\u51fa\u6574\u5957\u4efb\u52a1\u5305\uff08\u6587\u4ef6\u5939 + ZIP\uff09'; build.addEventListener('click', exportCompleteTaskPackage); section.appendChild(build);
    if (result) {
        const card = document.createElement('div'); card.className = 'export-card task-package-result'; card.dataset.ui = 'task-package-result';
        exportText(card, 'p', `\u6587\u4ef6\u5939\uff1a${result.folder_path}`, 'task-package-folder');
        exportText(card, 'p', `manifest SHA-256\uff1a${result.manifest_sha256}`, 'task-package-manifest');
        exportText(card, 'p', `${result.file_count} \u4e2a\u6587\u4ef6 \u00b7 ${result.total_bytes} bytes \u00b7 ZIP ${result.zip_size_bytes} bytes`, 'task-package-size');
        const download = document.createElement('a'); download.className = 'primary export-download'; download.dataset.ui = 'task-package-download'; download.href = `${API}/api/drafts/${encodeURIComponent(draft.id)}/task-package/${encodeURIComponent(result.package_id)}/download`; download.download = result.zip_name || ''; download.textContent = '\u4e0b\u8f7d\u6574\u5957\u4efb\u52a1\u5305 ZIP'; card.appendChild(download); section.appendChild(card);
    }
    return section;
}


function renderLaneWorkspace() {
    const workspace = document.getElementById('draft-workspace'); const draft = draftState.active;
    if (!draft || !draftState.laneMode || draftState.authoringStage !== 'build') return;
    // Rebuilding the workspace destroys the export control the author is standing on. The control is often
    // disabled while its operation runs, so the intent is remembered until the control can hold focus again.
    const exporting = draftState.authoringExport; const active = document.activeElement?.dataset?.ui || '';
    if (exporting && active.startsWith('export-')) exporting.focusControl = active;
    if (exporting?.focusControl) queueMicrotask(() => {
        const restored = document.querySelector(`[data-ui="${exporting.focusControl}"]`);
        if (restored && !restored.disabled && document.activeElement === document.body) { restored.focus(); exporting.focusControl = ''; }
    });
    workspace.className = 'draft-workspace lane-workspace'; workspace.replaceChildren();
    const breadcrumb = document.createElement('p'); breadcrumb.className = 'lane-breadcrumb'; breadcrumb.textContent = `\u8fd0\u884c\u5bf9\u6bd4 Lane \u00b7 ${draft.title}`;
    const status = document.createElement('p'); status.className = 'lane-status'; status.setAttribute('aria-live', 'polite'); status.textContent = draftState.laneStatus;
    const header = document.createElement('header'); header.className = 'lane-header'; header.append(breadcrumb, status); workspace.appendChild(header);
    const body = document.createElement('div'); body.className = 'lane-workspace-body';
    if (laneSetIsComplete(draftState.laneSet, draftState.laneBinding, draft)) {
        const provenance = document.createElement('aside'); provenance.className = 'lane-summary';
        const provenanceTitle = document.createElement('h3'); provenanceTitle.textContent = '\u51bb\u7ed3\u6765\u6e90';
        const provenanceText = document.createElement('p'); provenanceText.textContent = `${draftState.laneSet.frozen_snapshot.title} r${draftState.laneSet.draft_revision} \u00b7 ${draftState.laneSet.lanes.length} Lane`;
        provenance.append(provenanceTitle, provenanceText);
        // Once the workspace can export, this summary becomes export-safe: namespaces are replaced by
        // immutable public identifiers so no private lane state can travel with an author-kit review.
        const exportSafe = exportWorkspaceIsCapable(draft);
        if (exportSafe) provenance.dataset.ui = 'export-safe-provenance';
        draftState.laneSet.lanes.forEach(lane => {
            const details = document.createElement('details'); const label = document.createElement('summary');
            label.textContent = `${lane.label} \u00b7 ${lane.adapter.display_name || lane.adapter.id} \u00b7 ${lane.adapter.id} \u00b7 ${lane.adapter.version || '\u7248\u672c\u672a\u77e5'} \u00b7 ${exportSafe ? '\u4e0d\u53ef\u53d8\u516c\u5f00\u6807\u8bc6' : '\u547d\u540d\u7a7a\u95f4'}`;
            details.appendChild(label);
            const entries = exportSafe
                ? ((draftState.laneExecution?.lanes || []).find(item => item.lane_id === lane.id)?.checkpoints || []).map(checkpoint => `cp${checkpoint.round_position}: ${shortHash(checkpoint.id)} \u00b7 ${shortHash(checkpoint.artifact_sha256 || '')}`)
                : ['workspace', 'state', 'log', 'checkpoint'].map(kind => `${kind}: ${lane.namespaces[kind]}`);
            entries.forEach(entry => { const item = document.createElement('p'); item.textContent = entry; details.appendChild(item); });
            provenance.appendChild(details);
        });
        body.append(renderLaneScoringContext(draft), renderHarnessBuildWorkspace(draft), renderHarnessBatchBuilder(draft), renderAuthoringExportWorkspace(draft), renderTaskPackageWorkspace(draft), provenance); workspace.appendChild(body);
        return;
    }
    body.append(renderLaneScoringContext(draft), renderHarnessBuildWorkspace(draft), renderHarnessBatchBuilder(draft));
    workspace.appendChild(body);
}

async function loadLaneExecution(draft = draftState.active, sequence = draftState.laneSequence) {
    if (!draft || !draftState.laneSet || !laneOperationIsCurrent(sequence, draft)) return;
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}/execution`);
        if (!response.ok) throw new Error('execution projection failed');
        const projection = await response.json();
        if (!laneOperationIsCurrent(sequence, draft) || !executionProjectionIsCurrent(projection, draft)) return;
        const focusedLane = document.activeElement?.closest?.('[data-ui="execution-lane"]')?.dataset.lane;
        const previous = draftState.laneExecution;
        const terminalFocusLane = focusedLane && previous?.lanes?.some(lane => lane.lane_id === focusedLane && ['starting', 'running', 'publishing', 'cancelling'].includes(lane.status))
            && projection.lanes?.some(lane => lane.lane_id === focusedLane && !['starting', 'running', 'publishing', 'cancelling'].includes(lane.status)) ? focusedLane : null;
        draftState.laneExecution = projection;
        draftState.laneEventGeneration = Math.max(draftState.laneEventGeneration || 0, ...projection.lanes.map(lane => lane.state_generation || 0));
        draftState.laneReadError = false;
        renderLaneWorkspace();
        if (terminalFocusLane) {
            const status = [...document.querySelectorAll('[data-ui="execution-lane"]')]
                .find(card => card.dataset.lane === terminalFocusLane)?.querySelector('[data-ui="lane-status"]');
            if (status) { status.tabIndex = -1; status.focus(); }
        }
        subscribeLaneExecution(draft, projection);
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) { draftState.laneReadError = true; draftState.laneStatus = '\u65e0\u6cd5\u8bfb\u53d6 Lane \u6267\u884c\u72b6\u6001\u3002\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u5237\u65b0\u3002'; renderLaneWorkspace(); }
    }
}

function subscribeLaneExecution(draft, projection) {
    stopLaneExecutionUpdates();
    if (!executionProjectionIsCurrent(projection, draft) || !projection?.lanes?.some(lane => ['starting', 'running', 'publishing'].includes(lane.status))) return;
    const sequence = draftState.laneSequence;
    draftState.lanePollTimer = setTimeout(() => {
        draftState.lanePollTimer = null;
        if (laneOperationIsCurrent(sequence, draft)) loadLaneExecution(draft, sequence);
    }, 1000);
    const source = new EventSource(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(projection.lane_set_id)}/execution/events?after_event_sequence=0`);
    draftState.laneEventSource = source;
    source.onmessage = event => {
        try {
            const payload = JSON.parse(event.data);
            if (payload.draft_id !== draft.id || payload.draft_revision !== draft.revision || payload.lane_set_id !== draftState.laneSet?.id || !laneOperationIsCurrent(draftState.laneSequence, draft) || !Number.isInteger(payload.state_generation) || payload.state_generation <= (draftState.laneEventGeneration || 0)) return;
            draftState.laneEventGeneration = payload.state_generation;
            stopLaneExecutionUpdates(); loadLaneExecution(draft, sequence);
        } catch (_) { return; }
    };
    source.onerror = () => {
        source.close();
        if (draftState.laneEventSource === source) draftState.laneEventSource = null;
    };
}

function stopLaneExecutionUpdates() {
    if (draftState.lanePollTimer !== null) clearTimeout(draftState.lanePollTimer);
    draftState.lanePollTimer = null;
    if (draftState.laneEventSource) draftState.laneEventSource.close();
    draftState.laneEventSource = null;
}

async function openLaneWorkspace(draft, lane, button) {
    const label = '\u6253\u5f00 Workspace';
    button.disabled = true;
    button.textContent = '\u6b63\u5728\u6253\u5f00\u2026';
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}/lanes/${encodeURIComponent(lane.id)}/workspace/open`, {method: 'POST'});
        if (!response.ok) throw new Error('workspace open failed');
        button.textContent = '\u5df2\u6253\u5f00 Workspace';
    } catch (_) {
        button.textContent = 'Workspace \u6253\u5f00\u5931\u8d25';
    } finally {
        setTimeout(() => {
            if (!button.isConnected) return;
            button.disabled = false;
            button.textContent = label;
        }, 1600);
    }
}

async function laneCommand(draft, lane, state, command) {
    const sequence = ++draftState.laneSequence;
    const attempt = state.attempts?.[0] || {id: state.active_attempt_id};
    const path = command === 'resume'
        ? `/lanes/${encodeURIComponent(lane.id)}/resume`
        : command === 'cancel'
        ? `/attempts/${encodeURIComponent(state.active_attempt_id || attempt.id)}/cancel`
        : `/attempts/${encodeURIComponent(attempt.id)}/retry`;
    setLanePending(lane.id, true); draftState.laneStatus = command === 'cancel' ? `\u6b63\u5728\u7ec8\u6b62\u7b2c ${state.next_round_position || 1} \u8f6e\u7684\u5b8c\u6574\u8fdb\u7a0b\u6811\u2026` : `\u6b63\u5728\u542f\u52a8\u7b2c ${state.next_round_position || 1} \u8f6e\u2026`; renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}${path}`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({expected_draft_revision: draft.revision, expected_state_generation: state.state_generation}),
        });
        if (!response.ok) throw new Error('lane command failed');
        await loadLaneExecution(draft, sequence);
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) draftState.laneStatus = '\u64cd\u4f5c\u672a\u5b8c\u6210\u3002\u73b0\u6709 Attempt \u548c Checkpoint \u4fdd\u6301\u4e0d\u53d8\uff1b\u8bf7\u5237\u65b0 Lane \u72b6\u6001\u540e\u91cd\u8bd5\u3002';
    } finally {
        if (laneOperationIsCurrent(sequence, draft)) { setLanePending(lane.id, false); renderLaneWorkspace(); }
    }
}

async function rebuildLaneRound(draft, lane, state, roundPosition, predecessor) {
    if (!lane?.adapter?.execution_eligible || draftState.lanePendingById[lane.id]) return;
    const sequence = ++draftState.laneSequence;
    setLanePending(lane.id, true);
    draftState.laneStatus = `\u6b63\u5728\u4ece${predecessor ? ` cp${predecessor.round_position}` : '\u521d\u59cb\u5de5\u4f5c\u533a'}\u91cd\u65b0\u6784\u5efa\u7b2c ${roundPosition} \u8f6e\u2026`;
    renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}/lanes/${encodeURIComponent(lane.id)}/rounds/${encodeURIComponent(roundPosition)}/rebuild`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                expected_draft_revision: draft.revision,
                expected_state_generation: state.state_generation,
                predecessor_checkpoint_id: predecessor?.id || null,
            }),
        });
        if (!response.ok) throw new Error('rebuild failed');
        if (!laneOperationIsCurrent(sequence, draft)) return;
        delete draftState.laneConversationAttemptById[lane.id];
        await loadLaneExecution(draft, sequence);
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) draftState.laneStatus = '\u91cd\u6784\u672a\u542f\u52a8\u3002\u8bf7\u5237\u65b0 Lane \u72b6\u6001\u786e\u8ba4\u5f53\u524d Checkpoint \u94fe\u540e\u91cd\u8bd5\u3002';
    } finally {
        if (laneOperationIsCurrent(sequence, draft)) { setLanePending(lane.id, false); renderLaneWorkspace(); }
    }
}

async function startLaneRound(draft, lane, state) {
    if (!lane?.adapter?.execution_eligible || !laneSetIsComplete(draftState.laneSet, draftState.laneBinding, draft)) return;
    const sequence = ++draftState.laneSequence;
    const payload = {expected_draft_revision: draft.revision, expected_state_generation: state.state_generation};
    setLanePending(lane.id, true);
    draftState.laneStatus = `\u6b63\u5728\u542f\u52a8\u7b2c ${state.next_round_position} \u8f6e\u2026`;
    renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}/lanes/${encodeURIComponent(lane.id)}/rounds/${encodeURIComponent(state.next_round_position)}/attempts`, {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
        });
        if (!laneOperationIsCurrent(sequence, draft) || !response.ok) return;
        draftState.laneStatus = `\u6b63\u5728\u542f\u52a8\u7b2c ${state.next_round_position} \u8f6e\u2026`;
        await loadLaneExecution(draft, sequence);
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) draftState.laneStatus = '\u65e0\u6cd5\u8bfb\u53d6 Lane \u6267\u884c\u72b6\u6001\u3002\u4e0d\u4f1a\u542f\u52a8\u6216\u8986\u76d6\u4efb\u4f55\u8f6e\u6b21\uff1b\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u5237\u65b0\u3002';
    } finally {
        if (laneOperationIsCurrent(sequence, draft)) {
            setLanePending(lane.id, false);
            renderLaneWorkspace();
        }
    }
}

async function createHarnessBuild(draft = draftState.active) {
    const adapter = draftState.laneAdapters.find(item => item.id === draftState.laneNewBuildAdapterId && item.eligible);
    if (!draft || !adapter || draftState.lanePending || !draftState.laneSet || draftState.laneSet.lanes.length >= MAX_HARNESS_BUILDS_PER_LANE_SET) return;
    const sequence = ++draftState.laneSequence; draftState.lanePending = true;
    draftState.laneStatus = `正在创建 Harness Build ${harnessBuildEntries().length + 1} 的独立工作区…`; renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets/${encodeURIComponent(draftState.laneSet.id)}/builds`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({base_revision: draft.revision, selection: {adapter_id: adapter.id, generation_parameters: {}}}),
        });
        if (!response.ok) throw new Error(response.status === 409 ? 'build conflict' : 'build creation failed');
        const laneSet = await response.json(); if (!laneOperationIsCurrent(sequence, draft)) return;
        const binding = responseLaneBinding(laneSet, draft);
        if (!laneSetIsComplete(laneSet, binding, draft)) throw new Error('incomplete build creation');
        draftState.laneSet = laneSet; draftState.laneBinding = binding;
        draftState.laneNewBuildOpen = false; draftState.laneNewBuildAdapterId = '';
        localStorage.setItem(laneStorageKey(draft), JSON.stringify(binding));
        await loadLaneExecution(draft, sequence);
        draftState.laneNeedsRefresh = false; draftState.laneStatus = '';
    } catch (_) {
        if (laneOperationIsCurrent(sequence, draft)) draftState.laneStatus = '无法创建新的 Harness Build；已有 Build 与 Checkpoint 未被修改。请刷新后重试。';
    } finally {
        if (laneOperationIsCurrent(sequence, draft)) { draftState.lanePending = false; renderLaneWorkspace(); }
    }
}


async function initializeLaneSet() {
    const draft = draftState.active; const selections = laneSelections();
    if (!draft || draftState.lanePending || draftState.laneAdapterCheckingId || selections.length !== 1 || !selections[0].eligible) return;
    const sequence = ++draftState.laneSequence; draftState.lanePending = true; draftState.laneStatus = `\u6b63\u5728\u4e3a ${selections.length} \u4e2a\u9002\u914d\u5668\u521b\u5efa\u72ec\u7acb\u5de5\u4f5c\u533a\u5e76\u8bb0\u5f55\u6765\u6e90\u2026`; renderLaneWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/lane-sets`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ base_revision: draft.revision, selections: selections.map(adapter => ({ adapter_id: adapter.id, generation_parameters: {} })) }),
        });
        if (!response.ok) throw new Error(response.status === 409 ? 'stale lane initialization' : 'lane initialization failed');
        const laneSet = await response.json(); if (!laneOperationIsCurrent(sequence, draft)) return;
        const binding = laneBindingForSelection(laneSet, draft, selections);
        if (!laneSetIsComplete(laneSet, binding, draft)) throw new Error('incomplete lane initialization');
        draftState.laneSet = laneSet; draftState.laneBinding = binding; localStorage.setItem(laneStorageKey(draft), JSON.stringify(binding)); await loadLaneExecution(draft, sequence); draftState.laneStatus = '';
        draftState.laneNeedsRefresh = false;
    } catch (error) {
        if (laneOperationIsCurrent(sequence, draft)) {
            draftState.laneSet = null;
            draftState.laneNeedsRefresh = true;
            draftState.laneStatus = error.message === 'stale lane initialization'
                ? '\u8bf7\u8fd4\u56de\u4efb\u52a1\u8349\u7a3f\u68c0\u67e5\u6700\u65b0\u4fee\u8ba2\u3002\u672a\u521b\u5efa\u4efb\u4f55 Lane\u3002'
                : '\u521d\u59cb\u5316\u5931\u8d25\uff0c\u672a\u521b\u5efa\u5b8c\u6574\u7684\u5bf9\u6bd4\u914d\u7f6e\u3002\u8bf7\u5237\u65b0\u72b6\u6001\u5e76\u91cd\u8bd5\u3002';
        }
    } finally {
        if (laneOperationIsCurrent(sequence, draft)) { draftState.lanePending = false; renderLaneWorkspace(); }
    }
}

async function loadDraftImportAdapters() {
    const draft = draftState.active;
    if (!draft || draftState.importLoadingAdapters) return;
    const operation = captureWorkspaceOperation();
    const sequence = ++draftState.importAdapterSequence;
    draftState.importLoadingAdapters = true;
    draftState.importStatus = '\u6b63\u5728\u68c0\u67e5\u53ef\u7528 Harness\u2026';
    renderDraftWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/adapters?revision=${encodeURIComponent(draft.revision)}`);
        if (!response.ok) throw new Error('adapter discovery failed');
        const discovery = await response.json();
        if (sequence !== draftState.importAdapterSequence || !workspaceIdentityIsCurrent(operation)) return;
        const adapters = (discovery.adapters || []).filter(adapter =>
            adapter.eligible && adapter.kind !== 'built_in' && adapter.capabilities?.filesystem !== false
        );
        draftState.importAdapters = adapters;
        const selected = adapters.find(adapter => adapter.id === draftState.importAdapterId);
        const codex = adapters.find(adapterIsCodex);
        draftState.importAdapterId = selected?.id || codex?.id || adapters[0]?.id || '';
        draftState.importStatus = adapters.length
            ? (codex ? '\u5df2\u9ed8\u8ba4\u9009\u4e2d Codex\u3002' : '\u672a\u627e\u5230\u53ef\u7528 Codex\uff0c\u8bf7\u624b\u52a8\u9009\u62e9 Harness\u3002')
            : '\u6ca1\u6709\u53ef\u7528\u4e8e\u6587\u6863\u5bfc\u5165\u7684 Harness\u3002';
    } catch (_) {
        if (sequence === draftState.importAdapterSequence && workspaceIdentityIsCurrent(operation)) {
            draftState.importAdapters = [];
            draftState.importAdapterId = '';
            draftState.importStatus = '\u65e0\u6cd5\u52a0\u8f7d Harness\uff1b\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u91cd\u8bd5\u3002';
        }
    } finally {
        if (sequence === draftState.importAdapterSequence && workspaceIdentityIsCurrent(operation)) {
            draftState.importLoadingAdapters = false;
            renderDraftWorkspace();
        }
    }
}

function toggleDraftImport() {
    draftState.importExpanded = !draftState.importExpanded;
    renderDraftWorkspace();
    if (draftState.importExpanded && !draftState.importAdapters.length) loadDraftImportAdapters();
}

function importErrorMessage(code) {
    if (code === 'stale_revision') return '\u8349\u7a3f\u5df2\u6709\u65b0\u4fee\u8ba2\uff1b\u8bf7\u91cd\u65b0\u6253\u5f00\u540e\u518d\u5bfc\u5165\u3002';
    if (code === 'adapter_unavailable') return '\u6240\u9009 Harness \u5f53\u524d\u4e0d\u53ef\u7528\uff0c\u4e0d\u4f1a\u81ea\u52a8\u5207\u6362\u3002';
    if (code === 'timed_out') return 'Harness \u89e3\u6790\u8d85\u65f6\uff0c\u5f53\u524d\u8349\u7a3f\u672a\u6539\u52a8\u3002';
    if (code === 'invalid_output') return 'Harness \u8fd4\u56de\u7684\u7ed3\u6784\u4e0d\u5408\u6cd5\uff0c\u5f53\u524d\u8349\u7a3f\u672a\u6539\u52a8\u3002';
    return '\u5bfc\u5165\u5931\u8d25\uff0c\u5f53\u524d\u8349\u7a3f\u672a\u6539\u52a8\u3002';
}

async function importDraftText() {
    const draft = draftState.active;
    const sourceText = draftState.importText;
    const adapterId = draftState.importAdapterId;
    if (!draft || draftState.importPending || !sourceText.trim() || !adapterId) return;
    const operation = captureWorkspaceOperation();
    const sequence = ++draftState.importSequence;
    draftState.importPending = true;
    draftState.importStatus = '\u6b63\u5728\u8ba9 Harness \u62c6\u5206\u8f6e\u6b21\u4e0e\u8bc4\u5206\u70b9\u2026';
    renderDraftWorkspace();
    try {
        const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/import-preview`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({base_revision: draft.revision, adapter_id: adapterId, source_text: sourceText}),
        });
        if (!response.ok) {
            const body = await response.json().catch(() => ({}));
            throw new Error(body.detail?.code || 'import_failed');
        }
        const imported = await response.json();
        if (sequence !== draftState.importSequence || !workspaceIdentityIsCurrent(operation)) return;
        if (!workspaceOperationIsCurrent(operation, true)) {
            draftState.importStatus = '\u5bfc\u5165\u671f\u95f4\u8349\u7a3f\u5df2\u6709\u65b0\u7f16\u8f91\uff1b\u5df2\u4e22\u5f03\u8fc7\u671f\u7ed3\u679c\u3002';
            return;
        }
        draft.title = imported.title;
        draft.rounds = imported.rounds.map(round => ({
            id: null, client_id: null, turn_type: round.turn_type, prompt: round.prompt,
            scoring_points: round.scoring_points.map(point => ({id: null, ...point})),
        }));
        draft.rounds.forEach(draftRoundIdentity);
        draftState.selectedRoundId = draft.rounds[0] ? draftRoundIdentity(draft.rounds[0]) : null;
        draftState.openPointIndex = 0;
        draftState.openRoundActions = null;
        draft.validation_status = 'incomplete';
        draft.issues = [];
        draftState.importStatus = `\u5df2\u7528 ${imported.adapter_id} \u586b\u5165 ${draft.rounds.length} \u8f6e\uff1b\u8bf7\u68c0\u67e5\u540e\u4fdd\u5b58\u3002`;
        markDraftDirty(false);
    } catch (error) {
        if (sequence === draftState.importSequence && workspaceIdentityIsCurrent(operation)) draftState.importStatus = importErrorMessage(error.message);
    } finally {
        if (sequence === draftState.importSequence && workspaceIdentityIsCurrent(operation)) {
            draftState.importPending = false;
            renderDraftWorkspace();
        }
    }
}

// The toggle lives in the workspace command bar; only the form itself is a panel, so a collapsed
// import costs one ghost button instead of a card wrapped around one button.
function renderDraftImportToggle() {
    const toggle = document.createElement('button');
    toggle.type = 'button'; toggle.className = 'draft-import-toggle';
    const icon = document.createElement('span'); icon.className = 'draft-import-toggle-icon'; icon.setAttribute('aria-hidden', 'true'); icon.textContent = '\u2726';
    const label = document.createElement('span'); label.textContent = 'LLM \u667a\u80fd\u5bfc\u5165\u8bbe\u8ba1\u6848';
    toggle.append(icon, label);
    toggle.setAttribute('aria-expanded', String(draftState.importExpanded));
    toggle.setAttribute('aria-controls', 'draft-import-panel');
    toggle.addEventListener('click', toggleDraftImport);
    return toggle;
}

function renderDraftImportPanel() {
    if (!draftState.importExpanded) return null;
    const panel = document.createElement('section');
    panel.className = 'draft-import-panel';
    panel.id = 'draft-import-panel';
    panel.dataset.ui = 'draft-import';
    const hero = document.createElement('div'); hero.className = 'draft-import-hero';
    const heroIcon = document.createElement('div'); heroIcon.className = 'draft-import-ai-icon'; heroIcon.setAttribute('aria-hidden', 'true'); heroIcon.textContent = 'AI';
    const heroCopy = document.createElement('div');
    const heading = document.createElement('h3'); heading.textContent = 'LLM \u667a\u80fd\u5bfc\u5165\u8bbe\u8ba1\u6848';
    const eyebrow = document.createElement('span'); eyebrow.textContent = 'AI STRUCTURED IMPORT';
    heroCopy.append(eyebrow, heading); hero.append(heroIcon, heroCopy);
    const guidance = document.createElement('p');
    guidance.className = 'draft-import-guidance';
    guidance.textContent = '\u7c98\u8d34 Markdown \u6216\u957f\u9700\u6c42\u6587\u6863\uff1bHarness \u4f1a\u62c6\u6210 5\u201312 \u8f6e\u548c\u7ed3\u6784\u5316\u8bc4\u5206\u70b9\u3002\u957f\u6587\u672c\u4f1a\u81ea\u52a8\u4fdd\u5b58\u5728\u6b64\u6d4f\u89c8\u5668\uff1b\u89e3\u6790\u7ed3\u679c\u4ec5\u66ff\u6362\u5f53\u524d\u672a\u4fdd\u5b58\u8349\u7a3f\uff0c\u4e0d\u4f1a\u81ea\u52a8\u6784\u5efa\u3002';
    const adapterLabel = document.createElement('label'); adapterLabel.textContent = '\u89e3\u6790 Harness';
    const adapter = document.createElement('select');
    adapter.disabled = draftState.importPending || draftState.importLoadingAdapters || !draftState.importAdapters.length;
    if (!draftState.importAdapters.length) {
        const option = document.createElement('option'); option.value = ''; option.textContent = draftState.importLoadingAdapters ? '\u6b63\u5728\u52a0\u8f7d\u2026' : '\u65e0\u53ef\u7528 Harness'; adapter.appendChild(option);
    } else {
        draftState.importAdapters.forEach(item => {
            const option = document.createElement('option'); option.value = item.id; option.textContent = item.display_name || item.id; option.selected = item.id === draftState.importAdapterId; adapter.appendChild(option);
        });
    }
    adapter.addEventListener('change', () => { draftState.importAdapterId = adapter.value; });
    adapterLabel.appendChild(adapter);
    const sourceLabel = document.createElement('label'); sourceLabel.textContent = '\u9898\u76ee\u957f\u6587\u672c';
    const source = document.createElement('textarea');
    source.rows = 12; source.maxLength = 500000; source.value = draftState.importText; source.disabled = draftState.importPending;
    source.placeholder = '\u7c98\u8d34\u5305\u542b Round\u3001\u672c\u8f6e\u8981\u6c42\u548c\u8bc4\u5206\u8868\u7684\u5b8c\u6574\u6587\u6863\u2026';
    source.addEventListener('input', () => {
        draftState.importText = source.value;
        autosaveDraftImportText();
        autosaveStatus.textContent = draftState.importAutosaveStatus;
        submit.disabled = draftState.importPending || !draftState.importAdapterId || !draftState.importText.trim();
    });
    sourceLabel.appendChild(source);
    const autosaveStatus = document.createElement('span'); autosaveStatus.className = 'draft-import-autosave'; autosaveStatus.dataset.ui = 'draft-import-autosave'; autosaveStatus.setAttribute('aria-live', 'polite');
    autosaveStatus.textContent = draftState.importAutosaveStatus || '\u957f\u6587\u672c\u5c06\u81ea\u52a8\u4fdd\u5b58\u5728\u6b64\u6d4f\u89c8\u5668';
    sourceLabel.appendChild(autosaveStatus);
    const submit = document.createElement('button');
    submit.type = 'button'; submit.className = 'primary';
    submit.textContent = draftState.importPending ? '\u6b63\u5728\u89e3\u6790\u2026' : '\u89e3\u6790\u5e76\u66ff\u6362\u5f53\u524d\u8349\u7a3f';
    submit.disabled = draftState.importPending || !draftState.importAdapterId || !draftState.importText.trim();
    submit.addEventListener('click', importDraftText);
    const status = document.createElement('p'); status.dataset.ui = 'draft-import-status'; status.setAttribute('aria-live', 'polite'); status.textContent = draftState.importStatus;
    panel.append(hero, guidance, adapterLabel, sourceLabel, submit, status);
    return panel;
}

function renderDraftWorkspace(message = '', failed = false) {
    const workspace = document.getElementById('draft-workspace');
    const draft = draftState.active;
    // Before the early return, so closing a draft restores the full list.
    syncDraftListCollapse();
    if (!draft) { workspace.replaceChildren(); workspace.classList.add('hidden'); return; }
    if (draftState.laneMode && draftState.authoringStage === 'build') { renderLaneWorkspace(); return; }
    const round = activeRound();
    workspace.classList.remove('hidden'); workspace.replaceChildren(); workspace.className = 'draft-workspace';
    const header = document.createElement('div'); header.className = 'draft-workspace-header';
    const back = document.createElement('button'); back.type = 'button'; back.className = 'draft-header-back'; back.textContent = '\u8fd4\u56de\u4efb\u52a1\u8349\u7a3f'; back.addEventListener('click', () => guardDraftNavigation(() => { clearActiveDraft(); renderDraftWorkspace(); }, back));
    const titleLabel = document.createElement('label');
    const titleCaption = document.createElement('span'); titleCaption.className = 'field-caption'; titleCaption.textContent = '\u4efb\u52a1\u540d\u79f0'; titleLabel.appendChild(titleCaption);
    const title = document.createElement('input'); title.value = draft.title; title.placeholder = '\u672a\u547d\u540d\u8349\u7a3f'; title.addEventListener('input', () => { draft.title = title.value; markDraftDirty(false); }); titleLabel.appendChild(title);
    const rounds = document.createElement('span'); rounds.className = 'draft-round-count'; rounds.textContent = `${draft.rounds.length} / 12 \u8f6e`;
    const save = document.createElement('button'); save.type = 'button'; save.textContent = draftState.saving ? '\u4fdd\u5b58\u4e2d\u2026' : '\u4fdd\u5b58\u8349\u7a3f'; save.disabled = draftState.saving; save.addEventListener('click', saveDraft);
    const lanes = document.createElement('button'); lanes.type = 'button'; lanes.className = 'lane-entry primary'; lanes.textContent = '\u8fdb\u5165 Codex \u6784\u5efa \u00b7 \u914d\u7f6e Harness \u4e0e Model';
    const blockingCount = blockingDraftIssues(draft).length;
    const laneBlocked = draftState.dirty || draft.validation_status !== 'ready' || blockingCount > 0;
    lanes.disabled = laneBlocked; lanes.setAttribute('aria-describedby', 'lane-entry-reason'); lanes.addEventListener('click', () => setAuthoringStage('build'));
    const laneReason = document.createElement('span'); laneReason.id = 'lane-entry-reason'; laneReason.className = 'lane-entry-reason';
    // The status sentence beside it already says the draft is ready, so the ready copy only adds what
    // the button does next.
    laneReason.textContent = laneBlocked ? '\u8bf7\u5148\u4fdd\u5b58\u5e76\u5b8c\u6210\u8f6e\u6b21\u4efb\u52a1\u540e\u518d\u6784\u5efa\u3002' : '\u8fdb\u5165\u540e\u4f1a\u4f18\u5148\u9009\u4e2d Codex\u3002';
    const status = document.createElement('p'); status.setAttribute('aria-live', 'polite'); status.textContent = message || draftState.saveMessage || (draft.validation_status !== 'ready' || blockingCount > 0 ? `\u5c1a\u6709 ${blockingCount || 1} \u9879\u5f85\u5b8c\u5584\u3002` : '\u5f53\u524d\u8349\u7a3f\u53ef\u8fdb\u5165\u4e0b\u4e00\u9636\u6bb5');
    // One command bar: identity on the left, every action on the right, and the two explanatory
    // sentences on a shared line beneath them. `status` carries the save and readiness message and
    // stays the header subtree's one and only <p>; two strict locators read it as a descendant.
    // `laneReason` is the Lane button's aria-describedby target, so it stays a separate <span>.
    const lead = document.createElement('div'); lead.className = 'draft-header-lead';
    lead.append(back, titleLabel, rounds);
    const primary = document.createElement('div'); primary.className = 'draft-header-primary';
    primary.append(renderDraftImportToggle(), renderDraftListToggle(), save, lanes);
    const notes = document.createElement('div'); notes.className = 'draft-header-notes';
    notes.append(status, laneReason);
    header.append(lead, primary, notes);
    const body = document.createElement('div'); body.className = 'draft-workspace-body';
    body.append(renderRoundRail(draft));
    if (round) body.append(renderRoundEditor(round));
    body.append(renderDraftSidebar());
    workspace.append(header, ...[renderDraftImportPanel()].filter(Boolean), body);
    syncDraftListCollapse();
    // Only now is the tree connected, so this is the first point at which a textarea can be measured.
    autosizeScoringTextareas(workspace);
    if (failed) workspace.classList.add('draft-save-failed');
}



document.getElementById('authoring-task-tab')?.addEventListener('click', () => setAuthoringStage('tasks'));
document.getElementById('authoring-build-tab')?.addEventListener('click', () => setAuthoringStage('build'));
document.getElementById('authoring-review-tab')?.addEventListener('click', () => setAuthoringStage('review'));
document.querySelector('.authoring-tabs')?.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const stages = AUTHORING_STAGES.map(([stage]) => stage);
    const current = Math.max(0, stages.indexOf(normalizedAuthoringStage(draftState.authoringStage)));
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? stages.length - 1
        : (current + (event.key === 'ArrowRight' ? 1 : stages.length - 1)) % stages.length;
    const stage = stages[next]; setAuthoringStage(stage);
    document.getElementById(AUTHORING_STAGES[next][1])?.focus();
});

document.addEventListener('input', event => {
    if (event.target.closest('#draft-workspace') && !event.target.closest('[data-ui="draft-import"]')) scheduleDraftValidation();
});
document.addEventListener('change', event => {
    if (event.target.closest('#draft-workspace') && !event.target.closest('[data-ui="draft-import"]')) scheduleDraftValidation();
});

var draftDialogState = null;

function draftSnapshotPayload(draft) {
    return {
        base_revision: draft.revision,
        title: draft.title,
        rounds: draft.rounds.map(round => ({
            id: round.id,
            turn_type: round.turn_type,
            prompt: round.prompt,
            scoring_points: round.scoring_points.map(point => ({
                id: point.id,
                point_id: point.point_id,
                category: point.category || null,
                operation: point.operation,
                expected_result: point.expected_result,
            })),
        })),
    };
}

function draftSnapshotBindings(draft) {
    return draft.rounds.map(round => ({
        round,
        scoringPoints: [...round.scoring_points],
    }));
}

function rebaseDraftAfterSave(workingDraft, sentBindings, savedDraft) {
    sentBindings.forEach(({ round: workingRound, scoringPoints }, roundIndex) => {
        const savedRound = savedDraft.rounds[roundIndex];
        if (!workingRound || !savedRound) return;
        if (!workingRound.id) {
            const clientId = workingRound.client_id;
            workingRound.id = savedRound.id;
            delete workingRound.client_id;
            if (draftState.selectedRoundId === clientId) draftState.selectedRoundId = savedRound.id;
        }
        scoringPoints.forEach((workingPoint, pointIndex) => {
            const savedPoint = savedRound.scoring_points[pointIndex];
            if (workingPoint && savedPoint && !workingPoint.id) workingPoint.id = savedPoint.id;
        });
    });
    workingDraft.revision = savedDraft.revision;
    workingDraft.validation_status = savedDraft.validation_status;
    workingDraft.issues = savedDraft.issues;
}

function guardDraftNavigation(continuation, trigger) {
    if (!draftState.active || !draftState.dirty) {
        continuation();
        return;
    }
    openUnsavedChangesDialog(continuation, trigger);
}

function openUnsavedChangesDialog(continuation, trigger) {
    draftDialogState = { kind: 'unsaved', continuation, trigger, pending: false };
    renderConfirmationDialog();
}

async function loadDrafts() {
    const sequence = draftState.listSequence + 1;
    draftState.listSequence = sequence;
    const container = document.getElementById('draft-list');
    if (!draftState.drafts.length) container.textContent = '\u6b63\u5728\u52a0\u8f7d\u4efb\u52a1\u8349\u7a3f\u2026';
    try {
        const response = await fetch(`${API}/api/drafts`);
        if (sequence !== draftState.listSequence || draftState.longHorizonMode !== 'drafts') return;
        if (!response.ok) throw new Error('\u65e0\u6cd5\u52a0\u8f7d\u4efb\u52a1\u8349\u7a3f');
        const drafts = await response.json();
        if (sequence !== draftState.listSequence || draftState.longHorizonMode !== 'drafts') return;
        draftState.drafts = drafts;
        draftState.listError = '';
        renderDraftList();
    } catch (error) {
        if (sequence !== draftState.listSequence || draftState.longHorizonMode !== 'drafts') return;
        draftState.listError = '\u65e0\u6cd5\u52a0\u8f7d\u4efb\u52a1\u8349\u7a3f\u3002\u8bf7\u68c0\u67e5\u8fde\u63a5\u540e\u91cd\u8bd5\u3002';
        renderDraftList();
    }
}

function beginRenameDraft(draft) {
    draftState.renamingId = draft.id;
    draftState.renameTitle = draft.title;
    renderDraftList();
    document.getElementById(`draft-rename-${draft.id}`)?.focus();
}

function cancelRenameDraft() {
    draftState.renamingId = null;
    draftState.renameTitle = '';
    renderDraftList();
}

async function saveRenameDraft(draft) {
    const targetId = draft.id;
    const title = draftState.renameTitle;
    if (draftState.active?.id === targetId) {
        draftState.active.title = title;
        markDraftDirty(false);
        const saved = await saveDraft();
        if (saved) {
            draftState.renamingId = null;
            draftState.renameTitle = '';
        }
        renderDraftList();
        return saved;
    }
    const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}`);
    if (!response.ok) throw new Error('\u65e0\u6cd5\u6253\u5f00\u4efb\u52a1\u8349\u7a3f');
    const snapshot = await response.json();
    if (snapshot.id !== targetId) return false;
    snapshot.title = title;
    const saved = await fetch(`${API}/api/drafts/${encodeURIComponent(snapshot.id)}/snapshot`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(draftSnapshotPayload(snapshot)),
    });
    if (!saved.ok) throw new Error(saved.status === 409 ? '\u4fdd\u5b58\u51b2\u7a81' : '\u4fdd\u5b58\u5931\u8d25');
    const updated = await saved.json();
    if (updated.id !== targetId) return false;
    if (draftState.renamingId === targetId) {
        draftState.renamingId = null;
        draftState.renameTitle = '';
    }
    await loadDrafts();
    return true;
}

async function duplicateDraft(draft) {
    const targetId = draft.id;
    if (draftState.active && draftState.dirty) {
        guardDraftNavigation(() => duplicateDraftNow(targetId), document.activeElement);
        return;
    }
    return duplicateDraftNow(targetId);
}

function currentDraftById(draftId) {
    if (draftState.active?.id === draftId) return draftState.active;
    return draftState.drafts.find(draft => draft.id === draftId) || null;
}

async function duplicateDraftNow(draftId) {
    const draft = currentDraftById(draftId);
    if (!draft) throw new Error('draft unavailable');
    const operation = captureWorkspaceOperation();
    const response = await fetch(`${API}/api/drafts/${encodeURIComponent(draft.id)}/duplicate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ base_revision: draft.revision }),
    });
    if (!workspaceOperationIsCurrent(operation, true)) {
        await loadDrafts();
        return null;
    }
    if (!response.ok) throw new Error(response.status === 409 ? '\u590d\u5236\u51b2\u7a81' : '\u590d\u5236\u5931\u8d25');
    const copied = await response.json();
    if (!workspaceOperationIsCurrent(operation, true)) {
        await loadDrafts();
        return null;
    }
    replaceActiveDraft(copied);
    draftState.dirty = false;
    draftState.editGeneration = 0;
    await loadDrafts();
    const applied = captureWorkspaceOperation();
    if (!workspaceOperationIsCurrent(applied, true)) return null;
    renderDraftWorkspace('\u5df2\u590d\u5236\u5e76\u6253\u5f00\u65b0\u8349\u7a3f\u3002');
    return copied;
}

function openConfirmationDialog({ title, message, target, trigger, onConfirm, confirmText }) {
    if (!target?.id || !target?.title || target.revision === undefined) {
        draftState.listError = '\u65e0\u6cd5\u786e\u8ba4\u5220\u9664\uff1a\u76ee\u6807\u4fe1\u606f\u4e0d\u5b8c\u6574\u3002';
        renderDraftList();
        return;
    }
    draftDialogState = { title, message, target, trigger, onConfirm, confirmText, pending: false, failed: false };
    renderConfirmationDialog();
}

function closeConfirmationDialog() {
    const trigger = draftDialogState?.trigger;
    draftDialogState = null;
    document.getElementById('draft-dialog').replaceChildren();
    trigger?.focus();
}

function renderConfirmationDialog() {
    const host = document.getElementById('draft-dialog');
    host.replaceChildren();
    if (!draftDialogState) return;
    const overlay = document.createElement('div');
    overlay.className = 'draft-dialog-backdrop';
    const dialog = document.createElement('section');
    dialog.className = 'draft-dialog';
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    dialog.tabIndex = -1;
    const unsaved = draftDialogState.kind === 'unsaved';
    dialog.setAttribute('aria-label', unsaved ? '未保存的更改' : draftDialogState.title);
    const heading = document.createElement('h3');
    heading.textContent = unsaved ? '未保存的更改' : draftDialogState.title;
    const consequence = document.createElement('p');
    consequence.textContent = unsaved
        ? '保存、放弃或取消当前操作。取消会保留草稿。'
        : draftDialogState.message;
    const state = document.createElement('p');
    state.setAttribute('aria-live', 'polite');
    state.textContent = draftDialogState.pending
        ? (unsaved ? '正在保存…' : '\u6b63\u5728\u5220\u9664\u2026')
        : draftDialogState.failed
            ? '\u5220\u9664\u5931\u8d25\uff0c\u672a\u5220\u9664\u4efb\u4f55\u5185\u5bb9\u3002\u8bf7\u91cd\u8bd5\u3002'
            : '';
    const actions = document.createElement('div');
    actions.className = 'draft-dialog-actions';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = unsaved ? '取消' : '\u7ee7\u7eed\u7f16\u8f91\u8349\u7a3f';
    cancel.disabled = draftDialogState.pending;
    cancel.addEventListener('click', closeConfirmationDialog);
    const confirm = document.createElement('button');
    confirm.type = 'button';
    confirm.className = unsaved ? '' : 'destructive';
    confirm.textContent = unsaved ? '放弃更改' : (draftDialogState.confirmText || '\u5220\u9664\u8349\u7a3f');
    confirm.disabled = draftDialogState.pending;
    confirm.addEventListener('click', async () => {
        if (unsaved) {
            const continuation = draftDialogState.continuation;
            closeConfirmationDialog();
            continuation();
            return;
        }
        draftDialogState.pending = true;
        draftDialogState.failed = false;
        renderConfirmationDialog();
        try {
            await draftDialogState.onConfirm(draftDialogState.target);
        } catch (error) {
            draftDialogState.pending = false;
            draftDialogState.failed = true;
            renderConfirmationDialog();
        }
    });
    actions.append(cancel, confirm);
    if (unsaved) {
        const save = document.createElement('button');
        save.type = 'button';
        save.className = 'primary';
        save.textContent = '保存';
        save.disabled = draftDialogState.pending;
        save.addEventListener('click', async () => {
            draftDialogState.pending = true;
            renderConfirmationDialog();
            const saved = await saveDraft();
            if (saved && draftDialogState?.kind === 'unsaved') {
                const continuation = draftDialogState.continuation;
                closeConfirmationDialog();
                continuation();
            } else if (draftDialogState?.kind === 'unsaved') {
                draftDialogState.pending = false;
                renderConfirmationDialog();
            }
        });
        actions.appendChild(save);
    }
    dialog.append(heading, consequence, state, actions);
    overlay.appendChild(dialog);
    overlay.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            event.preventDefault();
            if (draftDialogState.pending) {
                dialog.focus();
                return;
            }
            closeConfirmationDialog();
        }
        if (event.key !== 'Tab') return;
        if (draftDialogState.pending) {
            event.preventDefault();
            dialog.focus();
            return;
        }
        const controls = Array.from(dialog.querySelectorAll('button:not(:disabled)'));
        if (!controls.length) return;
        const first = controls[0];
        const last = controls[controls.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    });
    host.appendChild(overlay);
    (draftDialogState.pending ? dialog : cancel).focus();
}

function requestDeleteDraft(draft, trigger) {
    const targetId = draft.id;
    if (draftState.active?.id === targetId && draftState.dirty) {
        guardDraftNavigation(() => requestDeleteDraftNow(targetId, trigger), trigger);
        return;
    }
    requestDeleteDraftNow(targetId, trigger);
}

function requestDeleteDraftNow(draftId, trigger) {
    const draft = currentDraftById(draftId);
    if (!draft) {
        draftState.listError = '\u65e0\u6cd5\u786e\u8ba4\u5220\u9664\uff1a\u76ee\u6807\u5df2\u4e0d\u5b58\u5728\u3002';
        renderDraftList();
        return;
    }
    if (!draft.id || !draft.title || draft.revision === undefined) {
        draftState.blockedDeleteId = draftId;
        draftState.listError = '\u65e0\u6cd5\u786e\u8ba4\u5220\u9664\uff1a\u76ee\u6807\u4fe1\u606f\u4e0d\u5b8c\u6574\u3002';
        renderDraftList();
        return;
    }
    openConfirmationDialog({
        title: '\u5220\u9664\u8349\u7a3f\uff1f',
        message: `\u5c06\u6c38\u4e45\u5220\u9664\u201c${draft.title}\u201d\u53ca\u5176\u7f16\u8f91\u5386\u53f2\u3002\u6b64\u64cd\u4f5c\u65e0\u6cd5\u64a4\u9500\u3002`,
        target: draft,
        trigger,
        onConfirm: async target => {
            const current = currentDraftById(target.id);
            if (!current) throw new Error('delete target unavailable');
            const response = await fetch(`${API}/api/drafts/${encodeURIComponent(current.id)}`, {
                method: 'DELETE',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ base_revision: current.revision }),
            });
            if (!response.ok) throw new Error('delete failed');
            if (draftState.active?.id === current.id) clearActiveDraft();
            closeConfirmationDialog();
            await loadDrafts();
            renderDraftWorkspace();
        },
    });
}

// Class and label only: collapsing the list must never re-render it, or toggling from a dirty draft
// would trip the navigation guard and lose the author's working copy.
function syncDraftListCollapse() {
    const container = document.getElementById('draft-list');
    if (!container) return;
    const collapsed = Boolean(draftState.active) && !draftState.listExpanded;
    container.classList.toggle('has-open-draft', collapsed);
    const toggle = document.querySelector('.draft-list-toggle');
    if (!toggle) return;
    toggle.textContent = collapsed ? '\u5c55\u5f00\u5168\u90e8\u8349\u7a3f' : '\u6536\u8d77\u5168\u90e8\u8349\u7a3f';
    toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
}

// While a draft workspace is open the list header and cards only repeat what the workspace header
// already shows, so `#draft-list` collapses away and this disclosure lives in the command bar beside
// the other workspace-level actions. Returning to the list stays the separate back-to-drafts button —
// a second control with that accessible name would break the strict role lookups the suites depend on.
// This one only mutates classes, which is what keeps renaming or switching to another draft reachable
// while the open draft is still dirty.
function renderDraftListToggle() {
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'draft-list-toggle';
    toggle.dataset.ui = 'draft-list-toggle';
    toggle.setAttribute('aria-controls', 'draft-list');
    toggle.addEventListener('click', () => {
        draftState.listExpanded = !draftState.listExpanded;
        syncDraftListCollapse();
    });
    return toggle;
}

function renderDraftList() {
    const container = document.getElementById('draft-list');
    container.replaceChildren();
    // After the wipe, so the collapsed state is reapplied to the rebuilt list.
    syncDraftListCollapse();
    const header = document.createElement('div');
    header.className = 'draft-list-header';
    const heading = document.createElement('h3');
    heading.textContent = '\u4efb\u52a1\u8349\u7a3f';
    const create = document.createElement('button');
    create.type = 'button';
    create.className = 'primary';
    create.textContent = '+ \u65b0\u5efa\u4efb\u52a1\u8349\u7a3f';
    create.addEventListener('click', () => createDraft().catch(error => {
        draftState.listError = error.message;
        renderDraftList();
    }));
    const packageTools = document.createElement('div'); packageTools.className = 'task-package-import-tools'; packageTools.dataset.ui = 'task-package-import-tools';
    const zipInput = document.createElement('input'); zipInput.type = 'file'; zipInput.accept = '.zip,application/zip'; zipInput.className = 'hidden'; zipInput.id = 'task-package-zip-input';
    const zipButton = document.createElement('button'); zipButton.type = 'button'; zipButton.textContent = '\u5bfc\u5165\u4efb\u52a1\u5305 ZIP'; zipButton.disabled = taskPackageImportState.pending; zipButton.addEventListener('click', () => zipInput.click());
    zipInput.addEventListener('change', () => { const file = zipInput.files?.[0]; if (file) importTaskPackageZip(file); });
    const folderInput = document.createElement('input'); folderInput.type = 'text'; folderInput.placeholder = '\u670d\u52a1\u5668\u672c\u5730\u4efb\u52a1\u5305\u6587\u4ef6\u5939\u8def\u5f84'; folderInput.setAttribute('aria-label', '\u4efb\u52a1\u5305\u6587\u4ef6\u5939\u8def\u5f84'); folderInput.value = taskPackageImportState.folderPath; folderInput.disabled = taskPackageImportState.pending; folderInput.addEventListener('input', () => { taskPackageImportState.folderPath = folderInput.value; });
    const folderButton = document.createElement('button'); folderButton.type = 'button'; folderButton.textContent = '\u5bfc\u5165\u6587\u4ef6\u5939'; folderButton.disabled = taskPackageImportState.pending || !taskPackageImportState.folderPath.trim(); folderInput.addEventListener('input', () => { folderButton.disabled = taskPackageImportState.pending || !folderInput.value.trim(); }); folderButton.addEventListener('click', importTaskPackageFolder);
    packageTools.append(zipInput, zipButton, folderInput, folderButton);
    header.append(heading, create, packageTools);
    container.appendChild(header);
    if (taskPackageImportState.status || taskPackageImportState.error) {
        const packageStatus = document.createElement('p'); packageStatus.className = taskPackageImportState.error ? 'draft-error' : 'task-package-status'; packageStatus.dataset.ui = 'task-package-import-status'; packageStatus.setAttribute('role', taskPackageImportState.error ? 'alert' : 'status'); packageStatus.textContent = taskPackageImportState.error || taskPackageImportState.status; container.appendChild(packageStatus);
    }
    if (draftState.listError) {
        const error = document.createElement('p');
        error.className = 'draft-error';
        error.textContent = draftState.listError;
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = '\u91cd\u65b0\u52a0\u8f7d\u4efb\u52a1\u8349\u7a3f';
        retry.addEventListener('click', loadDrafts);
        container.append(error, retry);
    }
    if (!draftState.drafts.length) {
        const empty = document.createElement('p');
        empty.className = 'draft-empty-heading';
        empty.textContent = '\u8fd8\u6ca1\u6709\u4efb\u52a1\u8349\u7a3f';
        const body = document.createElement('p');
        body.className = 'draft-empty-body';
        body.textContent = '\u4ece\u4e00\u4e2a 5\u201312 \u8f6e\u7684\u6e38\u620f\u6539\u52a8\u4efb\u52a1\u5f00\u59cb\u3002\u6bcf\u8f6e\u5199\u4e00\u6761\u5f53\u8f6e\u7528\u6237\u9700\u6c42\uff0c\u518d\u8865\u5145\u4eba\u5de5\u8bc4\u5206\u70b9\u3002';
        container.append(empty, body);
        return;
    }
    draftState.drafts.forEach(draft => {
        const card = document.createElement('article');
        card.className = 'draft-card';
        const complete = typeof draft.id === 'string' && draft.id
            && typeof draft.title === 'string' && draft.title.trim()
            && Number.isInteger(draft.round_count) && typeof draft.updated_at === 'string';
        if (!complete) card.classList.add('draft-card-incomplete');
        const open = document.createElement('button');
        open.type = 'button';
        open.className = 'draft-card-open';
        open.title = draft.title || '未命名草稿';
        open.setAttribute('aria-label', draft.title || '未命名草稿');
        open.disabled = !complete;
        const title = document.createElement('strong');
        title.textContent = draft.title || '未命名草稿';
        const metadata = document.createElement('span');
        if (!complete) {
            metadata.className = 'draft-card-incomplete-label';
            metadata.textContent = '草稿信息不完整';
            open.append(title, metadata);
        } else {
        const status = draft.validation_status === 'ready'
            ? '\u5f53\u524d\u8349\u7a3f\u53ef\u8fdb\u5165\u4e0b\u4e00\u9636\u6bb5'
            : '\u5f85\u5b8c\u5584';
        const statusText = document.createElement('span');
        statusText.className = 'draft-card-status';
        statusText.textContent = status;
        const roundCount = document.createElement('span');
        roundCount.className = 'draft-card-round-count';
        roundCount.textContent = `${draft.round_count} / 12 \u8f6e`;
        const savedAt = document.createElement('time');
        savedAt.className = 'draft-card-saved-at';
        savedAt.dateTime = draft.updated_at;
        savedAt.textContent = new Date(draft.updated_at).toLocaleString();
        metadata.append(statusText, document.createTextNode(' \u00b7 '), roundCount, document.createTextNode(' \u00b7 '), savedAt);
            open.append(title, metadata);
        }
        if (complete) open.addEventListener('click', () => openDraft(draft.id));
        const actions = document.createElement('div');
        actions.className = 'draft-card-actions';
        if (draftState.renamingId === draft.id) {
            const field = document.createElement('input');
            field.type = 'text';
            field.id = `draft-rename-${draft.id}`;
            field.setAttribute('aria-label', '\u4efb\u52a1\u540d\u79f0');
            field.value = draftState.renameTitle;
            field.addEventListener('input', () => { draftState.renameTitle = field.value; });
            field.addEventListener('keydown', event => {
                if (event.key === 'Enter') saveRenameDraft(draft).catch(error => {
                    draftState.listError = error.message;
                    renderDraftList();
                });
                if (event.key === 'Escape') cancelRenameDraft();
            });
            const save = document.createElement('button');
            save.type = 'button';
            save.textContent = '\u4fdd\u5b58\u540d\u79f0';
            save.addEventListener('click', () => saveRenameDraft(draft).catch(error => {
                draftState.listError = error.message;
                renderDraftList();
            }));
            const cancel = document.createElement('button');
            cancel.type = 'button';
            cancel.textContent = '\u53d6\u6d88\u91cd\u547d\u540d';
            cancel.addEventListener('click', cancelRenameDraft);
            actions.append(field, save, cancel);
        } else {
            const disclosure = document.createElement('details');
            disclosure.className = 'draft-card-actions-disclosure';
            const summary = document.createElement('summary');
            summary.textContent = '\u66f4\u591a\u64cd\u4f5c';
            const menu = document.createElement('div');
            menu.className = 'draft-card-action-menu';
            const rename = document.createElement('button');
            rename.type = 'button';
            rename.textContent = '\u91cd\u547d\u540d';
            rename.addEventListener('click', () => beginRenameDraft(draft));
            const copy = document.createElement('button');
            copy.type = 'button';
            copy.textContent = '\u590d\u5236';
            copy.addEventListener('click', () => duplicateDraft(draft).catch(error => {
                draftState.listError = error.message;
                renderDraftList();
            }));
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'destructive';
            remove.textContent = '\u5220\u9664';
            remove.disabled = draftState.blockedDeleteId === draft.id;
            remove.addEventListener('click', () => requestDeleteDraft(draft, remove));
            menu.append(rename, copy, remove);
            disclosure.append(summary, menu);
            actions.appendChild(disclosure);
        }
        card.append(open, actions);
        container.appendChild(card);
    });
}

async function finishTaskPackageImport(response) {
    const payload = await response.json();
    if (!response.ok) throw new Error(payload?.detail?.code || '\u5bfc\u5165\u5931\u8d25');
    taskPackageImportState.status = `\u5df2\u5bfc\u5165\u201c${payload.title}\u201d\uff0c${payload.build_count} \u4e2a Build\uff0c${payload.checkpoint_count} \u4e2a Checkpoint\u3002`;
    await loadDrafts();
    await openDraft(payload.draft_id);
}

async function importTaskPackageZip(file) {
    if (taskPackageImportState.pending) return;
    taskPackageImportState.pending = true; taskPackageImportState.error = ''; taskPackageImportState.status = '\u6b63\u5728\u6821\u9a8c\u5e76\u5bfc\u5165 ZIP\u2026'; renderDraftList();
    try {
        const response = await fetch(`${API}/api/drafts/task-packages/import/zip`, {method: 'POST', headers: {'Content-Type': 'application/zip'}, body: file});
        await finishTaskPackageImport(response);
    } catch (error) { taskPackageImportState.error = `\u4efb\u52a1\u5305 ZIP \u5bfc\u5165\u5931\u8d25\uff1a${error.message}`; }
    finally { taskPackageImportState.pending = false; renderDraftList(); }
}

async function importTaskPackageFolder() {
    const folderPath = taskPackageImportState.folderPath.trim();
    if (!folderPath || taskPackageImportState.pending) return;
    taskPackageImportState.pending = true; taskPackageImportState.error = ''; taskPackageImportState.status = '\u6b63\u5728\u6821\u9a8c\u5e76\u5bfc\u5165\u6587\u4ef6\u5939\u2026'; renderDraftList();
    try {
        const response = await fetch(`${API}/api/drafts/task-packages/import/folder`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({folder_path: folderPath})});
        await finishTaskPackageImport(response);
    } catch (error) { taskPackageImportState.error = `\u4efb\u52a1\u5305\u6587\u4ef6\u5939\u5bfc\u5165\u5931\u8d25\uff1a${error.message}`; }
    finally { taskPackageImportState.pending = false; renderDraftList(); }
}

// --- Harnesses ---
async function loadHarnesses() {
    try {
        const resp = await fetch(`${API}/api/harnesses`);
        harnesses = await resp.json();
        renderHarnessCheckboxes();
    } catch (e) {
        document.getElementById('harness-list').innerHTML = '<p class="loading">Failed to load.</p>';
    }
}

function renderHarnessCheckboxes() {
    // Legacy: keep for benchmarks page compatibility
    const c = document.getElementById('harness-list');
    if (c) {
        c.innerHTML = harnesses.map(h => `
            <label class="${h.available ? '' : 'unavailable'}">
                <input type="checkbox" value="${h.id}" data-display="${h.display_name}" ${h.available ? '' : 'disabled'}>
                <span>${h.display_name}</span>
                <span class="harness-binary">${h.binary}${h.available ? '' : ' (N/A)'}</span>
            </label>
        `).join('');
        c.querySelectorAll('input').forEach(cb => cb.addEventListener('change', () => cb.closest('label').classList.toggle('checked', cb.checked)));
    }
    // New multi-row picker for create page
    const rows = document.getElementById('harness-rows');
    if (rows) {
        rows.innerHTML = '';
        addHarnessRow();
        addHarnessRow();
    }
}

let harnessRowId = 0;

function syncGenerationInputs(row, harness) {
    const specs = harness?.generation_parameters || {};
    [['.hr-max-tokens', 'max_tokens'], ['.hr-temperature', 'temperature']].forEach(([selector, name]) => {
        const input = row.querySelector(selector);
        if (!input) return;
        const spec = specs[name];
        input.disabled = !spec;
        input.title = spec ? `${name}: ${spec.min}–${spec.max}; blank uses model default` : `${name} is not supported by this CLI`;
        input.placeholder = spec ? 'default' : 'N/A';
        if (spec) {
            input.min = spec.min;
            input.max = spec.max;
            input.step = spec.step;
        } else {
            input.value = '';
        }
    });
}

function optionalNumber(row, selector, parser) {
    const input = row.querySelector(selector);
    if (!input || input.disabled || input.value.trim() === '') return undefined;
    return parser(input.value);
}

function addHarnessRow(defaultId) {
    const rows = document.getElementById('harness-rows');
    if (!rows) return;
    const id = harnessRowId++;
    const available = harnesses.filter(h => h.available);
    const options = available.map(h => `<option value="${h.id}" data-display="${h.display_name}" ${h.id === defaultId ? 'selected' : ''}>${h.display_name}</option>`).join('');
    const row = document.createElement('div');
    row.className = 'harness-row';
    row.dataset.rowId = id;
    row.innerHTML = `
        <select class="hr-select">${options}</select>
        <input type="text" class="hr-label" placeholder="Custom label (optional)">
        <label class="hr-param"><span>Max tokens</span><input type="number" class="hr-max-tokens"></label>
        <label class="hr-param"><span>Temp</span><input type="number" class="hr-temperature"></label>
        <span class="hr-tag">${available.find(h => h.id === (defaultId || available[0]?.id))?.binary || ''}</span>
        <button type="button" class="hr-remove">&times;</button>
    `;
    rows.appendChild(row);
    syncGenerationInputs(row, available.find(h => h.id === (defaultId || available[0]?.id)));
    row.querySelector('.hr-remove').addEventListener('click', () => {
        if (rows.children.length > 1) row.remove();
    });
    row.querySelector('.hr-select').addEventListener('change', (e) => {
        const h = available.find(x => x.id === e.target.value);
        row.querySelector('.hr-tag').textContent = h?.binary || '';
        syncGenerationInputs(row, h);
    });
}
document.getElementById('add-harness-row')?.addEventListener('click', () => addHarnessRow());

// --- Tasks ---
async function loadTasks() {
    try {
        const resp = await fetch(`${API}/api/eval`);
        const tasks = await resp.json();
        const c = document.getElementById('task-list');
        if (!tasks.length) { c.innerHTML = '<p class="loading">No evaluations yet.</p>'; return; }
        c.innerHTML = tasks.map(t => {
            const title = t.display_title || (t.prompt.length > 80 ? t.prompt.slice(0, 80) + '...' : t.prompt);
            return `<div class="task-card" data-id="${esc(t.id)}">
                <div class="task-prompt">${esc(title)}</div>
                <div class="task-meta">
                    <span class="status-badge status-${t.status}">${t.status.replace(/_/g,' ')}</span>
                    <span>${t.completed_count}/${t.run_count} done</span>
                    <span>${new Date(t.created_at).toLocaleString()}</span>
                </div>
            </div>`;
        }).join('');
        c.querySelectorAll('.task-card').forEach(el => el.addEventListener('click', () => showResults(el.dataset.id)));
    } catch (e) { console.error(e); }
}

// --- Leaderboard ---
const pct = v => (v === null || v === undefined) ? '—' : `${(v * 100).toFixed(0)}%`;

function lbScoreClass(v) {
    if (v === null || v === undefined) return 'none';
    return v >= 0.7 ? 'high' : v >= 0.4 ? 'mid' : 'low';
}

// The apples-to-apples table: same suites for every harness in it.
function renderRanking(rk) {
    if (!rk) return '';
    return `<h3 class="lb-h3">Ranking <span class="lb-sub">— paired on ${rk.shared_count} suites all
        ${rk.harness_ids.length} harnesses ran</span></h3>
        <table class="lb-table"><thead><tr><th>#</th><th>Harness</th><th>Mean (shared)</th><th>n</th></tr></thead>
        <tbody>${rk.rows.map((r, i) => `<tr>
            <td class="lb-rank">${i + 1}</td>
            <td>${esc(r.display_name)}</td>
            <td class="lb-score ${lbScoreClass(r.mean)}">${pct(r.mean)}</td>
            <td>${r.n}</td></tr>`).join('')}</tbody></table>
        <p class="lb-note">Shared suites: ${rk.shared_items.map(esc).join(', ')}${rk.shared_count > rk.shared_items.length ? ' …' : ''}</p>`;
}

// Descriptive stats. Deliberately NOT numbered — different harnesses ran different suites.
function renderHarnesses(rows) {
    return `<h3 class="lb-h3">Per-harness summary <span class="lb-sub">— each over its own suite
        set; not a ranking</span></h3>
        <table class="lb-table"><thead><tr>
            <th>Harness</th><th>Mean</th><th>Pass Rate</th><th>Scored</th><th>Suites</th>
            <th>Unmeasurable</th><th>Gen Failed</th><th>Avg Time</th><th>Visual Floor</th>
        </tr></thead><tbody>${rows.map(r => {
            const reasons = Object.entries(r.unmeasurable_reasons || {})
                .map(([k, v]) => `${k}×${v}`).join(', ');
            const vfc = r.visual_floor || {};
            const vfTip = 'visual floor tiers (advisory axis, not scored): ⚓ anchor-class · ✓ normal · ⚠ sub-floor';
            const vfCell = (vfc['anchor-class'] || vfc.normal || vfc['sub-floor'])
                ? `<td title="${vfTip}">⚓${vfc['anchor-class'] || 0} · ✓${vfc.normal || 0} · ⚠${vfc['sub-floor'] || 0}</td>`
                : '<td class="lb-sub">—</td>';
            return `<tr>
                <td>${esc(r.display_name)}</td>
                <td class="lb-score ${lbScoreClass(r.avg_score)}">${pct(r.avg_score)}</td>
                <td>${pct(r.pass_rate)}${r.criteria_total ? ` (${r.criteria_passed}/${r.criteria_total})` : ''}</td>
                <td>${r.task_count}</td>
                <td>${r.suite_count}</td>
                <td title="${esc(reasons)}">${r.unmeasurable_count || 0}${reasons ? ' ⓘ' : ''}</td>
                <td>${r.failed_count || 0}</td>
                <td>${r.avg_time_s === null ? '—' : r.avg_time_s + 's'}</td>
                ${vfCell}
            </tr>`;
        }).join('')}</tbody></table>`;
}

function renderPairwise(pairs) {
    if (!pairs || !pairs.length) return '';
    return `<h3 class="lb-h3">Head-to-head <span class="lb-sub">— on shared suites only</span></h3>
        <table class="lb-table"><thead><tr>
            <th>Pair</th><th>Shared</th><th>Mean A</th><th>Mean B</th><th>Δ</th><th>W–L–T</th>
        </tr></thead><tbody>${pairs.map(p => `<tr class="${p.sufficient ? '' : 'lb-thin'}">
            <td>${esc(p.a_name)} <span class="lb-sub">vs</span> ${esc(p.b_name)}</td>
            <td>${p.n_shared === 0 ? '<span class="lb-bad">0</span>' : p.n_shared}${p.sufficient ? '' : ' <span class="lb-sub">(too few)</span>'}</td>
            <td>${pct(p.mean_a)}</td>
            <td>${pct(p.mean_b)}</td>
            <td>${p.delta === null ? '—' : (p.delta > 0 ? '+' : '') + (p.delta * 100).toFixed(0) + 'pp'}</td>
            <td>${p.n_shared ? `${p.a_wins}–${p.b_wins}–${p.ties}` : '—'}</td>
        </tr>`).join('')}</tbody></table>`;
}

function renderTiers(byTier, order) {
    if (!order || !order.length) return '';
    return `<h3 class="lb-h3">By difficulty tier <span class="lb-sub">— suites without a declared
        difficulty_tier report as "unrated"</span></h3>` + order.map(tier => `
        <table class="lb-table lb-tier"><thead><tr>
            <th colspan="3">${esc(tier)}</th></tr><tr><th>Harness</th><th>Mean</th><th>n</th>
        </tr></thead><tbody>${byTier[tier].map(r => `<tr>
            <td>${esc(r.display_name)}</td>
            <td class="lb-score ${lbScoreClass(r.mean)}">${pct(r.mean)}</td>
            <td>${r.n}</td></tr>`).join('')}</tbody></table>`).join('');
}

async function loadLeaderboard() {
    const c = document.getElementById('leaderboard-table');
    try {
        const resp = await fetch(`${API}/api/leaderboard`);
        const data = await resp.json();
        const rows = data.harnesses || [];
        if (!rows.length) { c.innerHTML = '<p class="loading">No scored evaluations yet.</p>'; return; }

        const warn = (data.warnings || []).length
            ? `<div class="lb-warn"><strong>Read this before comparing:</strong><ul>${
                data.warnings.map(w => `<li>${esc(w)}</li>`).join('')}</ul></div>`
            : '';

        // Admission annotation: suite-level trust labels (advisory — nothing is filtered).
        // not_evaluated suites are omitted from the line: they are just "no verdict yet".
        const admCounts = Object.entries((data.admission && data.admission.counts) || {})
            .filter(([k]) => k !== 'not_evaluated');
        const admLine = admCounts.length
            ? `<p class="lb-note">Suite admission: ${admCounts
                .map(([k, n]) => `<span style="color:${ADM_COLORS[k] || '#888'}">${esc(k)}×${n}</span>`)
                .join(' · ')} <span class="lb-sub">— A-合格 = admitted_longhorizon（canonical verdict）</span></p>`
            : '';

        c.innerHTML = warn
            + admLine
            + renderRanking(data.ranking)
            + renderHarnesses(rows)
            + renderPairwise(data.pairwise)
            + renderTiers(data.by_tier, data.tier_order)
            + `<p class="lb-note">${data.totals.items_evaluated} suite prompts scored ·
               ${data.totals.unmeasurable_runs} run(s) unmeasurable and excluded ·
               ranking needs ${data.totals.min_shared_for_ranking}+ shared suites</p>`;
    } catch (e) {
        console.error(e);
        c.innerHTML = '<p class="loading">Error loading.</p>';
    }
}

// --- Criteria Approval ---
function showCriteriaApproval(taskId, criteria) {
    currentTaskId = taskId;
    currentCriteria = criteria;
    showView('criteria');
    renderCriteriaEditor();
}

function renderCriteriaEditor() {
    const c = document.getElementById('criteria-editor');
    c.innerHTML = currentCriteria.map((cr, i) => `
        <div class="criterion-edit">
            <button class="ce-remove" data-idx="${i}">&times;</button>
            <div class="ce-header">
                <input type="text" class="ce-id" value="${esc(cr.id)}" data-idx="${i}" data-field="id">
                <select data-idx="${i}" data-field="check_type">
                    <option value="scene_graph" ${cr.check_type==='scene_graph'?'selected':''}>scene_graph</option>
                    <option value="interaction" ${cr.check_type==='interaction'?'selected':''}>interaction</option>
                    <option value="visual" ${cr.check_type==='visual'?'selected':''}>visual</option>
                </select>
            </div>
            <div><input type="text" value="${esc(cr.description)}" data-idx="${i}" data-field="description" placeholder="Description"></div>
            <div style="margin-top:0.3rem"><input type="text" value="${esc(cr.verification_hint||'')}" data-idx="${i}" data-field="verification_hint" placeholder="Verification hint (optional)"></div>
        </div>
    `).join('');
    c.querySelectorAll('.ce-remove').forEach(btn => btn.addEventListener('click', () => { currentCriteria.splice(+btn.dataset.idx, 1); renderCriteriaEditor(); }));
    c.querySelectorAll('[data-field]').forEach(el => el.addEventListener('change', () => { currentCriteria[+el.dataset.idx][el.dataset.field] = el.value; }));
}
function addCriterion() { currentCriteria.push({id:`c_${Date.now()}`,description:'',check_type:'visual',verification_hint:''}); renderCriteriaEditor(); }

async function approveCriteria() {
    const btn = document.getElementById('approve-btn'); btn.disabled = true;
    try {
        await fetch(`${API}/api/eval/${currentTaskId}/approve-criteria`, {
            method:'POST', headers:{'Content-Type':'application/json'},
            body: JSON.stringify({criteria: currentCriteria}),
        });
        showResults(currentTaskId);
    } catch(e) { alert('Failed: '+e.message); }
    finally { btn.disabled = false; }
}

// --- Results ---
const STAGES = ['generating_criteria','awaiting_approval','running','judging','completed'];

function updateProgress(status) {
    const bar = document.getElementById('progress-bar');
    const idx = STAGES.indexOf(status);
    if (idx < 0 || status === 'completed' || status === 'failed') { bar.classList.add('hidden'); return; }
    bar.classList.remove('hidden');
    bar.querySelector('.progress-fill').style.width = ((idx + 1) / STAGES.length * 100) + '%';
    bar.querySelectorAll('.stage').forEach((el, i) => {
        el.classList.remove('active', 'done');
        if (i < idx) el.classList.add('done');
        else if (i === idx) el.classList.add('active');
    });
}

async function showResults(taskId) {
    currentTaskId = taskId;
    judgeLog = {};
    modelOutput = {};
    showView('results');
    try {
        const resp = await fetch(`${API}/api/eval/${taskId}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const task = await resp.json();

        document.getElementById('results-title').textContent = task.display_title || (task.prompt.length > 100 ? task.prompt.slice(0, 100) + '...' : task.prompt);
        const statusEl = document.getElementById('results-status');
        statusEl.textContent = task.status.replace(/_/g,' ');
        statusEl.className = `status-badge status-${task.status}`;
        updateProgress(task.status);

        if (task.status === 'awaiting_approval' && task.criteria) { showCriteriaApproval(taskId, task.criteria); return; }

        const criteriaEl = document.getElementById('criteria-display');
        if (task.criteria?.length) {
            criteriaEl.innerHTML = `<h3>Criteria (${task.criteria.length})</h3>` + task.criteria.map(c => `<div class="criterion-item"><span class="criterion-type type-${c.check_type}">${c.check_type}</span>${esc(c.description)}</div>`).join('');
        } else criteriaEl.innerHTML = '';

        renderRuns(task);
        if (!['completed','failed'].includes(task.status)) subscribeStream(taskId);
    } catch (e) {
        document.getElementById('runs-comparison').innerHTML = `<div class="run-error">Failed to load: ${esc(e.message)}</div>`;
    }
}

function renderRuns(task) {
    const el = document.getElementById('runs-comparison');
    el.dataset.taskCreated = task.created_at;
    el.innerHTML = task.runs.map(run => {
        const sc = run.score===null?'':run.score>=0.7?'score-high':run.score>=0.4?'score-mid':'score-low';
        const scoreText = run.score!==null?`${Math.round(run.score*100)}%`:'-';

        // Preview or error or live output
        let preview = '';
        if (run.status === 'completed') {
            preview = `<div class="preview-wrapper" id="pw-${run.id}">
                <div class="preview-placeholder">
                    <button class="btn-load-preview" data-task="${task.id}" data-run="${run.id}">▶ Load Preview</button>
                    <span class="preview-hint">Game not loaded yet (saves browser resources)</span>
                </div>
                <button class="fullscreen-btn" data-task="${task.id}" data-run="${run.id}" title="Open in new tab to play">⛶ Play</button>
            </div>`;
        } else if (run.status === 'running') {
            const lines = modelOutput[run.id] || [];
            const output = lines.slice(-15).map(l => esc(l)).join('\n');
            const lineCount = lines.length;
            preview = `<div class="live-output">
                <div class="live-header"><span class="pulse-dot"></span> Agent Output (live) — ${lineCount} lines</div>
                <pre class="live-pre">${output || 'Starting agent... (output may take 10-30s to appear)'}</pre>
            </div>`;
        } else if (run.status === 'pending') {
            preview = `<div class="run-status" style="color:#888">⏳ Queued — waiting for slot</div>`;
        } else if (run.status === 'cancelled') {
            preview = `<div class="run-status" style="color:#f44336">✕ Cancelled</div>`;
        } else if (run.error) {
            preview = `<div class="run-error">${esc(run.error)}</div>`;
        } else {
            preview = `<div class="run-status">${run.status}</div>`;
        }

        const vf = run.metrics?.visual_floor;
        const vfChip = vf && vf.tier ? (() => {
            const garish = (vf.notes || []).some(n => n.startsWith('GARISH'));
            const icon = vf.tier === 'anchor-class' ? '⚓' : vf.tier === 'sub-floor' ? '⚠' : '✓';
            const tip = `visual floor: ${vf.tier} (advisory — not scored)\ncolors: ${vf.distinct_colors} · edge: ${vf.edge_density} · dark: ${vf.dark_frac} · ground luma: ${vf.ground_luma}`
                + ((vf.notes || []).length ? `\n${vf.notes.join('\n')}` : '');
            return `<span class="vf-badge vf-${vf.tier}" title="${esc(tip)}">${icon} ${vf.tier}${garish ? ' ·garish?' : ''}</span>`;
        })() : '';
        const gc = run.generation_config || {};
        const generationChips = [
            gc.max_tokens !== undefined ? `max tokens: ${gc.max_tokens}` : '',
            gc.temperature !== undefined ? `temp: ${gc.temperature}` : '',
            gc.concurrency > 1 ? `concurrency: ${gc.concurrency}` : '',
        ].filter(Boolean);
        const generationSummary = generationChips.length
            ? `<div class="generation-config">${generationChips.map(v => `<span>${esc(v)}</span>`).join('')}</div>`
            : '<div class="generation-config"><span>model defaults</span></div>';
        const metrics = run.metrics ? `<div class="run-metrics">${vfChip}<span>Tools: ${run.metrics.tool_calls}</span><span>Time: ${run.generation_time_ms?(run.generation_time_ms/1000).toFixed(1)+'s':'-'}</span><span>Files: ${run.files_created?.length||0}</span></div>` : '';

        // Action buttons
        let actions = '<div class="run-actions">';
        if (run.status === 'running') {
            actions += `<button class="btn-cancel" data-task="${task.id}" data-run="${run.id}">✕ Cancel</button>`;
        }
        if (run.status === 'failed' || run.status === 'cancelled') {
            actions += `<button class="btn-continue" data-task="${task.id}" data-run="${run.id}">↻ Retry / Continue</button>`;
        }
        if (run.status === 'completed') {
            actions += `<button class="btn-continue" data-task="${task.id}" data-run="${run.id}">Improve</button>`;
        }
        actions += `<button class="btn-folder" data-task="${task.id}" data-run="${run.id}">📁 Folder</button>`;
        actions += '</div>';

        const judgeHtml = run.judge_results.map(jr => {
            const conf = jr.confidence !== null ? `<span class="judge-confidence">${(jr.confidence*100).toFixed(0)}%</span>` : '';
            // Fusion audit badges: disputed = deterministic channel and LLM disagreed
            // (human spot-check material); det = which channel decided the verdict.
            const det = jr.deterministic_verdict
                ? `<span style="font-size:0.62rem;padding:0.05rem 0.3rem;border-radius:3px;margin-left:0.3rem;background:${jr.deterministic_verdict==='FAIL'?'#622':'#262'};color:#ddd" title="deterministic verdict">det:${esc(jr.deterministic_verdict)}</span>` : '';
            const disp = jr.disputed
                ? `<span style="font-size:0.62rem;padding:0.05rem 0.3rem;border-radius:3px;margin-left:0.3rem;background:#850;color:#fda" title="LLM 与确定性通道结论相反 — 人审抽检对象">disputed</span>` : '';
            const tm = (jr.fusion && jr.fusion.telemetry_mismatches && jr.fusion.telemetry_mismatches.length)
                ? `<span style="font-size:0.62rem;padding:0.05rem 0.3rem;border-radius:3px;margin-left:0.3rem;background:#606;color:#fcf" title="telemetry mismatch — 遥测被判不可信">telemetry⚠</span>` : '';
            return `<div class="judge-item">
                <span class="${jr.passed?'judge-pass':'judge-fail'}">${jr.passed?'PASS':'FAIL'}${conf}</span>
                <div><div>${esc(jr.criterion_description)}${det}${disp}${tm}</div>${jr.judge_reasoning?`<div class="judge-reasoning">${esc(jr.judge_reasoning)}</div>`:''}</div>
            </div>`;
        }).join('');

        const evidenceHtml = run.status==='completed' ? `<span class="evidence-toggle" data-task="${task.id}" data-run="${run.id}">Show Evidence</span><div class="evidence-panel hidden" id="ev-${run.id}"></div>` : '';

        const logEntries = judgeLog[run.id] || [];
        const logHtml = logEntries.length ? `<div class="judge-log"><h4>Judge Actions</h4>${logEntries.map(renderJudgeStep).join('')}</div>` : '';
        const filesHtml = run.files_created?.length ? `<details class="run-files"><summary>Files (${run.files_created.length})</summary>${run.files_created.map(f=>`<div>${esc(f)}</div>`).join('')}</details>` : '';

        // Track run start time (for page refresh case where SSE event was missed)
        if (run.status === 'running' && !runStartTimes[run.id]) {
            runStartTimes[run.id] = new Date().toISOString();
        }
        const runStart = runStartTimes[run.id] || task.created_at;
        const elapsedHtml = run.status === 'running' ? `<span class="elapsed-timer" data-start="${runStart}" style="font-size:0.75rem;color:#4a9eff;margin-left:0.5rem">0s</span>` : '';
        const statusDot = run.status === 'running' ? '<span class="pulse-dot"></span> ' : '';

        return `<div class="run-card" id="run-${run.id}">
            <div class="run-card-header"><h3>${statusDot}${esc(run.display_name)}${elapsedHtml}</h3><span class="score-badge ${sc}">${scoreText}</span></div>
            ${preview}
            <div class="run-details">${generationSummary}${metrics}${actions}${judgeHtml}${evidenceHtml}${logHtml}${filesHtml}</div>
        </div>`;
    }).join('');

    // Bind action buttons
    el.querySelectorAll('.fullscreen-btn').forEach(btn => btn.addEventListener('click', () => {
        window.open(previewUrl(`/sandbox/${btn.dataset.task}/${btn.dataset.run}/index.html`), '_blank', 'noopener');
    }));
    el.querySelectorAll('.iframe-overlay').forEach(overlay => overlay.addEventListener('click', () => {
        const iframe = document.getElementById(`iframe-${overlay.dataset.run}`);
        if (iframe) { iframe.focus(); iframe.contentWindow?.focus(); }
        overlay.style.display = 'none';
    }));
    el.querySelectorAll('.btn-load-preview').forEach(btn => btn.addEventListener('click', () => {
        const wrap = document.getElementById(`pw-${btn.dataset.run}`);
        const ph = wrap?.querySelector('.preview-placeholder');
        if (!ph) return;
        const iframe = document.createElement('iframe');
        iframe.className = 'run-preview';
        iframe.id = `iframe-${btn.dataset.run}`;
        iframe.src = previewUrl(`/sandbox/${btn.dataset.task}/${btn.dataset.run}/index.html`);
        iframe.setAttribute('sandbox', 'allow-scripts');
        iframe.tabIndex = 0;
        const ov = document.createElement('div');
        ov.className = 'iframe-overlay';
        ov.dataset.run = btn.dataset.run;
        ov.textContent = 'Click to focus game (keyboard)';
        ov.addEventListener('click', () => {
            iframe.focus();
            iframe.contentWindow?.focus();
            ov.style.display = 'none';
        });
        ph.replaceWith(iframe, ov);
    }));
    el.querySelectorAll('.btn-cancel').forEach(btn => btn.addEventListener('click', async () => {
        btn.disabled = true; btn.textContent = 'Cancelling...';
        await fetch(`${API}/api/eval/${btn.dataset.task}/runs/${btn.dataset.run}/cancel`, {method:'POST'});
        // Refresh view after short delay
        setTimeout(() => showResults(btn.dataset.task), 1000);
    }));
    el.querySelectorAll('.btn-continue').forEach(btn => btn.addEventListener('click', async () => {
        btn.disabled = true; btn.textContent = 'Running...';
        await fetch(`${API}/api/eval/${btn.dataset.task}/runs/${btn.dataset.run}/continue`, {method:'POST'});
    }));
    el.querySelectorAll('.btn-folder').forEach(btn => btn.addEventListener('click', async () => {
        const resp = await fetch(`${API}/api/eval/${btn.dataset.task}/runs/${btn.dataset.run}/folder?open=true`);
        const data = await resp.json();
        if (data.exists) {
            btn.textContent = '✓ Opened';
            setTimeout(() => btn.textContent = '📁 Folder', 2000);
        } else {
            btn.textContent = 'Not found';
            setTimeout(() => btn.textContent = '📁 Folder', 2000);
        }
    }));
    el.querySelectorAll('.evidence-toggle').forEach(btn => btn.addEventListener('click', () => toggleEvidence(btn.dataset.task, btn.dataset.run, btn)));

    // Elapsed timer for running tasks
    if (window._elapsedTimer) clearInterval(window._elapsedTimer);
    const hasRunning = task.runs.some(r => r.status === 'running');
    if (hasRunning) {
        window._elapsedTimer = setInterval(() => {
            document.querySelectorAll('.run-card').forEach(card => {
                const timerEl = card.querySelector('.elapsed-timer');
                if (!timerEl) return;
                const startStr = timerEl.dataset.start;
                if (!startStr) return;
                const elapsed = Math.floor((Date.now() - new Date(startStr).getTime()) / 1000);
                const m = Math.floor(elapsed / 60);
                const s = elapsed % 60;
                timerEl.textContent = m > 0 ? `${m}m ${s}s` : `${s}s`;
            });
        }, 1000);
    }
}

function toggleEvidence(taskId, runId, el) {
    const panel = document.getElementById(`ev-${runId}`);
    if (panel.classList.contains('hidden')) {
        panel.classList.remove('hidden');
        el.textContent = 'Hide Evidence';
        panel.innerHTML = '<p class="loading">Loading...</p>';
        Promise.all([
            fetch(`/judge-evidence/${taskId}/${runId}/verdict.json`).then(r=>r.ok?r.json():null).catch(()=>null),
            fetch(`/judge-evidence/${taskId}/${runId}/scene_info.json`).then(r=>r.ok?r.json():null).catch(()=>null),
        ]).then(([verdict, sceneInfo]) => {
            let html = '<div>';
            ['initial','after_1s','after_wasd'].forEach(s => {
                html += `<img src="/judge-evidence/${taskId}/${runId}/screenshots/${runId}_${s}.png" onerror="this.style.display='none'" title="${s}">`;
            });
            html += '</div>';
            if (verdict) html += `<h4 style="margin-top:0.5rem;font-size:0.75rem;color:#888">Verdict</h4><pre>${esc(JSON.stringify(verdict,null,2))}</pre>`;
            if (sceneInfo) html += `<h4 style="margin-top:0.5rem;font-size:0.75rem;color:#888">Scene Info</h4><pre>${esc(JSON.stringify(sceneInfo,null,2).slice(0,2000))}</pre>`;
            panel.innerHTML = html;
        });
    } else {
        panel.classList.add('hidden');
        el.textContent = 'Show Evidence';
    }
}

function renderJudgeStep(e) {
    let c = '';
    if (e.action==='judge') c = `<span class="${e.passed?'judge-pass':'judge-fail'}">${e.passed?'PASS':'FAIL'}</span> [${esc(e.criterion_id)}] ${esc((e.reasoning||'').slice(0,80))}`;
    else if (e.action==='evaluate_js') c = `<code>JS</code> ${esc(JSON.stringify(e.args).slice(0,60))}`;
    else if (e.action==='keyboard') c = `Key <kbd>${esc(e.args?.key||'')}</kbd>`;
    else if (e.action==='collecting_evidence') c = 'Collecting evidence...';
    else if (e.action==='starting_judge_agent') c = 'Starting judge agent...';
    else if (e.action==='judge_agent_done') c = `Judge done: ${esc(e.detail||'')}`;
    else c = `${esc(e.action)} ${esc(JSON.stringify(e.args||{}).slice(0,50))}`;
    return `<div class="judge-step">[${e.step}] ${c}</div>`;
}

let sseRetries = 0;
const runStartTimes = {};

function subscribeStream(taskId) {
    if (eventSource) eventSource.close();
    eventSource = new EventSource(`${API}/api/eval/${taskId}/stream`);
    sseRetries = 0;

    eventSource.onmessage = (e) => {
        sseRetries = 0;
        const d = JSON.parse(e.data);
        if (d.phase==='awaiting_approval') { eventSource.close(); showCriteriaApproval(taskId, d.criteria); }
        else if (d.phase==='completed'||d.phase==='failed') { eventSource.close(); showResults(taskId); loadTasks(); }
        else if (d.phase==='model_output') {
            // Live output from running model
            if (!modelOutput[d.run_id]) modelOutput[d.run_id] = [];
            modelOutput[d.run_id].push(d.line);
            // Update the live output panel
            const card = document.getElementById(`run-${d.run_id}`);
            if (card) {
                const pre = card.querySelector('.live-pre');
                if (pre) {
                    const lines = modelOutput[d.run_id].slice(-15);
                    pre.textContent = lines.join('\n');
                    pre.scrollTop = pre.scrollHeight;
                }
            }
        }
        else if (d.phase==='judge_step') {
            if (!judgeLog[d.run_id]) judgeLog[d.run_id]=[];
            judgeLog[d.run_id].push(d);
            const card = document.getElementById(`run-${d.run_id}`);
            if (card) {
                let log = card.querySelector('.judge-log');
                if (!log) { log=document.createElement('div'); log.className='judge-log'; log.innerHTML='<h4>Judge Actions (live)</h4>'; card.querySelector('.run-details').appendChild(log); }
                log.insertAdjacentHTML('beforeend', renderJudgeStep(d));
                log.scrollTop = log.scrollHeight;
            }
        } else if (d.phase==='model_done') {
            // Refresh the whole view to show updated status
            fetch(`${API}/api/eval/${taskId}`).then(r=>r.json()).then(t=>{ renderRuns(t); });
        } else if (d.phase==='model_running') {
            // Record when this run actually started executing
            if (!runStartTimes[d.run_id]) runStartTimes[d.run_id] = new Date().toISOString();
            fetch(`${API}/api/eval/${taskId}`).then(r=>r.json()).then(t=>{ renderRuns(t); });
        } else if (d.phase!=='heartbeat') {
            updateProgress(d.phase);
            fetch(`${API}/api/eval/${taskId}`).then(r=>r.json()).then(t=>{
                renderRuns(t);
                const s=document.getElementById('results-status'); s.textContent=t.status.replace(/_/g,' '); s.className=`status-badge status-${t.status}`;
            });
        }
    };
    eventSource.onerror = () => {
        eventSource.close();
        if (sseRetries < 3) { sseRetries++; setTimeout(() => subscribeStream(taskId), Math.min(1000 * Math.pow(2, sseRetries), 8000)); }
    };
}

// --- Form ---
document.getElementById('eval-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const seed = exportState().handoffSeed;
    const prompt = document.getElementById('prompt').value.trim();
    if (!seed && !prompt) return;
    // Read from multi-row picker
    const rowEls = document.querySelectorAll('#harness-rows .harness-row');
    const pairs = Array.from(rowEls).map(row => {
        const sel = row.querySelector('.hr-select');
        const label = row.querySelector('.hr-label').value.trim();
        return {
            harness_id: sel.value,
            display_name: label || sel.options[sel.selectedIndex].dataset.display || sel.value,
            max_tokens: optionalNumber(row, '.hr-max-tokens', v => parseInt(v)),
            temperature: optionalNumber(row, '.hr-temperature', v => parseFloat(v)),
        };
    });
    if (!pairs.length) { alert('Add at least one model'); return; }
    const body = {
        // A version-backed evaluation is defined by its frozen source; the server rejects a prompt alongside it.
        ...(seed ? {authoring_export_version_id: seed.versionId} : {prompt}),
        harness_pairs: pairs,
        judge_model: document.getElementById('judge-model').value,
        judge_harness: document.getElementById('judge-harness').value,
        cli_timeout: parseInt(document.getElementById('cli-timeout').value) || null,
        judge_timeout: parseInt(document.getElementById('judge-timeout').value) || null,
    };
    const btn = document.getElementById('submit-btn'); btn.disabled=true; btn.textContent='Creating...';
    try {
        const resp = await fetch(`${API}/api/eval`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
        if (!resp.ok) { const err = await resp.json(); throw new Error(err.detail || 'Failed'); }
        const task = await resp.json();
        if (seed) { exportState().handoffSeed = null; renderNewEvalVersionContext(); }
        judgeLog = {}; modelOutput = {};
        showResults(task.id);
        subscribeStream(task.id);
        loadTasks();
    } catch(e) { alert('Failed: '+e.message); }
    finally { btn.disabled=false; btn.textContent='Start Evaluation'; }
});

document.getElementById('back-btn').addEventListener('click', () => { showView('tasks'); });
document.getElementById('add-criterion-btn').addEventListener('click', addCriterion);
document.getElementById('approve-btn').addEventListener('click', approveCriteria);

function esc(s) { if(!s) return ''; return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }

// --- Long-Horizon change experiments (per-round playable artifacts + scores) ---
const TURN_LABEL = { build: '构建', add: '加需求', modify: '改需求', remove: '撤需求' };
const GROUP_LABEL = { new: '新增', regression: '回归', absence: '缺席' };
const expScoreClass = v => (v === null || v === undefined) ? 'none' : v >= 0.7 ? 'high' : v >= 0.4 ? 'mid' : 'low';
const expPct = v => (v === null || v === undefined) ? '—' : `${Math.round(v * 100)}%`;
const fmtDur = ms => !ms ? '—' : ms >= 60000 ? `${(ms / 60000).toFixed(1)}min` : `${Math.round(ms / 1000)}s`;

function expBars(scores, nTurns, clickable) {
    const bars = scores.map((s, i) => {
        const h = (s === null || s === undefined) ? 4 : Math.max(4, Math.round(s * 34));
        return `<div class="exp-bar-wrap" ${clickable ? `data-cp="${i + 1}"` : ''} title="第${i + 1}轮：${s === null || s === undefined ? '未判分' : Math.round(s * 100) + '%'}">
            <div class="exp-bar ${expScoreClass(s)}" style="height:${h}px"></div>
            <span class="exp-bar-label">${i + 1}</span>
        </div>`;
    });
    for (let i = scores.length; i < nTurns; i++) {
        bars.push(`<div class="exp-bar-wrap" title="第${i + 1}轮：未跑">
            <div class="exp-bar pending" style="height:4px"></div>
            <span class="exp-bar-label">${i + 1}</span>
        </div>`);
    }
    return `<div class="exp-bars">${bars.join('')}</div>`;
}

async function loadExperiments() {
    const c = document.getElementById('exp-list');
    c.innerHTML = '<p class="loading">Loading...</p>';
    try {
        const exps = await (await fetch(`${API}/api/experiments`)).json();
        if (!exps.length) {
            c.innerHTML = '<p class="loading">还没有长程实验产物（probe_longhorizon/artifacts/change_exp_*/report.json）。</p>';
            return;
        }
        c.innerHTML = exps.map(e => {
            const traj = e.trajectory || {};
            const chips = [
                `<span class="exp-chip" title="harness">${esc(e.harness || '?')}</span>`,
                e.stalled ? '<span class="exp-chip warn" title="连续 2 轮无新增通过且回归净退步">停滞</span>' : '',
                e.full_rewrites ? `<span class="exp-chip warn" title="相似度 < 0.5 的轮数">整体重写×${e.full_rewrites}</span>` : '',
            ].filter(Boolean).join('');
            return `<div class="exp-card" data-suite="${esc(e.suite_id)}">
                <div class="exp-card-main">
                    <div class="exp-card-title">${esc(e.name)} <span class="lb-sub">${esc(e.suite_id)}</span></div>
                    <div class="exp-card-meta">
                        <span class="status-badge status-${e.status}">${e.status}</span>
                        <span>${e.n_checkpoints}/${e.n_turns} 轮</span>
                        ${chips}
                        <span class="lb-sub">${e.updated_at ? new Date(e.updated_at).toLocaleString() : ''}</span>
                    </div>
                </div>
                ${expBars(e.per_checkpoint, e.n_turns, false)}
                <div class="exp-card-scores">
                    <div><span class="lb-sub">轨迹均分</span> <span class="lb-score ${expScoreClass(traj.trajectory)}">${expPct(traj.trajectory)}</span></div>
                    <div><span class="lb-sub">终态分</span> <span class="lb-score ${expScoreClass(traj.final)}">${expPct(traj.final)}</span></div>
                </div>
            </div>`;
        }).join('');
        c.querySelectorAll('.exp-card').forEach(el =>
            el.addEventListener('click', () => showExperiment(el.dataset.suite)));
    } catch (e) {
        console.error(e);
        c.replaceChildren();
        const error = document.createElement('p');
        error.className = 'draft-error';
        error.textContent = '无法加载“实验历史”。你仍可切换到另一个模式。';
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = '重新加载当前模式';
        retry.addEventListener('click', loadExperiments);
        c.append(error, retry);
    }
}

function renderExpJudge(rows) {
    if (!rows || !rows.length) return '';
    return rows.map(jr => {
        const na = jr.evidence_type === 'not_evaluated';
        const verdict = na ? '<span class="judge-na">n/a</span>'
            : `<span class="${jr.passed ? 'judge-pass' : 'judge-fail'}">${jr.passed ? 'PASS' : 'FAIL'}${jr.confidence !== null && jr.confidence !== undefined ? `<span class="judge-confidence">${Math.round(jr.confidence * 100)}%</span>` : ''}</span>`;
        const grp = jr.group ? `<span class="group-badge grp-${jr.group}">${GROUP_LABEL[jr.group] || jr.group}</span>` : '';
        const det = jr.deterministic_verdict
            ? `<span class="mini-chip" style="background:${jr.deterministic_verdict === 'FAIL' ? '#622' : '#262'}" title="deterministic verdict">det:${esc(jr.deterministic_verdict)}</span>` : '';
        const disp = jr.disputed ? '<span class="mini-chip" style="background:#850;color:#fda" title="LLM 与确定性通道结论相反 — 人审抽检对象">disputed</span>' : '';
        const tm = jr.telemetry_mismatches ? '<span class="mini-chip" style="background:#606;color:#fcf" title="telemetry mismatch — 遥测被判不可信">telemetry⚠</span>' : '';
        const desc = jr.description || jr.criterion_id;
        return `<div class="judge-item">
            ${verdict}
            <div><div>${grp}<code class="judge-cid">${esc(jr.criterion_id)}</code> ${esc(desc)}${det}${disp}${tm}</div>
            ${jr.judge_reasoning ? `<div class="judge-reasoning">${esc(jr.judge_reasoning)}</div>` : ''}</div>
        </div>`;
    }).join('');
}

function renderExpRound(cp) {
    const sc = cp.score || null;
    const scoreBadge = cp.judge_unmeasurable
        ? '<span class="score-badge score-low" title="判官不可测，非模型得分">?</span>'
        : `<span class="score-badge ${expScoreClass(sc && sc.score)}">${expPct(sc && sc.score)}</span>`;
    const parts = sc ? [
        sc.new !== null && sc.new !== undefined ? `新增 ${expPct(sc.new)}` : null,
        sc.reg !== null && sc.reg !== undefined ? `回归 ${expPct(sc.reg)}` : null,
        sc.rem !== null && sc.rem !== undefined ? `缺席 ${expPct(sc.rem)}` : null,
    ].filter(Boolean).map(t => `<span class="exp-chip">${t}</span>`).join('') : '';

    const warn = [
        cp.full_rewrite ? `<span class="exp-chip warn" title="与上一轮相似度 ${cp.index_similarity ?? '?'} < 0.5，判定为整体重写">⚠ 整体重写</span>` : '',
        cp.stalled ? '<span class="exp-chip warn">⚠ 停滞</span>' : '',
    ].filter(Boolean).join('');

    const banner = cp.chain_aborted
        ? `<div class="exp-banner err">本轮生成失败，实验中止：${esc(cp.abort_reason || '')}</div>`
        : cp.judge_unmeasurable
            ? `<div class="exp-banner warn">判官不可测（不计分，非模型失败）：${esc(cp.judge_unmeasurable)}</div>` : '';

    // Playable snapshot of THIS round (falls back to a hint when the file is gone)
    const play = cp.artifact_url
        ? `<div class="preview-wrapper" id="exp-pw-${cp.checkpoint}">
            <div class="preview-placeholder">
                <button class="btn-load-preview exp-load" data-url="${esc(previewUrl(cp.artifact_url))}" data-cp="${cp.checkpoint}">▶ 加载第 ${cp.checkpoint} 轮版本</button>
                <span class="preview-hint">每轮快照独立可玩（点击加载，省浏览器资源）</span>
            </div>
            <button class="fullscreen-btn exp-open" data-url="${esc(previewUrl(cp.artifact_url))}" title="新标签页打开试玩">⛶ Play</button>
        </div>`
        : '<div class="run-status">本轮无产物快照</div>';

    const shots = (cp.screenshots || []).length
        ? `<div class="exp-shots">${cp.screenshots.map(u => {
            const name = u.split('/').pop().replace(/^cp\d+_/, '').replace(/\.png$/, '');
            return `<a href="${esc(u)}" target="_blank" title="${esc(name)}"><img src="${esc(u)}" loading="lazy" alt="${esc(name)}"><span>${esc(name)}</span></a>`;
        }).join('')}</div>` : '';

    const gen = cp.generation || {};
    const meta = [
        `生成 ${fmtDur(gen.total_time_ms)}${gen.attempts > 1 ? `（${gen.attempts} 次尝试）` : ''}`,
        cp.smoke && cp.smoke.frames !== null && cp.smoke.frames !== undefined ? `smoke ${cp.smoke.alive ? '✓' : '✗'} ${cp.smoke.frames}帧` : null,
        cp.index_bytes ? `index.html ${(cp.index_bytes / 1024).toFixed(1)}KB` : null,
        cp.git_sha ? `commit ${cp.git_sha}` : null,
        cp.index_similarity !== null && cp.index_similarity !== undefined ? `相似度 ${cp.index_similarity}` : null,
    ].filter(Boolean).map(t => `<span>${esc(t)}</span>`).join('');

    const absDet = (cp.absence || []).filter(a =>
        !(cp.judge || []).some(j => j.criterion_id === `absent:${a.assertion_id}`));
    const absHtml = absDet.length ? `<div class="exp-abs"><h4>缺席检查（确定性）</h4>${absDet.map(a =>
        `<div class="judge-item"><span class="${a.verdict === 'PASS' ? 'judge-pass' : 'judge-fail'}">${esc(a.verdict)}</span>
         <div><code class="judge-cid">${esc(a.assertion_id)}</code>${a.reason ? ` <span class="lb-sub">${esc(a.reason)}</span>` : ''}</div></div>`).join('')}</div>` : '';

    const links = [
        cp.prompt_url ? `<a class="exp-link" href="${esc(previewUrl(cp.prompt_url))}" target="_blank" rel="noopener">本轮提示词</a>` : null,
        `<a class="exp-link" href="${esc(cp.evidence_base)}/verdict.json" target="_blank">verdict.json</a>`,
        `<a class="exp-link" href="${esc(cp.evidence_base)}/scene_info.json" target="_blank">scene_info.json</a>`,
    ].filter(Boolean).join(' · ');

    const js = cp.judge_summary;
    return `<div class="round-card" id="exp-round-${cp.checkpoint}">
        <div class="round-header">
            <div class="round-title">
                <span class="round-no">第 ${cp.checkpoint} 轮</span>
                <span class="turn-badge turn-${esc(cp.turn_type)}">${TURN_LABEL[cp.turn_type] || esc(cp.turn_type)}</span>
                <code class="lb-sub">${esc(cp.turn_id)}</code>
                ${warn}
            </div>
            <div class="round-score">${parts}${scoreBadge}</div>
        </div>
        ${banner}
        <div class="round-body">
            <div class="round-left">
                ${play}
                ${cp.message ? `<div class="round-message"><span class="lb-sub">本轮用户消息</span>${esc(cp.message)}</div>` : ''}
                <div class="run-metrics" style="margin-top:0.6rem">${meta}</div>
                ${cp.diff_stat ? `<details class="run-files"><summary>本轮 diff</summary><pre class="exp-pre">${esc(cp.diff_stat)}</pre></details>` : ''}
                <div style="margin-top:0.4rem">${links}</div>
            </div>
            <div class="round-right">
                ${js ? `<h4 class="round-judge-h">判分 ${js.passed}/${js.judged} 通过${js.not_evaluated ? `（${js.not_evaluated} 未判）` : ''}</h4>` : ''}
                ${renderExpJudge(cp.judge)}
                ${absHtml}
                ${shots}
            </div>
        </div>
    </div>`;
}

async function showExperiment(suiteId) {
    showView('expdetail');
    document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === 'longhorizon'));
    const summary = document.getElementById('exp-summary');
    const rounds = document.getElementById('exp-rounds');
    summary.innerHTML = '<p class="loading">Loading...</p>';
    rounds.innerHTML = '';
    try {
        const e = await (await fetch(`${API}/api/experiments/${encodeURIComponent(suiteId)}`)).json();
        document.getElementById('exp-title').textContent = e.name || suiteId;
        const st = document.getElementById('exp-status');
        st.textContent = e.status;
        st.className = `status-badge status-${e.status}`;

        const traj = e.trajectory || {};
        summary.innerHTML = `<div class="exp-summary-box">
            <div class="exp-summary-scores">
                <div><span class="lb-sub">轨迹均分（每轮均值）</span><div class="lb-score ${expScoreClass(traj.trajectory)} exp-big">${expPct(traj.trajectory)}</div></div>
                <div><span class="lb-sub">终态分（最后一轮）</span><div class="lb-score ${expScoreClass(traj.final)} exp-big">${expPct(traj.final)}</div></div>
                <div class="exp-progression">${expBars(e.per_checkpoint, e.n_turns, true)}<span class="lb-sub">每轮得分 · 点击跳转</span></div>
            </div>
            <div class="exp-card-meta" style="margin-top:0.6rem">
                <span class="exp-chip" title="被测 harness">${esc(e.harness || '?')}</span>
                <span class="exp-chip" title="判官 harness">judge: ${esc(e.judge_harness || '?')}</span>
                ${e.stalled ? '<span class="exp-chip warn">停滞</span>' : ''}
                ${e.full_rewrites ? `<span class="exp-chip warn">整体重写×${e.full_rewrites}</span>` : ''}
                <a class="exp-link" href="${esc(previewUrl(e.final_sandbox_url))}" target="_blank" rel="noopener">最终工作区（live）</a>
                <span class="lb-sub">${e.updated_at ? new Date(e.updated_at).toLocaleString() : ''}</span>
            </div>
        </div>`;

        const done = e.checkpoints.map(cp => renderExpRound(cp)).join('');
        const pendingTurns = e.turns.slice(e.checkpoints.length).map((t, i) => `
            <div class="round-card pending-round">
                <div class="round-header">
                    <div class="round-title">
                        <span class="round-no">第 ${e.checkpoints.length + i + 1} 轮</span>
                        <span class="turn-badge turn-${esc(t.type)}">${TURN_LABEL[t.type] || esc(t.type)}</span>
                        <code class="lb-sub">${esc(t.id)}</code>
                        <span class="lb-sub">${e.status === 'running' ? '未跑到' : '未执行'}</span>
                    </div>
                </div>
                ${t.message ? `<div class="round-message" style="margin:0.6rem 1rem 1rem">${esc(t.message)}</div>` : ''}
            </div>`).join('');
        rounds.innerHTML = done + pendingTurns;

        // Bind: load-in-place iframe, open-in-tab, progression jump
        rounds.querySelectorAll('.exp-load').forEach(btn => btn.addEventListener('click', () => {
            const wrap = document.getElementById(`exp-pw-${btn.dataset.cp}`);
            const ph = wrap?.querySelector('.preview-placeholder');
            if (!ph) return;
            const iframe = document.createElement('iframe');
            iframe.className = 'run-preview';
            iframe.src = btn.dataset.url;
            iframe.setAttribute('sandbox', 'allow-scripts allow-pointer-lock');
            iframe.tabIndex = 0;
            const ov = document.createElement('div');
            ov.className = 'iframe-overlay';
            ov.textContent = '点击聚焦游戏（键盘输入）';
            ov.addEventListener('click', () => { iframe.focus(); iframe.contentWindow?.focus(); ov.style.display = 'none'; });
            ph.replaceWith(iframe, ov);
        }));
        rounds.querySelectorAll('.exp-open').forEach(btn => btn.addEventListener('click', () => window.open(btn.dataset.url, '_blank', 'noopener')));
        summary.querySelectorAll('.exp-bar-wrap[data-cp]').forEach(el => el.addEventListener('click', () => {
            document.getElementById(`exp-round-${el.dataset.cp}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }));
    } catch (err) {
        console.error(err);
        summary.innerHTML = `<div class="run-error">Failed to load: ${esc(err.message)}</div>`;
    }
}

document.getElementById('exp-back-btn').addEventListener('click', () => showView('longhorizon'));

// --- Benchmark Suites ---
let currentSuite = null;
let suiteModelRowId = 0;

async function loadSuites() {
    try {
        const resp = await fetch(`${API}/api/suites`);
        const suites = await resp.json();
        const sel = document.getElementById('suite-select');
        const ADM_TAGS = { admitted_longhorizon: ' ✅A', admission_pending: ' 🟡', admission_blocked: ' ❌', stale: ' ⏳' };
        sel.innerHTML = '<option value="">-- Choose a suite --</option>' +
            suites.map(s => `<option value="${s.id}">${esc(s.name)} — ${s.prompt_count} prompts${ADM_TAGS[s.admission_status] || ''}</option>`).join('');
        sel.onchange = () => {
            if (sel.value) loadSuiteDetail(sel.value);
            else { currentSuite = null; hideSuiteUI(); }
        };
    } catch (e) { document.getElementById('suite-select').innerHTML = '<option>Failed to load</option>'; }
}

function hideSuiteUI() {
    ['suite-info','suite-prompts','suite-models-section'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.add('hidden');
        if (el) el.style.display = 'none';
    });
    document.getElementById('run-suite-btn').disabled = true;
    document.getElementById('suite-run-summary').textContent = '';
}

// Canonical admission verdict (probe_longhorizon/suite_admission.py) — read-only badge.
const ADM_COLORS = {
    admitted_longhorizon: '#2a7', admission_pending: '#b80',
    admission_blocked: '#d33', stale: '#c60', not_evaluated: '#666',
    generic_eval_ready: '#579',
};
const GATE_MARKS = { pass: '✅', warn: '🟡', fail: '❌', missing: '·', stale: '⏳', skipped: '·' };

function renderAdmission(adm) {
    if (!adm) return '';
    const color = ADM_COLORS[adm.status] || '#666';
    const badge = `<span style="background:${color};color:#fff;padding:0.15rem 0.5rem;border-radius:10px;font-size:0.72rem">${esc(adm.status)}</span>`;
    if (adm.status === 'not_evaluated') {
        return `<div style="margin-top:0.5rem">Admission: ${badge}
            <span style="font-size:0.7rem;color:#888;margin-left:0.4rem">${esc(adm.hint || '')}</span></div>`;
    }
    const gates = Object.entries(adm.gates || {}).map(([name, g]) =>
        `<span style="font-size:0.72rem;margin-right:0.6rem" title="${esc(g.overall || g.message || '')}">${GATE_MARKS[g.status] || '?'} ${esc(name)}</span>`
    ).join('');
    const targets = (adm.review_targets || []).map(t =>
        `<li style="font-size:0.74rem;color:${t.severity === 'error' ? '#d66' : '#b90'}">[${esc(t.severity)}] ${esc(t.kind)}: ${esc(t.message)}</li>`
    ).join('');
    return `<div style="margin-top:0.5rem;border-top:1px solid #333;padding-top:0.4rem">
        <div>Admission: ${badge} <span style="font-size:0.68rem;color:#777;margin-left:0.4rem">sha ${esc(adm.suite_sha1 || '?')} · ${esc((adm.generated_at || '').slice(0, 19))}</span></div>
        <div style="margin-top:0.3rem">${gates}</div>
        ${targets ? `<details style="margin-top:0.3rem"><summary style="cursor:pointer;font-size:0.74rem;color:#999">人工审点 ${(adm.review_targets || []).length} 条</summary><ul style="margin:0.3rem 0 0 1rem;padding:0">${targets}</ul></details>` : ''}
    </div>`;
}

async function loadSuiteDetail(suiteId) {
    try {
        const resp = await fetch(`${API}/api/suites/${suiteId}`);
        currentSuite = await resp.json();
        let admission = null;
        try {
            admission = await (await fetch(`${API}/api/suites/${suiteId}/admission`)).json();
        } catch (e) { /* admission surface is optional; suite UI must not break without it */ }

        // Suite info
        const info = document.getElementById('suite-info');
        info.classList.remove('hidden'); info.style.display = '';
        const assetNames = Object.keys(currentSuite.assets || {});
        info.innerHTML = `<h3>${esc(currentSuite.name)}</h3><p>${esc(currentSuite.description)}</p>
            ${assetNames.length ? `<div class="asset-list">Assets: ${assetNames.map(a => `<span>${esc(a)}</span>`).join('')}</div>` : ''}
            ${renderAdmission(admission)}`;

        // Prompt selection
        const promptsEl = document.getElementById('suite-prompts');
        promptsEl.classList.remove('hidden'); promptsEl.style.display = '';
        const listEl = document.getElementById('suite-prompt-list');
        listEl.innerHTML = currentSuite.prompts.map((p, i) => {
            const diff = p.difficulty || 'medium';
            const tags = (p.tags || []).slice(0, 4).map(t => `<span style="font-size:0.6rem;background:#222;padding:0.1rem 0.3rem;border-radius:2px;color:#888;margin-left:0.3rem">${esc(t)}</span>`).join('');
            return `<label style="cursor:pointer">
                <input type="checkbox" value="${esc(p.id)}" checked data-idx="${i}">
                <div>
                    <div style="font-size:0.82rem">${esc(p.text.slice(0, 120))}${p.text.length > 120 ? '...' : ''}</div>
                    <div style="margin-top:0.2rem"><span class="prompt-diff diff-${diff}">${diff}</span>${tags}</div>
                </div>
            </label>`;
        }).join('');

        // Select all / none
        document.getElementById('suite-select-all').onclick = () => {
            listEl.querySelectorAll('input').forEach(cb => cb.checked = true);
            updateSuiteSummary();
        };
        document.getElementById('suite-select-none').onclick = () => {
            listEl.querySelectorAll('input').forEach(cb => cb.checked = false);
            updateSuiteSummary();
        };
        listEl.querySelectorAll('input').forEach(cb => cb.addEventListener('change', updateSuiteSummary));

        // Model picker (multi-row)
        const modelsSection = document.getElementById('suite-models-section');
        modelsSection.classList.remove('hidden'); modelsSection.style.display = '';
        const modelRows = document.getElementById('suite-model-rows');
        modelRows.innerHTML = '';
        suiteModelRowId = 0;
        addSuiteModelRow();
        addSuiteModelRow();

        document.getElementById('suite-add-model').onclick = () => addSuiteModelRow();

        updateSuiteSummary();
    } catch (e) { console.error(e); }
}

function addSuiteModelRow(defaultId) {
    const rows = document.getElementById('suite-model-rows');
    if (!rows) return;
    const id = suiteModelRowId++;
    const available = harnesses.filter(h => h.available);
    const options = available.map(h => `<option value="${h.id}" data-display="${h.display_name}" ${h.id === defaultId ? 'selected' : ''}>${h.display_name}</option>`).join('');
    const row = document.createElement('div');
    row.className = 'harness-row';
    row.innerHTML = `
        <select class="hr-select">${options}</select>
        <input type="text" class="hr-label" placeholder="Label (optional)" style="width:100px">
        <label class="hr-param"><span>Max tokens</span><input type="number" class="hr-max-tokens"></label>
        <label class="hr-param"><span>Temp</span><input type="number" class="hr-temperature"></label>
        <label class="hr-param"><span>Conc</span><input type="number" class="hr-conc" value="1" min="1" max="20" step="1"></label>
        <button type="button" class="hr-remove">&times;</button>
    `;
    rows.appendChild(row);
    syncGenerationInputs(row, available.find(h => h.id === (defaultId || available[0]?.id)));
    row.querySelector('.hr-remove').addEventListener('click', () => {
        if (rows.children.length > 1) { row.remove(); updateSuiteSummary(); }
    });
    row.querySelector('.hr-select').addEventListener('change', e => {
        syncGenerationInputs(row, available.find(h => h.id === e.target.value));
        updateSuiteSummary();
    });
    row.querySelector('.hr-conc').addEventListener('change', updateSuiteSummary);
}

function updateSuiteSummary() {
    const promptChecks = document.querySelectorAll('#suite-prompt-list input[type="checkbox"]:checked');
    const modelRows = document.querySelectorAll('#suite-model-rows .harness-row');
    const pCount = promptChecks.length;
    const mCount = modelRows.length;
    const totalTasks = pCount * mCount;

    document.getElementById('suite-prompt-summary').textContent = `${pCount} prompt(s) selected`;
    document.getElementById('suite-run-summary').innerHTML = pCount > 0 && mCount > 0
        ? `Will create <strong style="color:#4a9eff">${pCount}</strong> prompt task(s) with ${mCount} model config(s) each — ${totalTasks} run(s) total`
        : '';
    document.getElementById('run-suite-btn').disabled = !(pCount > 0 && mCount > 0);
}

document.getElementById('run-suite-btn').addEventListener('click', async () => {
    if (!currentSuite) return;
    const btn = document.getElementById('run-suite-btn');
    btn.disabled = true; btn.textContent = 'Starting...';

    const promptChecks = document.querySelectorAll('#suite-prompt-list input[type="checkbox"]:checked');
    const promptIds = Array.from(promptChecks).map(c => c.value);
    if (!promptIds.length) { alert('Select at least one prompt'); btn.disabled = false; btn.textContent = 'Run Benchmark'; return; }

    const rowEls = document.querySelectorAll('#suite-model-rows .harness-row');
    const harnessPairs = Array.from(rowEls).map(row => {
        const sel = row.querySelector('.hr-select');
        const label = row.querySelector('.hr-label').value.trim();
        const conc = parseInt(row.querySelector('.hr-conc')?.value || '1');
        return {
            harness_id: sel.value,
            display_name: label || sel.options[sel.selectedIndex].dataset.display || sel.value,
            concurrency: conc,
            max_tokens: optionalNumber(row, '.hr-max-tokens', v => parseInt(v)),
            temperature: optionalNumber(row, '.hr-temperature', v => parseFloat(v)),
        };
    });
    if (!harnessPairs.length) { alert('Add at least one model'); btn.disabled = false; btn.textContent = 'Run Benchmark'; return; }

    const body = {
        suite_id: currentSuite.id,
        harness_pairs: harnessPairs,
        judge_model: document.getElementById('judge-model').value,
        judge_harness: document.getElementById('judge-harness').value,
        prompt_ids: promptIds,
        auto_approve: document.getElementById('suite-auto-approve').value === 'true',
    };

    try {
        const resp = await fetch(`${API}/api/suites/run`, {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
        });
        if (!resp.ok) { const err = await resp.json(); throw new Error(err.detail || 'Failed'); }
        const result = await resp.json();
        alert(`Started ${result.task_ids.length} prompt task(s) with ${harnessPairs.length} model config(s) each.\nCheck the Tasks tab to monitor.`);
        showView('tasks');
    } catch (e) { alert('Failed: ' + e.message); }
    finally { btn.disabled = false; btn.textContent = 'Run Benchmark'; }
});

// Init
(async () => {
    await loadRuntimeConfig();
    await Promise.all([loadHarnesses(), loadTasks()]);
})();
setInterval(() => {
    if (document.visibilityState === 'hidden') return;
    if (!document.getElementById('tasks-section').classList.contains('hidden')) loadTasks();
}, 5000);
