(() => {
    const $ = id => document.getElementById(id);
    const dialog = $('scene-progress'), frame = $('progress-frame'), notice = $('progress-notice');
    let endpoint, data, attempt, scene, session, version = 0, timeout;
    const json = value => JSON.stringify(value, null, 2);
    const textNode = (tag, text) => { const node = document.createElement(tag); node.textContent = text; return node; };
    async function request(path, method = 'GET', body) {
        const response = await fetch(API + path, {method, headers: {'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined});
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || '请求失败');
        return result;
    }
    function release() {
        clearTimeout(timeout);
        frame.onload = null;
        frame.removeAttribute('src'); frame.hidden = true;
        $('progress-reference').hidden = false;
        $('progress-focus').disabled = $('progress-inspect').disabled = true;
        $('progress-uninstall').disabled = true;
        $('progress-plugin-status').textContent = '插件尚未应用。';
        if (session) request(`/api/scene-progress/${session.id}`, 'DELETE').catch(() => {});
        session = null;
    }
    function describeAction(action) {
        if (action?.kind === 'press') return `原测试的下一步是按 ${action.key}。跳转后请点击游戏，使用游戏原有按键继续。`;
        return '跳转可能预设暂停或特殊状态，请用游戏原有操作继续。此处不自动播放测试动作。';
    }
    function renderScene(selected) {
        scene = selected;
        $('progress-detail').hidden = false;
        $('progress-goal').textContent = scene.goal;
        $('progress-criterion').textContent = attempt.independent ? `控制目标：${scene.id} · 不对应评分结论` : `${scene.criterion_id}：${scene.criterion}`;
        $('progress-reference').src = scene.screenshot_url;
        $('progress-controls').textContent = attempt.independent ? '到达目标后，点击游戏内“接管游戏”按钮恢复原生操作。Esc 使用游戏原有暂停行为。' : describeAction(scene.next_action);
        $('progress-contract').textContent = `准备：\n${scene.prepare_js}\n\n校验：\n${scene.ready_js}\n\n禁止干预：\n${scene.forbidden.join('\n')}\n\n源码依据：\n${scene.source_evidence.join('\n')}`;
        if (attempt.independent) $('progress-contract').textContent += `\n\n声明的状态改动：\n${scene.changes.join('\n')}\n\n恢复运行后的稳定性条件：\n${scene.stable_js}`;
        $('progress-current').textContent = '等待本次跳转。历史状态不作为本次状态。';
        $('progress-before').textContent = $('progress-after').textContent = '';
        $('progress-changes').replaceChildren();
        $('progress-jump').disabled = false;
        $('progress-install').disabled = false;
        $('progress-scenes').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.id === scene.id)));
    }
    function renderAttempt() {
        version++; release(); notice.textContent = '';
        attempt = data.attempts.find(a => a.id === $('progress-attempt').value);
        $('progress-provenance').textContent = attempt.independent ? '独立跳转插件：已验证目标到达、真实输入及生命周期。没有运行游戏评分。' : attempt.accepted
            ? '此方案已有正式评测结果。手动跳转仅用于检查，不改变原结论。'
            : '诊断模式：方案审查通过、历史场景准备成功，但整次评测未发布有效结果。不是评分通过。';
        $('progress-rejection').hidden = attempt.accepted || attempt.independent;
        $('progress-rejection-text').textContent = attempt.note;
        $('progress-count').textContent = `(${attempt.scenes.length})`;
        $('progress-plan').href = attempt.plan_url;
        $('progress-plugin-download').href = attempt.plugin_url;
        $('progress-scenes').replaceChildren();
        for (const item of attempt.scenes) {
            const button = document.createElement('button'); button.type = 'button'; button.dataset.id = item.id;
            button.append(textNode('strong', attempt.independent ? item.id : `${item.criterion_id} · ${item.id}`), textNode('span', item.goal));
            button.addEventListener('click', () => { version++; release(); renderScene(item); launch(); });
            $('progress-scenes').append(button);
        }
        renderScene(attempt.scenes[0]);
    }
    async function launch(mode = 'jump') {
        const v = ++version;
        release(); notice.textContent = mode === 'uninstall' ? '正在销毁插件实例并重新加载原版…' :
            mode === 'install' ? '正在应用插件，不执行跳转…' : '正在启动独立游戏并准备目标状态…';
        $('progress-jump').disabled = $('progress-install').disabled = true;
        $('progress-changes').replaceChildren();
        $('progress-current').textContent = '准备中…';
        $('progress-before').textContent = $('progress-after').textContent = '';
        try {
            const created = await request(endpoint, 'POST', {attempt: attempt.id, scenario_id: scene.id, mode});
            if (v !== version || !dialog.open) { request(`/api/scene-progress/${created.id}`, 'DELETE').catch(() => {}); return; }
            session = created;
            $('progress-plugin-status').textContent = `插件 ${created.plugin_id.slice(0, 12)} · ${mode === 'uninstall' ? '未加载' : '加载中'}`;
            frame.onload = mode === 'uninstall' ? () => {
                if (v !== version) return;
                clearTimeout(timeout);
                $('progress-jump').disabled = $('progress-install').disabled = $('progress-focus').disabled = false;
                $('progress-plugin-status').textContent = '已卸载 · 原版源码响应，无进度插件。';
                notice.textContent = '已重新加载未注入的原版。当前战局已重置，可正常开始游戏。';
                $('progress-current').textContent = '插件已卸载，不读取游戏内部状态。';
            } : null;
            frame.src = previewUrl(created.path); frame.hidden = false; $('progress-reference').hidden = true;
            timeout = setTimeout(() => {
                if (v !== version) return;
                notice.textContent = '加载或跳转未完成。请重试；本次没有更新评分。';
                $('progress-jump').disabled = $('progress-install').disabled = false;
                $('progress-uninstall').disabled = mode === 'uninstall';
            }, 35000);
        } catch (error) {
            if (v !== version) return;
            notice.textContent = error.message; $('progress-jump').disabled = $('progress-install').disabled = false;
        }
    }
    function leaves(value, prefix = '', out = {}, depth = 0) {
        if (value && typeof value === 'object' && !Array.isArray(value) && depth < 5) {
            for (const [key, child] of Object.entries(value)) leaves(child, prefix ? `${prefix}.${key}` : key, out, depth + 1);
        } else if (value === null || typeof value !== 'object') out[prefix] = value;
        return out;
    }
    addEventListener('message', event => {
        if (!dialog.open || !session || event.source !== frame.contentWindow || event.origin !== 'null'
            || event.data?.type !== 'arena-progress-state' || event.data.token !== session.token
            || event.data.scenario !== scene.id || session.mode === 'uninstall') return;
        const result = event.data;
        clearTimeout(timeout); $('progress-jump').disabled = $('progress-install').disabled = $('progress-uninstall').disabled = false;
        if (result.status === 'error') { notice.textContent = `跳转或读取失败：${result.error}。未更新评分。`; return; }
        if (result.status === 'handoff_error') {
            notice.textContent = `目标已到达，但当前浏览器未能接管操作：${result.error}。可重试；若内置浏览器拒绝鼠标锁定，请在 Chrome / Edge 打开当前页面。`;
            $('progress-current').textContent = json(result.current);
            return;
        }
        notice.textContent = result.status === 'installed' ? '插件已应用，尚未跳转。可正常游玩或点击场景跳转。' :
            result.status === 'playing' ? '原生操作已接管。可继续游玩；不计分。' :
            attempt.independent ? '已到达目标。请点击游戏内“接管游戏”按钮开始操作。' : '目标状态校验通过。现在可以手动操作游戏；本次体验不计分。';
        $('progress-plugin-status').textContent = `插件 ${session.plugin_id.slice(0, 12)} · 已应用${result.status === 'installed' ? '（未跳转）' : ''}`;
        $('progress-focus').disabled = $('progress-inspect').disabled = false;
        $('progress-current').textContent = json(result.current);
        if (Object.hasOwn(result, 'before')) {
            $('progress-before').textContent = json(result.before);
            $('progress-after').textContent = json(result.after);
            const before = leaves(result.before), after = leaves(result.after);
            const changes = Object.keys(after).filter(key => before[key] !== after[key]);
            const target = $('progress-changes'); target.replaceChildren(textNode('h4', `本次准备改变了 ${changes.length} 个标量字段`));
            const list = document.createElement('dl');
            for (const key of changes.slice(0, 16)) list.append(textNode('dt', key), textNode('dd', `${before[key] ?? '—'} → ${after[key] ?? '—'}`));
            target.append(list);
        }
    });
    async function showCatalog(catalogEndpoint, sessionEndpoint) {
        const v = ++version; release();
        endpoint = sessionEndpoint;
        $('progress-detail').hidden = true; $('progress-scenes').replaceChildren(); $('progress-attempt').replaceChildren();
        $('progress-provenance').textContent = ''; $('progress-rejection').hidden = true; $('progress-count').textContent = '';
        notice.textContent = '正在读取已审查的跳转场景…';
        if (!dialog.open) dialog.showModal();
        try {
            const result = await request(catalogEndpoint);
            if (v !== version || !dialog.open) return;
            data = result;
            if (!data.attempts.length) { notice.textContent = '暂无通过审查与运行验证的控制项。请查看插件构建记录。'; return; }
            for (const item of data.attempts) $('progress-attempt').add(new Option(`${item.id} · ${item.independent ? '独立插件' : item.accepted ? '正式结果' : '诊断方案'} · ${item.scenes.length} 个场景`, item.id));
            renderAttempt();
        } catch (error) { if (v === version) notice.textContent = error.message; }
    }
    window.showSceneProgress = (task, run) => showCatalog(`/api/eval/${task}/runs/${run}/scene-progress`, `/api/eval/${task}/runs/${run}/scene-progress`);
    window.showProgressPlugin = job => showCatalog(`/api/progress-plugins/${job}/catalog`, `/api/progress-plugins/${job}/session`);
    document.addEventListener('click', event => {
        const button = event.target.closest('.btn-scene-progress');
        if (button) window.showSceneProgress(button.dataset.task, button.dataset.run);
    });
    $('progress-jump').addEventListener('click', () => launch());
    $('progress-install').addEventListener('click', () => launch('install'));
    $('progress-uninstall').addEventListener('click', () => launch('uninstall'));
    $('progress-attempt').addEventListener('change', renderAttempt);
    $('progress-focus').addEventListener('click', () => { frame.focus(); frame.contentWindow?.focus(); });
    $('progress-inspect').addEventListener('click', () => {
        if (session) frame.contentWindow.postMessage({type: 'arena-progress-inspect', token: session.token}, '*');
    });
    $('progress-close').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => { if (!dialog.open) { version++; release(); } });
    addEventListener('pagehide', release);
})();
