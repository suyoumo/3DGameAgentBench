(() => {
    const byId = id => document.getElementById(id);
    const dialog = byId('test-replay');
    const notice = byId('replay-notice');
    const start = byId('replay-start');
    const stop = byId('replay-stop');
    const steps = byId('replay-steps');
    const rubrics = byId('replay-rubrics');
    const thumbnails = byId('replay-thumbnails');
    const video = byId('replay-video');
    const videoSource = byId('replay-video-source');
    const videoToggle = byId('replay-video-toggle');
    const videoContent = byId('replay-video-content');
    let data = null, taskId, runId, sessionId = null, timer = null, version = 0;
    let groups = [], selectedGroup = null, visibleShots = [], shotIndex = -1;
    const stamp = ms => `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, '0')}`;
    const option = (label, value) => new Option(label, String(value));
    const sources = {judge_mark: 'Judge 明确标记', filename_id: '按文件名归类', global_mark: 'Judge 标记了全部评分项', unassigned: '未记录归属'};
    const manual = () => { byId('replay-follow').checked = false; };
    function element(tag, text, className = '') {
        const node = document.createElement(tag);
        if (text != null) node.textContent = text;
        node.className = className;
        return node;
    }
    async function request(path, method = 'GET') {
        const response = await fetch(`${API}${path}`, {method});
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || '请求失败');
        return result;
    }
    function releaseVideo() {
        videoContent.hidden = true;
        videoToggle.setAttribute('aria-expanded', 'false');
        videoToggle.textContent = '查看录像';
        video.pause();
        if (videoSource.hasAttribute('src')) {
            videoSource.removeAttribute('src');
            video.load();
        }
        byId('replay-video-link').removeAttribute('href');
        byId('replay-video-error').hidden = true;
    }
    function renderVideo() {
        releaseVideo();
        const recording = data.video;
        const messages = {
            available: '原 Judge 交互会话的实际画面，无音频；不含前置固定采证。录像进度独立于评分项和截图。',
            disabled: '此评测已关闭录像；开启录像后重新评测可生成。',
            recording: 'Judge 正在录像；评测结束后重新打开证据即可查看。',
            failed: '录像生成失败。',
            missing: '此历史评测未录制视频；开启录像后重新评测可生成。',
        };
        const status = Object.hasOwn(messages, recording?.status) ? recording.status : 'missing';
        const available = status === 'available' && Boolean(recording.url);
        const section = byId('replay-video-section');
        section.hidden = false;
        section.dataset.status = status === 'available' && !available ? 'failed' : status;
        videoToggle.hidden = !available;
        byId('replay-video-status').textContent = status === 'available' && !available
            ? '录像地址缺失，暂时无法播放。'
            : status === 'available' ? messages[status] : recording?.reason || messages[status];
    }
    videoToggle.addEventListener('click', () => {
        if (!videoContent.hidden) { releaseVideo(); return; }
        if (!dialog.open || data?.video?.status !== 'available' || !data.video.url) return;
        videoContent.hidden = false;
        videoToggle.setAttribute('aria-expanded', 'true');
        videoToggle.textContent = '收起录像';
        byId('replay-video-link').href = data.video.url;
        videoSource.src = data.video.url;
        video.load();
    });
    function videoError() {
        if (dialog.open && !videoContent.hidden && videoSource.hasAttribute('src')) byId('replay-video-error').hidden = false;
    }
    video.addEventListener('error', videoError);
    videoSource.addEventListener('error', videoError);
    function showShot() {
        const shot = data?.screenshots[shotIndex];
        const position = visibleShots.indexOf(shotIndex);
        byId('replay-viewer').hidden = !shot;
        byId('replay-shot').hidden = !shot;
        byId('replay-image-error').hidden = true;
        byId('replay-prev').disabled = position <= 0;
        byId('replay-next').disabled = position < 0 || position >= visibleShots.length - 1;
        byId('replay-shot-position').textContent = shot ? `第 ${position + 1} / ${visibleShots.length} 张` : '';
        for (const button of thumbnails.children) button.setAttribute('aria-pressed', String(Number(button.dataset.shot) === shotIndex));
        if (shot) {
            byId('replay-shot').src = shot.url;
            byId('replay-shot').alt = shot.name;
            byId('replay-shot-link').href = shot.url;
            byId('replay-shot-link').setAttribute('aria-label', `打开原图：${shot.name}`);
            byId('replay-shot-caption').textContent = [shot.name, sources[shot.association_source] || sources.unassigned,
                shot.t_ms != null ? `动作时间 ${stamp(shot.t_ms)}` : '未记录动作时间',
                shot.capture_count > 1 ? '同名文件被覆盖，显示最后保存的一张' : ''].filter(Boolean).join(' · ');
        } else {
            byId('replay-shot').removeAttribute('src');
            byId('replay-shot-link').removeAttribute('href');
        }
    }
    function showVerdicts() {
        const target = byId('replay-verdicts');
        target.replaceChildren();
        const group = groups.find(g => g.key === selectedGroup);
        if (!group) return;
        if (!group.criterion) {
            target.append(element('h3', group.label), element('p', group.key === 'all'
                ? '这里汇总所有截图。选择左侧 rubric，查看该项的判词与证据组。'
                : '这些截图没有细粒度的 rubric 归属，可能是初始采证或跨项测试。它们不会重复计入每一项。', 'replay-help'));
            return;
        }
        const criterion = group.criterion;
        const verdict = data.verdicts.find(row => row.criterion_id === criterion.id);
        const section = document.createElement('section');
        const heading = document.createElement('h4');
        heading.textContent = `${criterion.id} · ${criterion.description}`;
        const result = document.createElement('p');
        result.className = verdict ? (verdict.passed ? 'judge-pass' : 'judge-fail') : '';
        result.textContent = verdict ? `${verdict.passed ? 'PASS' : 'FAIL'} · Judge 置信度 ${Math.round((verdict.confidence ?? 0) * 100)}%` : '暂无判分';
        const reason = document.createElement('p');
        reason.textContent = verdict?.judge_reasoning || '暂无评价。';
        section.append(heading, result, reason);
        target.append(section);
    }
    function renderGroup(key, preferredShot = null) {
        const group = groups.find(g => g.key === key);
        if (!group) return;
        if (selectedGroup !== key) releaseVideo();
        selectedGroup = key;
        visibleShots = group.shots;
        shotIndex = preferredShot != null && visibleShots.includes(preferredShot) ? preferredShot : (visibleShots[0] ?? -1);
        for (const button of rubrics.children) button.setAttribute('aria-pressed', String(button.dataset.group === key));
        showVerdicts();
        byId('replay-gallery-title').textContent = group.criterion ? `${group.criterion.id} 的证据截图` : group.label;
        byId('replay-shot-count').textContent = `共 ${visibleShots.length} 张`;
        const named = visibleShots.filter(i => data.screenshots[i].association_source === 'filename_id').length;
        byId('replay-group-note').hidden = !visibleShots.length;
        byId('replay-group-note').textContent = named
            ? `${named} 张按文件名中的 rubric 编号分组；原始动作没有对应的逐项标记。`
            : '点击缩略图查看大图；也可以用“上一张 / 下一张”逐张查看。';
        byId('replay-empty').hidden = visibleShots.length > 0;
        byId('replay-empty').textContent = group.criterion
            ? '这项目前没有明确归属的截图。Judge 的评价仍保留在上方；可查看公共证据，但不把它当作该项已获验证。'
            : '这里还没有截图。';
        byId('replay-shared-shortcut').hidden = visibleShots.length > 0 || !group.criterion || !groups.find(g => g.key === 'shared')?.shots.length;
        thumbnails.replaceChildren();
        visibleShots.forEach(i => {
            const shot = data.screenshots[i];
            const button = element('button', null, 'replay-thumbnail');
            button.type = 'button'; button.dataset.shot = String(i);
            button.setAttribute('aria-label', `查看截图 ${shot.name}`);
            const img = element('img'); img.src = shot.url; img.alt = ''; img.loading = 'lazy';
            const title = shot.name.replace(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}_/i, '').replace(/\.png$/i, '').replaceAll('_', ' ');
            button.append(img, element('span', title), element('small', `${shot.t_ms != null ? stamp(shot.t_ms) + ' · ' : ''}${sources[shot.association_source] || sources.unassigned}`));
            button.addEventListener('click', () => { manual(); selectShot(i); });
            thumbnails.append(button);
        });
        showShot();
    }
    function renderRubrics() {
        const all = data.screenshots.map((_, i) => i);
        groups = data.criteria.map(c => ({key: `criterion:${c.id}`, label: c.id, criterion: c,
            shots: all.filter(i => data.screenshots[i].criterion_ids?.includes(c.id))}));
        groups.push({key: 'shared', label: '公共 / 未归属', shots: all.filter(i => !data.screenshots[i].criterion_ids?.length)},
            {key: 'all', label: '全部截图', shots: all});
        rubrics.replaceChildren();
        groups.forEach(group => {
            const button = element('button', null, 'replay-rubric');
            button.type = 'button'; button.dataset.group = group.key;
            const top = element('span', null, 'replay-rubric-heading');
            top.append(element('strong', group.label), element('span', `${group.shots.length} 张`, 'replay-rubric-count'));
            button.append(top);
            if (group.criterion) {
                const verdict = data.verdicts.find(v => v.criterion_id === group.criterion.id);
                button.append(element('span', group.criterion.description, 'replay-rubric-description'),
                    element('small', verdict ? (verdict.passed ? 'PASS' : 'FAIL') : '暂无评价', verdict ? (verdict.passed ? 'judge-pass' : 'judge-fail') : ''));
            }
            button.addEventListener('click', () => { manual(); renderGroup(group.key); });
            rubrics.append(button);
        });
        const named = data.screenshots.filter(s => s.association_source === 'filename_id').length;
        const shared = groups.find(g => g.key === 'shared').shots.length;
        byId('replay-overview').textContent = `以下证据来自第 ${data.attempt ?? 1} 次 Judge 尝试：${data.criteria.length} 项 rubric，${data.screenshots.length} 张截图。选择评分项，查看评价和整组证据。`;
        byId('replay-grouping-note').textContent = `${named ? `${named} 张按文件名编号归类；` : ''}${shared} 张公共 / 未归属。分组不改变 Judge 原始判分。`;
        renderGroup(groups.find(g => g.criterion && g.shots.length)?.key || (shared ? 'shared' : groups[0].key));
    }
    function renderCommand() {
        const command = data?.recording.commands[Number(steps.value)];
        byId('replay-command').textContent = command ? JSON.stringify(command, null, 2) : '没有动作记录。';
        const linked = command?.criteria || [];
        byId('replay-link-note').textContent = linked.length ? `Judge 原始标记：${linked.join('、')}` : '该动作未标记评分项。';
        return command;
    }
    function selectShot(index) {
        shotIndex = index;
        showShot();
        const commandIndex = data.screenshots[index]?.command_index;
        if (commandIndex != null) { steps.value = String(commandIndex); renderCommand(); }
    }
    function showStep() {
        const command = renderCommand();
        const index = data.screenshots.findIndex(s => s.command_index != null && s.command_index === Number(steps.value));
        if (index >= 0) {
            const shot = data.screenshots[index];
            const key = visibleShots.includes(index) ? selectedGroup : (shot.criterion_ids?.length ? `criterion:${shot.criterion_ids[0]}` : 'shared');
            renderGroup(key, index);
        } else if (command?.criteria?.length === 1) {
            renderGroup(`criterion:${command.criteria[0]}`);
        }
    }
    async function stopSession() {
        clearTimeout(timer);
        timer = null;
        const id = sessionId;
        sessionId = null;
        if (id) await request(`/api/replays/${id}`, 'DELETE');
        stop.disabled = true;
        start.disabled = !data?.recording.available;
    }
    async function poll(v) {
        const id = sessionId;
        if (!id || v !== version) return;
        try {
            const state = await request(`/api/replays/${id}`);
            if (v !== version || id !== sessionId) return;
            const status = {starting: '启动中', playing: '回放中', completed: '回放完成', failed: '回放失败', stopped: '已停止'}[state.status] || state.status;
            byId('replay-clock').textContent = `${status} · ${stamp(state.position_ms)} / ${stamp(state.duration_ms)}`;
            const frame = byId('replay-live');
            frame.onload = () => { frame.hidden = false; byId('replay-placeholder').hidden = true; };
            frame.src = `${API}/api/replays/${id}/frame?t=${Date.now()}`;
            let active = -1;
            data.recording.commands.forEach((command, i) => { if (command.t_ms <= state.position_ms) active = i; });
            for (const item of steps.options) item.classList.toggle('replay-current', Number(item.value) === active);
            if (active >= 0 && byId('replay-follow').checked && steps.value !== String(active)) {
                steps.value = String(active);
                showStep();
            }
            if (['completed', 'failed', 'stopped'].includes(state.status)) {
                sessionId = null;
                start.disabled = !data.recording.available;
                stop.disabled = true;
                if (state.error) notice.textContent = state.error;
                return;
            }
            timer = setTimeout(() => poll(v), 500);
        } catch (error) {
            notice.textContent = error.message;
            stopSession().catch(() => {});
        }
    }
    window.showTestEvidence = async (selectedTaskId, selectedRunId) => {
        const v = ++version;
        releaseVideo();
        byId('replay-video-section').hidden = true;
        await stopSession().catch(() => {});
        if (v !== version) return;
        taskId = selectedTaskId;
        runId = selectedRunId;
        data = null;
        start.disabled = true;
        steps.replaceChildren(); rubrics.replaceChildren(); thumbnails.replaceChildren();
        groups = []; visibleShots = []; selectedGroup = null; shotIndex = -1;
        byId('replay-viewer').hidden = true;
        byId('replay-empty').hidden = true;
        byId('replay-shared-shortcut').hidden = true;
        for (const id of ['replay-overview', 'replay-grouping-note', 'replay-group-note', 'replay-shot-count']) byId(id).textContent = '';
        byId('replay-playback').open = false;
        byId('replay-playback').hidden = true;
        byId('replay-verdicts').replaceChildren();
        byId('replay-command').textContent = '';
        byId('replay-link-note').textContent = '';
        byId('replay-clock').textContent = '尚未回放';
        byId('replay-follow').checked = true;
        byId('replay-follow').disabled = true;
        byId('replay-player').hidden = true;
        byId('replay-timeline').hidden = true;
        byId('replay-live').hidden = true;
        byId('replay-shot').hidden = true;
        byId('replay-placeholder').hidden = false;
        notice.textContent = '正在读取动作和证据…';
        dialog.showModal();
        try {
            const result = await request(`/api/eval/${taskId}/runs/${runId}/replay-evidence`);
            if (v !== version || !dialog.open) return;
            if (result.screenshots.some(shot => !Array.isArray(shot.criterion_ids))) {
                throw new Error('截图分组接口尚未更新，请重启评测服务后刷新页面，或打开已更新的服务地址。');
            }
            data = result;
            notice.textContent = data.recording.reason || '';
            byId('replay-warnings').textContent = (data.recording.warnings || []).join(' ');
            start.disabled = !data.recording.available;
            byId('replay-follow').disabled = !data.recording.available;
            byId('replay-player').hidden = !data.recording.available;
            byId('replay-timeline').hidden = !data.recording.commands.length;
            byId('replay-playback').hidden = !data.recording.available && !data.recording.commands.length;
            data.recording.commands.forEach((c, i) => steps.add(option(`${stamp(c.t_ms)}  ${c.cmd}  ${c.criteria?.length === 1 ? c.criteria[0] : c.criteria?.length ? `共享标记 ${c.criteria.length} 项` : '未标记'}`, i)));
            renderRubrics();
            renderVideo();
            if (data.recording.commands.length) { steps.value = '0'; renderCommand(); }
        } catch (error) { if (v === version) notice.textContent = error.message; }
    };
    document.addEventListener('click', event => {
        const button = event.target.closest('.btn-test-replay');
        if (button) window.showTestEvidence(button.dataset.task, button.dataset.run);
    });
    start.addEventListener('click', async () => {
        const v = version;
        releaseVideo();
        start.disabled = true;
        byId('replay-live').hidden = true;
        byId('replay-placeholder').hidden = false;
        byId('replay-clock').textContent = '正在启动…';
        notice.textContent = '';
        byId('replay-playback').open = true;
        byId('replay-playback').scrollIntoView({block: 'nearest'});
        try {
            const session = await request(`/api/eval/${taskId}/runs/${runId}/replay`, 'POST');
            if (v !== version) { await request(`/api/replays/${session.id}`, 'DELETE'); return; }
            sessionId = session.id;
            stop.disabled = false;
            poll(v);
        } catch (error) { notice.textContent = error.message; start.disabled = !data?.recording.available; }
    });
    stop.addEventListener('click', () => stopSession().then(() => byId('replay-clock').textContent = '已停止').catch(e => notice.textContent = e.message));
    byId('replay-close').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
        // A queued close event from the previous run must not invalidate a reopened dialog.
        if (dialog.open) return;
        version++; releaseVideo(); stopSession().catch(() => {});
    });
    steps.addEventListener('change', () => { manual(); showStep(); });
    byId('replay-prev').addEventListener('click', () => { manual(); selectShot(visibleShots[visibleShots.indexOf(shotIndex) - 1]); });
    byId('replay-next').addEventListener('click', () => { manual(); selectShot(visibleShots[visibleShots.indexOf(shotIndex) + 1]); });
    byId('replay-shared-shortcut').addEventListener('click', () => { manual(); renderGroup('shared'); });
    byId('replay-shot').addEventListener('error', () => { byId('replay-image-error').hidden = false; });
    byId('replay-shot').addEventListener('load', () => { byId('replay-image-error').hidden = true; });
})();
