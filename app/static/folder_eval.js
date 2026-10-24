// Existing artifacts use the same result page and judge as generated runs.
(() => {
    const root = document.getElementById('folder-root');
    const scan = document.getElementById('folder-scan');
    const start = document.getElementById('folder-start');
    const status = document.getElementById('folder-status');
    const list = document.getElementById('folder-entries');
    const scoringModes = Array.from(document.querySelectorAll('input[name="folder-scoring-mode"]'));
    const decomposition = document.getElementById('folder-decompose-rubrics');
    const progressHarness = document.getElementById('folder-progress-harness');
    const bindings = document.getElementById('folder-checkpoint-bindings');
    const selectedMode = () => scoringModes.find(input => input.checked)?.value || 'legacy';
    const syncModeControls = () => {
        const mode = selectedMode();
        bindings.hidden = mode !== 'checkpoint_judge';
        progressHarness.disabled = decomposition.checked || mode === 'legacy';
    };
    // Share the existing harness registry and availability check; no separate model list.
    window.renderProgressHarnesses = presets => {
        const selected = progressHarness.value;
        progressHarness.replaceChildren(new Option('跟随 Judge Agent（默认）', ''));
        for (const preset of presets.filter(p => p.binary === 'codex')) {
            const option = new Option(preset.display_name + (preset.available ? '' : '（不可用）'), preset.id);
            option.disabled = !preset.available;
            progressHarness.append(option);
        }
        progressHarness.value = Array.from(progressHarness.options).some(o => o.value === selected) ? selected : '';
    };
    if (typeof harnesses !== 'undefined') window.renderProgressHarnesses(harnesses);
    scoringModes.forEach(input => input.addEventListener('change', syncModeControls));
    decomposition.addEventListener('change', () => {
        document.getElementById('folder-rubric-inputs').hidden = !decomposition.checked;
        scoringModes.forEach(input => { input.disabled = decomposition.checked; });
        syncModeControls();
    });
    syncModeControls();
    let scannedRoot = null;
    let requestVersion = 0;
    const updateSelection = () => {
        const count = list.querySelectorAll('input:checked').length;
        start.disabled = !scannedRoot || !count || count > 32;
        start.textContent = `仅评测所选产物 (${count}/32)`;
    };
    root.addEventListener('input', () => {
        requestVersion++;
        scannedRoot = null;
        list.replaceChildren();
        status.textContent = '路径已更改，请重新扫描。';
        updateSelection();
    });
    list.addEventListener('change', updateSelection);
    async function post(path, body) {
        const response = await fetch(`${API}/api/folder-eval${path}`, {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : JSON.stringify(result.detail));
        return result;
    }
    scan.addEventListener('click', async () => {
        const version = ++requestVersion;
        scannedRoot = null;
        list.replaceChildren();
        updateSelection();
        scan.disabled = true;
        status.textContent = '正在扫描…';
        try {
            const result = await post('/scan', {root: root.value.trim()});
            if (version !== requestVersion) return;
            scannedRoot = result.root;
            for (const entry of result.entries) {
                const label = document.createElement('label');
                label.style.display = 'block';
                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.value = entry;
                label.append(checkbox, document.createTextNode(` ${entry}`));
                list.append(label);
            }
            status.textContent = `找到 ${result.entries.length} 个入口；每个产物快照约 ${(result.resource_bytes / 1048576).toFixed(1)} MiB。请选择需要评测的轮次。`;
        } catch (error) {
            if (version === requestVersion) status.textContent = error.message;
        } finally { scan.disabled = false; }
    });
    start.addEventListener('click', async () => {
        start.disabled = true;
        scan.disabled = true;
        root.disabled = true;
        list.querySelectorAll('input').forEach(input => input.disabled = true);
        try {
            const text = document.getElementById('folder-criteria').value.trim();
            if (!text) throw new Error('请先填写所选轮次的评分标准。');
            const criteria = text.startsWith('[') || text.startsWith('{') ? JSON.parse(text) :
                text.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map((description, i) => ({
                    id: `C${i + 1}`, description, check_type: 'interaction',
                    verification_hint: '通过实际运行、操作与截图验证，不使用历史评分。',
                }));
            if (!Array.isArray(criteria) || !criteria.length) throw new Error('评分标准必须是非空 JSON 数组，或每行一条要求。');
            status.textContent = '正在复制独立快照并创建评测任务…';
            const mode = decomposition.checked ? 'scene_harness' : selectedMode();
            const task = await post('', {
                root: scannedRoot,
                entries: Array.from(list.querySelectorAll('input:checked'), input => input.value),
                criteria,
                decompose_rubrics: decomposition.checked,
                ...(decomposition.checked ? {
                    prompt: document.getElementById('folder-cp-prompt').value.trim(),
                    checkpoint: Number(document.getElementById('folder-checkpoint').value),
                } : {}),
                ...(!decomposition.checked ? {
                    judge_harness: document.getElementById('judge-harness').value,
                    judge_model: document.getElementById('judge-model').value,
                    progress_harness: mode === 'legacy' ? null : progressHarness.value || null,
                } : {}),
                judge_timeout: parseInt(document.getElementById('judge-timeout').value) || 3600,
                record_video: document.getElementById('folder-record-video').checked,
                scoring_mode: mode,
                scene_harness: mode === 'scene_harness',
                ...(mode === 'checkpoint_judge' ? {
                    checkpoint_bindings: JSON.parse(document.getElementById('folder-bindings-json').value.trim() || '{}'),
                } : {}),
            });
            status.textContent = '已创建目录评测任务；原目录未修改。';
            judgeLog = {}; modelOutput = {};
            showResults(task.id);
            subscribeStream(task.id);
            loadTasks();
        } catch (error) { status.textContent = error.message; }
        finally {
            scan.disabled = false;
            root.disabled = false;
            list.querySelectorAll('input').forEach(input => input.disabled = false);
            updateSelection();
        }
    });
})();
