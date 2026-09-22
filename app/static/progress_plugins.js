(() => {
    const $ = id => document.getElementById(id);
    let job, timer, revision = '';
    const node = (tag, text) => { const n = document.createElement(tag); n.textContent = text; return n; };
    const labels = {validated: '已验证', failed: '验证失败', partial: '部分可用', unsupported: '原游戏不支持',
        unverified: '未验证', building: '生成中', queued: '排队中', running: '运行中', interrupted: '已中断', no_checkpoints: '未发现可用阶段'};
    async function request(url, body) {
        const response = await fetch(url, body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {});
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
        return data;
    }
    window.renderPluginHarnesses = presets => {
        const select = $('plugin-harness'), previous = select.value;
        select.replaceChildren();
        for (const h of presets.filter(h => h.binary === 'codex')) {
            const option = new Option(h.display_name, h.id); option.disabled = !h.available; select.add(option);
        }
        select.value = previous || 'codex+gpt-5.6-sol';
    };
    if (typeof harnesses !== 'undefined') window.renderPluginHarnesses(harnesses);
    $('plugin-scan').onclick = async () => {
        try {
            const data = await request('/api/progress-plugins/scan', {root: $('plugin-root').value.trim()});
            $('plugin-entry').replaceChildren();
            for (const entry of data.entries) $('plugin-entry').add(new Option(entry, entry));
            $('plugin-build-status').textContent = `找到 ${data.entries.length} 个入口。请选择一个游戏版本。`;
        } catch (error) { $('plugin-build-status').textContent = error.message; }
    };
    function render(data) {
        $('plugin-build-status').textContent = `${labels[data.state] || data.state} · ${data.stage} · ${data.request.progress_harness} · ${data.id}${data.error ? '\n' + data.error : ''}`;
        $('plugin-build-context').textContent = `当前插件来源：${data.request.root} / ${data.request.entry}`;
        $('plugin-build').disabled = ['queued', 'running'].includes(data.state);
        const changed = JSON.stringify([data.id, data.attempts, data.discovery]);
        if (changed === revision) return;
        revision = changed;
        const results = $('plugin-build-results'); results.replaceChildren();
        $('plugin-open').hidden = !data.attempts.some(a => a.controls.some(c => c.status === 'validated'));
        const targets = data.resolved_targets || data.request.targets;
        if (data.discovery) {
            const section = node('section', ''); section.className = 'plugin-attempt'; section.id = 'plugin-discovery';
            const map = data.discovery.map;
            section.append(node('h3', map ? `自动发现 ${map.checkpoints.length} 个阶段 · 不是通关进度百分比` : '自动发现阶段'));
            const failedDiscoveries = data.discovery.attempts.filter(a => a.error);
            if (failedDiscoveries.length) {
                const history = document.createElement('details');
                history.append(node('summary', `发现重试记录：${failedDiscoveries.length} 次未通过${map ? '，最终已通过审查' : ''}`));
                for (const attempt of failedDiscoveries) history.append(node('pre', `${attempt.id}: ${attempt.error}`));
                section.append(history);
            }
            if (map) {
                section.append(node('p', map.summary));
                for (const cp of map.checkpoints) {
                    const latest = [...data.attempts].reverse().flatMap(a => a.controls).find(c => c.id === cp.id);
                    const usable = data.attempts.some(a => a.controls.some(c => c.id === cp.id && c.status === 'validated'));
                    const detail = document.createElement('details');
                    detail.dataset.checkpoint = cp.id;
                    detail.append(node('summary', `${cp.description} · 最新：${labels[latest?.status] || '尚未验证'}${usable ? ' · 有可用版本' : ''}`));
                    detail.append(node('p', `类型：${cp.kind}；到达条件：${cp.entry_condition}`));
                    for (const evidence of cp.evidence) detail.append(node('pre', `${evidence.path}\n${evidence.anchor}`));
                    section.append(detail);
                }
                if (map.transitions.length) {
                    const names = Object.fromEntries(map.checkpoints.map(c => [c.id, c.description]));
                    const graph = document.createElement('details'); graph.append(node('summary', '原游戏阶段转换（跳转验证不证明正常通关）'));
                    for (const edge of map.transitions) graph.append(node('p', `${names[edge.from_id]} → ${names[edge.to_id]}：${edge.trigger}`));
                    section.append(graph);
                }
                const notes = document.createElement('details'); notes.append(node('summary', '未列为跳转点的状态与发现范围'));
                for (const item of map.exclusions) notes.append(node('p', `${item.label}：${item.reason}`));
                for (const note of map.coverage_notes) notes.append(node('p', note));
                section.append(notes);
            }
            results.append(section);
        }
        for (const attempt of [...data.attempts].reverse()) {
            const section = node('section', ''); section.className = 'plugin-attempt';
            section.append(node('h3', `${attempt.id} · ${labels[attempt.state] || attempt.state}`));
            if (attempt.error) section.append(node('p', attempt.error));
            for (const control of attempt.controls) {
                const detail = document.createElement('details');
                const target = targets.find(t => t.id === control.id);
                detail.append(node('summary', `${labels[control.status] || control.status} · ${target?.description || control.id}`));
                if (control.reason || control.errors.length) detail.append(node('pre', control.reason || control.errors.join('\n')));
                if (control.arrival) detail.append(node('pre', `到达状态（瞬时校验）：\n${JSON.stringify(control.arrival, null, 2)}`));
                if (control.pause_validated) detail.append(node('p', control.unlock_method === 'Escape' ?
                    'Escape 解锁及原生暂停已验证。' : '真实指针解锁后的原生暂停已验证；自动化使用浏览器解锁 API，不作为物理 Esc 按键验证。'));
                const prefix = `/api/progress-plugins/${data.id}/evidence/${attempt.id}/`;
                const gallery = node('div', ''); gallery.className = 'plugin-evidence';
                for (const event of control.events) {
                    const link = document.createElement('a'); link.href = prefix + event.screenshot; link.target = '_blank'; link.rel = 'noopener';
                    const image = document.createElement('img'); image.src = link.href; image.alt = event.stage; image.loading = 'lazy';
                    link.append(image, node('span', ({before: '跳转前', arrived: '到达目标', running: '接管后', input: '操作后', paused: '暂停后'})[event.stage] || event.stage)); gallery.append(link);
                }
                detail.append(gallery);
                if (control.video) { const video = document.createElement('video'); video.controls = true; video.preload = 'none'; video.src = prefix + control.video; detail.append(video); }
                section.append(detail);
            }
            results.append(section);
        }
    }
    window.loadProgressPlugin = async id => {
        clearTimeout(timer); job = id;
        try {
            const data = await request(`/api/progress-plugins/${id}`);
            if (id !== job) return;
            render(data);
            if (['running', 'queued'].includes(data.state)) timer = setTimeout(() => window.loadProgressPlugin(id), 4000);
        } catch (error) { $('plugin-build-status').textContent = error.message; $('plugin-build').disabled = false; }
    };
    $('plugin-open').onclick = () => window.showProgressPlugin(job);
    $('plugin-build-form').onsubmit = async event => {
        event.preventDefault(); $('plugin-build').disabled = true;
        try {
            const targets = $('plugin-targets').value.split('\n').map(s => s.trim()).filter(Boolean).map((description, i) => ({id: `target_${i + 1}`, description}));
            const data = await request('/api/progress-plugins', {root: $('plugin-root').value.trim(), entry: $('plugin-entry').value,
                targets, progress_harness: $('plugin-harness').value});
            const url = new URL(location.href); url.search = ''; url.searchParams.set('progress_plugin', data.id); history.replaceState(null, '', url);
            revision = ''; await window.loadProgressPlugin(data.id);
        } catch (error) { $('plugin-build-status').textContent = error.message; $('plugin-build').disabled = false; }
    };
    addEventListener('pagehide', () => clearTimeout(timer));
})();
