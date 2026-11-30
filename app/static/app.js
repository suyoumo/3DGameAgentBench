const API = '';
let previewOrigin = `${window.location.protocol}//${window.location.hostname}:8401`;
let harnesses = [];
let currentTaskId = null;
let currentCriteria = [];
let eventSource = null;
let judgeLog = {};
let modelOutput = {};
let authoringSeed = null;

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
document.querySelectorAll('.nav-btn').forEach(button => {
    button.addEventListener('click', () => showView(button.dataset.view));
});
function showView(view) {
    document.querySelectorAll('.view').forEach(section => section.classList.add('hidden'));
    if (eventSource) { eventSource.close(); eventSource = null; }
    if (view === 'create') {
        document.getElementById('create-section').classList.remove('hidden');
        renderNewEvalVersionContext();
    } else if (view === 'tasks') {
        document.getElementById('task-list').classList.remove('hidden');
        document.getElementById('task-trajectory').classList.add('hidden');
        const url = new URL(location.href);
        url.searchParams.delete('trajectory');
        history.replaceState(null, '', url);
        document.getElementById('tasks-section').classList.remove('hidden'); loadTasks();
    } else if (view === 'authoring') {
        document.getElementById('authoring-section').classList.remove('hidden'); mountAuthoringPlugin();
    } else if (view === 'longhorizon') {
        document.getElementById('longhorizon-section').classList.remove('hidden'); loadExperiments();
    } else if (view === 'expdetail') {
        document.getElementById('exp-detail-section').classList.remove('hidden');
    } else if (view === 'leaderboard') {
        document.getElementById('leaderboard-section').classList.remove('hidden'); loadLeaderboard();
    } else if (view === 'benchmarks') {
        document.getElementById('benchmarks-section').classList.remove('hidden'); loadSuites();
    } else if (view === 'results') {
        document.getElementById('results-section').classList.remove('hidden');
    } else if (view === 'criteria') {
        document.getElementById('criteria-section').classList.remove('hidden');
    } else if (view === 'progress-plugins') {
        document.getElementById('progress-plugins-section').classList.remove('hidden');
    }
    const navView = view === 'expdetail' ? 'longhorizon' : view;
    document.querySelectorAll('.nav-btn').forEach(button => {
        button.classList.toggle('active', button.dataset.view === navView);
    });
}
function setAuthoringHandoff(handoff) {
    authoringSeed = {
        pluginId: 'arena-authoring',
        draftId: handoff.draft_id,
        laneSetId: handoff.lane_set_id,
        versionId: handoff.export_version_id,
        fingerprint: handoff.source_fingerprint_sha256,
    };
    showView('create');
    document.querySelector('[data-ui="new-eval-version"]')?.focus();
}
function renderNewEvalVersionContext() {
    const prompt = document.getElementById('prompt');
    document.querySelector('[data-ui="new-eval-version"]')?.remove();
    if (prompt) prompt.disabled = Boolean(authoringSeed);
    if (!authoringSeed) return;
    const card = document.createElement('section');
    card.className = 'new-eval-version';
    card.dataset.ui = 'new-eval-version';
    card.tabIndex = -1;
    card.innerHTML = `<p class="export-identity">不可变任务版本：${esc(authoringSeed.versionId.slice(0, 12))}</p>
        <p>提示词与评分点来自造题插件的冻结来源，请选择模型后开始评测。</p>`;
    const clear = document.createElement('button');
    clear.type = 'button';
    clear.textContent = '改用自由提示词';
    clear.addEventListener('click', () => { authoringSeed = null; renderNewEvalVersionContext(); });
    card.appendChild(clear);
    const section = document.getElementById('create-section');
    section.insertBefore(card, document.getElementById('eval-form'));
}

// --- Harnesses ---
async function loadHarnesses() {
    try {
        const resp = await fetch(`${API}/api/harnesses`);
        harnesses = await resp.json();
        renderHarnessCheckboxes();
        window.renderProgressHarnesses?.(harnesses);
        window.renderPluginHarnesses?.(harnesses);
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
                <div class="task-actions">
                    <button type="button" data-open-task="${esc(t.id)}">游戏 / 评测详情</button>
                    ${['completed', 'unmeasurable'].includes(t.status) ? `<button type="button" class="task-evidence" data-task="${esc(t.id)}">截图 / 录像 / Judge 评价</button>` : ''}
                </div>
            </div>`;
        }).join('');
        c.querySelectorAll('[data-id]').forEach(el => el.addEventListener('click', event => {
            if (!event.target.closest('button')) showResults(el.dataset.id);
        }));
        c.querySelectorAll('[data-open-task]').forEach(el => el.addEventListener('click', () => showResults(el.dataset.openTask)));
        c.querySelectorAll('.task-evidence').forEach(button => button.addEventListener('click', async () => {
            button.disabled = true;
            try {
                const response = await fetch(`${API}/api/eval/${encodeURIComponent(button.dataset.task)}`);
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                const task = await response.json();
                if (task.runs.length !== 1) { showResults(task.id); return; }
                await window.showTestEvidence(task.id, task.runs[0].id);
            } catch (error) {
                button.textContent = `读取失败，点击重试（${error.message}）`;
            } finally { button.disabled = false; }
        }));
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
    loadTaskTrajectory(taskId);
    document.getElementById('runs-comparison').innerHTML = '<p class="loading">正在读取本轮详情…</p>';
    document.getElementById('criteria-display').replaceChildren();
    try {
        const resp = await fetch(`${API}/api/eval/${taskId}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const task = await resp.json();
        if (currentTaskId !== taskId) return;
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
        if (currentTaskId !== taskId) return;
        document.getElementById('runs-comparison').innerHTML = `<div class="run-error">Failed to load: ${esc(e.message)}</div>`;
    }
}

function renderRuns(task) {
    const el = document.getElementById('runs-comparison');
    el.dataset.taskCreated = task.created_at;
    el.innerHTML = task.runs.map(run => {
        const sc = run.score===null?'':run.score>=0.7?'score-high':run.score>=0.4?'score-mid':'score-low';
        const sceneDiagnostic = (run.metrics?.scoring_mode === 'scene_harness' || run.metrics?.scene_evidence)
            && run.metrics?.scoring?.repeatability_verified !== true;
        const scoreText = (sceneDiagnostic ? '诊断 ' : '') + (run.score!==null?`${Math.round(run.score*100)}%`:'-');
        const repeatNote = sceneDiagnostic
            ? '<div class="run-metrics">尚未验证重复一致性，不参与正式排名。格式修复不算独立重复。</div>' : '';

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
        if (!run.imported && (run.status === 'failed' || run.status === 'cancelled')) {
            actions += `<button class="btn-continue" data-task="${task.id}" data-run="${run.id}">↻ Retry / Continue</button>`;
        }
        if (!run.imported && run.status === 'completed') {
            actions += `<button class="btn-continue" data-task="${task.id}" data-run="${run.id}">Improve</button>`;
        }
        actions += `<button class="btn-folder" data-task="${task.id}" data-run="${run.id}">📁 Folder</button>`;
        if (['completed', 'unmeasurable'].includes(run.status)) {
            actions += `<button class="btn-test-replay" data-task="${task.id}" data-run="${run.id}">查看证据 / 录像</button>`;
            actions += `<button class="btn-scene-progress" data-task="${task.id}" data-run="${run.id}">进度跳转</button>`;
        }
        actions += '</div>';

        const judgeHtml = run.judge_results.map(jr => {
            const conf = jr.confidence !== null ? `<span class="judge-confidence">${(jr.confidence*100).toFixed(0)}%</span>` : '';
            const label = jr.fusion?.scene_status || (jr.status === 'unknown' ? 'UNKNOWN'
                : jr.evidence_type === 'undiscover' ? 'UNDISCOVER' : jr.passed ? 'PASS' : 'FAIL');
            const verdictClass = label === 'PASS' ? 'judge-pass' : label === 'FAIL' ? 'judge-fail' : 'judge-undiscover';
            // Fusion audit badges: disputed = deterministic channel and LLM disagreed
            // (human spot-check material); det = which channel decided the verdict.
            const det = jr.deterministic_verdict
                ? `<span style="font-size:0.62rem;padding:0.05rem 0.3rem;border-radius:3px;margin-left:0.3rem;background:${jr.deterministic_verdict==='FAIL'?'#622':'#262'};color:#ddd" title="deterministic verdict">det:${esc(jr.deterministic_verdict)}</span>` : '';
            const disp = jr.disputed
                ? `<span style="font-size:0.62rem;padding:0.05rem 0.3rem;border-radius:3px;margin-left:0.3rem;background:#850;color:#fda" title="LLM 与确定性通道结论相反 — 人审抽检对象">disputed</span>` : '';
            const tm = (jr.fusion && jr.fusion.telemetry_mismatches && jr.fusion.telemetry_mismatches.length)
                ? `<span style="font-size:0.62rem;padding:0.05rem 0.3rem;border-radius:3px;margin-left:0.3rem;background:#606;color:#fcf" title="telemetry mismatch — 遥测被判不可信">telemetry⚠</span>` : '';
            return `<div class="judge-item">
                <span class="${verdictClass}">${esc(label)}${conf}</span>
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
            <div class="run-details">${repeatNote}${generationSummary}${metrics}${actions}${judgeHtml}${evidenceHtml}${logHtml}${filesHtml}</div>
        </div>`;
    }).join('');

    // Bind action buttons
    const runPreviewUrl = runId => {
        const entry = task.runs.find(run => run.id === runId)?.entry_path || 'index.html';
        return previewUrl(`/sandbox/${task.id}/${runId}/${entry.split('/').map(encodeURIComponent).join('/')}`);
    };
    el.querySelectorAll('.fullscreen-btn').forEach(btn => btn.addEventListener('click', () => {
        window.open(runPreviewUrl(btn.dataset.run), '_blank', 'noopener');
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
        iframe.src = runPreviewUrl(btn.dataset.run);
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
            fetch(`${API}/api/eval/${taskId}/runs/${runId}/replay-evidence`).then(r=>r.ok?r.json():null).catch(()=>null),
        ]).then(([verdict, sceneInfo, evidence]) => {
            let html = '<div>';
            (evidence?.screenshots || []).forEach(shot => {
                html += `<a href="${esc(shot.url)}" target="_blank" rel="noopener"><img src="${esc(shot.url)}" loading="lazy" alt="${esc(shot.name)}" title="${esc(shot.name)}"></a>`;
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
    else if (e.action?.startsWith('scene_')) c = `${esc(e.action)}: ${esc(e.detail || '')}`;
    else c = `${esc(e.action)} ${esc(JSON.stringify(e.args||{}).slice(0,50))}`;
    return `<div class="judge-step">[${e.scene_attempt ? `尝试 ${e.scene_attempt}` : e.step ?? '评测'}] ${c}</div>`;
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
        } else if (d.phase==='scene_retry_required') {
            eventSource.close();
            const label = document.getElementById('results-status');
            label.textContent = '评测尝试无效，原结果未更新；请查看日志并重评';
            label.title = d.error || '';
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
    const seed = authoringSeed;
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
    if (!document.getElementById('eval-legacy-opt-in').checked) return;
    const body = {
        // A version-backed evaluation is defined by its frozen source; the server rejects a prompt alongside it.
        ...(seed ? {authoring_source: {
            plugin_id: seed.pluginId,
            draft_id: seed.draftId,
            lane_set_id: seed.laneSetId,
            version_id: seed.versionId,
            source_fingerprint_sha256: seed.fingerprint,
        }} : {prompt}),
        harness_pairs: pairs,
        scoring_mode: 'legacy',
        judge_model: document.getElementById('judge-model').value,
        judge_harness: document.getElementById('judge-harness').value,
        cli_timeout: parseInt(document.getElementById('cli-timeout').value) || null,
        judge_timeout: parseInt(document.getElementById('judge-timeout').value) || null,
        record_video: document.getElementById('record-video').checked,
    };
    const btn = document.getElementById('submit-btn'); btn.disabled=true; btn.textContent='Creating...';
    try {
        const resp = await fetch(`${API}/api/eval`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
        if (!resp.ok) { const err = await resp.json(); throw new Error(err.detail || 'Failed'); }
        const task = await resp.json();
        if (seed) { authoringSeed = null; renderNewEvalVersionContext(); }
        judgeLog = {}; modelOutput = {};
        showResults(task.id);
        subscribeStream(task.id);
        loadTasks();
    } catch(e) { alert('Failed: '+e.message); }
    finally { btn.disabled=false; btn.textContent='Start Legacy Evaluation'; }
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
    document.getElementById('run-suite-btn').disabled = !(pCount > 0 && mCount > 0 &&
        document.getElementById('suite-legacy-opt-in').checked);
}

document.getElementById('suite-legacy-opt-in').addEventListener('change', updateSuiteSummary);
document.getElementById('run-suite-btn').addEventListener('click', async () => {
    if (!currentSuite || !document.getElementById('suite-legacy-opt-in').checked) return;
    const btn = document.getElementById('run-suite-btn');
    btn.disabled = true; btn.textContent = 'Starting...';

    const promptChecks = document.querySelectorAll('#suite-prompt-list input[type="checkbox"]:checked');
    const promptIds = Array.from(promptChecks).map(c => c.value);
    if (!promptIds.length) { alert('Select at least one prompt'); btn.disabled = false; btn.textContent = 'Run Legacy Benchmark'; return; }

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
    if (!harnessPairs.length) { alert('Add at least one model'); btn.disabled = false; btn.textContent = 'Run Legacy Benchmark'; return; }

    const body = {
        suite_id: currentSuite.id,
        harness_pairs: harnessPairs,
        scoring_mode: 'legacy',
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
    finally { updateSuiteSummary(); btn.textContent = 'Run Legacy Benchmark'; }
});

// Init
(async () => {
    await loadRuntimeConfig();
    await Promise.all([loadHarnesses(), loadTasks()]);
    const query = new URLSearchParams(location.search);
    const linkedPlugin = query.get('progress_plugin');
    if (/^[a-f0-9-]{36}$/i.test(linkedPlugin || '') && window.loadProgressPlugin) {
        showView('progress-plugins');
        await window.loadProgressPlugin(linkedPlugin);
        return;
    }
    const linkedTask = query.get('task');
    const linkedRun = query.get('run');
    if (/^[a-f0-9-]{36}$/i.test(linkedTask || '')) {
        await showResults(linkedTask);
        if (/^[a-f0-9-]{36}$/i.test(linkedRun || '')) {
            if (query.get('panel') === 'progress' && window.showSceneProgress) await window.showSceneProgress(linkedTask, linkedRun);
            else if (window.showTestEvidence) await window.showTestEvidence(linkedTask, linkedRun);
        }
    }
})();
setInterval(() => {
    if (document.visibilityState === 'hidden') return;
    if (!document.getElementById('tasks-section').classList.contains('hidden')) loadTasks();
}, 5000);
