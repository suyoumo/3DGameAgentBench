const API = '';
let harnesses = [];
let currentTaskId = null;
let currentCriteria = [];
let eventSource = null;
let judgeLog = {};
let modelOutput = {};  // run_id -> array of output lines

// --- Navigation ---
document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        showView(btn.dataset.view);
    });
});

function showView(view) {
    document.querySelectorAll('.view').forEach(s => s.classList.add('hidden'));
    if (eventSource) { eventSource.close(); eventSource = null; }
    if (view === 'create') document.getElementById('create-section').classList.remove('hidden');
    else if (view === 'tasks') { document.getElementById('tasks-section').classList.remove('hidden'); loadTasks(); }
    else if (view === 'leaderboard') { document.getElementById('leaderboard-section').classList.remove('hidden'); loadLeaderboard(); }
    else if (view === 'benchmarks') { document.getElementById('benchmarks-section').classList.remove('hidden'); loadSuites(); }
    else if (view === 'results') document.getElementById('results-section').classList.remove('hidden');
    else if (view === 'criteria') document.getElementById('criteria-section').classList.remove('hidden');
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
        <span class="hr-tag">${available.find(h => h.id === (defaultId || available[0]?.id))?.binary || ''}</span>
        <button type="button" class="hr-remove">&times;</button>
    `;
    rows.appendChild(row);
    row.querySelector('.hr-remove').addEventListener('click', () => {
        if (rows.children.length > 1) row.remove();
    });
    row.querySelector('.hr-select').addEventListener('change', (e) => {
        const h = available.find(x => x.id === e.target.value);
        row.querySelector('.hr-tag').textContent = h?.binary || '';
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
            <div class="run-details">${metrics}${actions}${judgeHtml}${evidenceHtml}${logHtml}${filesHtml}</div>
        </div>`;
    }).join('');

    // Bind action buttons
    el.querySelectorAll('.fullscreen-btn').forEach(btn => btn.addEventListener('click', () => {
        window.open(`/sandbox/${btn.dataset.task}/${btn.dataset.run}/index.html`, '_blank');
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
        iframe.src = `/sandbox/${btn.dataset.task}/${btn.dataset.run}/index.html`;
        iframe.setAttribute('sandbox', 'allow-scripts allow-same-origin');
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
    const prompt = document.getElementById('prompt').value.trim();
    if (!prompt) return;
    // Read from multi-row picker
    const rowEls = document.querySelectorAll('#harness-rows .harness-row');
    const pairs = Array.from(rowEls).map(row => {
        const sel = row.querySelector('.hr-select');
        const label = row.querySelector('.hr-label').value.trim();
        return {
            harness_id: sel.value,
            display_name: label || sel.options[sel.selectedIndex].dataset.display || sel.value,
        };
    });
    if (!pairs.length) { alert('Add at least one model'); return; }
    const body = {
        prompt, harness_pairs: pairs,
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
        <span class="sm-label">Conc:</span>
        <input type="number" class="sm-concurrency hr-conc" value="1" min="1" max="5" style="width:50px;padding:0.2rem 0.3rem;font-size:0.8rem;text-align:center;background:#222;border:1px solid #444;border-radius:4px;color:#e0e0e0">
        <button type="button" class="hr-remove">&times;</button>
    `;
    rows.appendChild(row);
    row.querySelector('.hr-remove').addEventListener('click', () => {
        if (rows.children.length > 1) { row.remove(); updateSuiteSummary(); }
    });
    row.querySelector('.hr-select').addEventListener('change', updateSuiteSummary);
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
        ? `Will create <strong style="color:#4a9eff">${totalTasks}</strong> task(s): ${pCount} prompt(s) × ${mCount} model(s)`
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
        alert(`Started! ${result.total_prompts} prompt(s) × ${harnessPairs.length} model(s) = ${result.task_ids.length} task(s) created.\nCheck the Tasks tab to monitor.`);
        showView('tasks');
    } catch (e) { alert('Failed: ' + e.message); }
    finally { btn.disabled = false; btn.textContent = 'Run Benchmark'; }
});

// Init
loadHarnesses();
loadTasks();
setInterval(() => {
    if (document.visibilityState === 'hidden') return;
    if (!document.getElementById('tasks-section').classList.contains('hidden')) loadTasks();
}, 5000);
