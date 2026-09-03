(() => {
    'use strict';
    if (window.__arenaAnnotationRecorder) return;
    window.__arenaAnnotationRecorder = true;

    const params = new URLSearchParams(location.search);
    const popupMode = window.parent === window && params.get('popup') === '1';
    const controlOrigin = params.get('control_origin') || '';
    const messageTarget = popupMode ? window.opener : window.parent;
    const context = {
        pack_id: params.get('pack') || '',
        task_id: params.get('task') || '',
        model_build: params.get('model') || '',
        round_position: Number(params.get('round') || 0),
        scoring_point_id: params.get('point') || '',
    };
    const state = {
        identity: {}, annotatorName: '', scoringPoints: [],
        verdicts: new Map(), evidence: new Map(), clips: new Map(), sessionEvidence: [], drafts: new Map(),
    };
    const unknownCategories = ['评估点设计不合理', '评估点无法人评', '资源/资产加载问题导致无法判定', '其他'];
    const lowInformationNotes = new Set(['差','不行','不好','无','na','n/a','ok','呵呵','垃圾','low','bad','poor','weak','no','nope','none','-','。','、']);
    let recorder = null;
    let chunks = [];
    let events = [];
    let startedAt = 0;
    let recordingContext = null;
    let recordingMode = null;
    let listenersAttached = false;
    let requestSequence = 0;
    let recordingTimer = null;
    let estimatedBytes = 0;

    function trustedMessageEvent(event) {
        return Boolean(controlOrigin && event.origin === controlOrigin && event.source === messageTarget);
    }
    function postToControl(message) {
        if (!messageTarget || messageTarget.closed || !controlOrigin) {
            setStatus('主标注页已关闭，无法保存；请从主页面重新打开', true);
            return false;
        }
        messageTarget.postMessage(message, controlOrigin);
        return true;
    }
    function substantiveNote(note) {
        const text = String(note || '').trim();
        if ([...text].length < 10) return false;
        const folded = text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
        return !lowInformationNotes.has(folded) && folded.length > 0;
    }
    function pointKey(roundPosition, pointId) { return `${roundPosition}\u0000${pointId}`; }
    function currentKey(pointId = context.scoring_point_id) { return pointKey(context.round_position, pointId); }
    function escapeHtml(value) {
        return String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    const toolbar = document.createElement('div');
    toolbar.id = 'arena-annotation-recorder';
    toolbar.style.cssText = [
        'position:fixed', 'right:10px', 'bottom:10px', 'z-index:2147483647',
        'display:flex', 'align-items:center', 'gap:6px', 'max-width:min(900px,calc(100vw - 20px))',
        'padding:7px 9px', 'border:1px solid #59677a', 'border-radius:8px',
        'background:rgba(12,17,24,.94)', 'color:#e8f1ff',
        'font:12px/1.25 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif',
        'box-shadow:0 3px 16px rgba(0,0,0,.5)'
    ].join(';');
    toolbar.innerHTML = `
        <span data-role="point" style="max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#9ec9ff"></span>
        <button data-action="record" type="button">开始单点评分录制</button>
        <button data-action="session" type="button">开始整场录制</button>
        <button data-action="shot" type="button">截图</button>
        <span style="max-width:330px;color:#9aa7b6">短流程用单点录制；长流程用整场录制后按评分点截片段。</span>
        <span data-role="status" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#aab7c8"></span>`;
    for (const button of toolbar.querySelectorAll('button')) {
        button.style.cssText = 'border:1px solid #52647b;border-radius:5px;background:#20334a;color:#fff;padding:4px 8px;cursor:pointer;font:inherit';
    }
    (document.body || document.documentElement).appendChild(toolbar);

    const pointLabel = toolbar.querySelector('[data-role="point"]');
    const statusLabel = toolbar.querySelector('[data-role="status"]');
    const recordButton = toolbar.querySelector('[data-action="record"]');
    const sessionButton = toolbar.querySelector('[data-action="session"]');
    const shotButton = toolbar.querySelector('[data-action="shot"]');
    let scoringPanel = null;
    let scoringBody = null;
    let identityLabel = null;

    function createScoringPanel() {
        if (!popupMode || scoringPanel) return;
        scoringPanel = document.createElement('aside');
        scoringPanel.id = 'arena-popup-scoring';
        scoringPanel.style.cssText = [
            'position:fixed', 'right:10px', 'top:10px', 'z-index:2147483646',
            'width:min(430px,calc(100vw - 20px))', 'max-height:calc(100vh - 76px)',
            'display:flex', 'flex-direction:column', 'overflow:hidden',
            'border:1px solid #59677a', 'border-radius:10px',
            'background:rgba(12,17,24,.96)', 'color:#e8f1ff',
            'font:12px/1.4 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif',
            'box-shadow:0 5px 24px rgba(0,0,0,.62)'
        ].join(';');
        scoringPanel.innerHTML = `
            <div data-role="header" style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border-bottom:1px solid #344152">
                <strong data-role="identity" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#cfe5ff">等待主标注页同步…</strong>
                <button data-action="collapse" type="button" style="flex:none;border:1px solid #52647b;border-radius:5px;background:#20334a;color:#fff;padding:4px 8px;cursor:pointer;font:inherit">收起评分</button>
            </div>
            <div data-role="body" style="overflow:auto;padding:8px"></div>`;
        (document.body || document.documentElement).appendChild(scoringPanel);
        scoringBody = scoringPanel.querySelector('[data-role="body"]');
        identityLabel = scoringPanel.querySelector('[data-role="identity"]');
        const collapseButton = scoringPanel.querySelector('[data-action="collapse"]');
        const applyCollapsed = collapsed => {
            scoringBody.hidden = collapsed;
            identityLabel.hidden = collapsed;
            collapseButton.textContent = collapsed ? '展开评分' : '收起评分';
            scoringPanel.style.width = collapsed ? 'auto' : 'min(430px,calc(100vw - 20px))';
            localStorage.setItem('arena-popup-scoring-collapsed', collapsed ? '1' : '0');
        };
        collapseButton.addEventListener('click', () => applyCollapsed(!scoringBody.hidden));
        applyCollapsed(localStorage.getItem('arena-popup-scoring-collapsed') === '1');
    }

    function setStatus(text, bad = false) {
        statusLabel.textContent = text;
        statusLabel.title = text;
        statusLabel.style.color = bad ? '#ff9a9a' : '#aab7c8';
    }
    function updatePoint() {
        pointLabel.textContent = context.scoring_point_id ? `评分点: ${context.scoring_point_id}` : '请先选择评分点';
        pointLabel.title = pointLabel.textContent;
    }
    function evidenceSummary(key) {
        const items = state.evidence.get(key) || [];
        const clips = state.clips.get(key) || [];
        if (!items.length && !clips.length) return '<span style="color:#718095">暂无证据</span>';
        return [
            ...items.map(item => `<a href="${escapeHtml(new URL(item.url, controlOrigin).href)}" target="_blank" style="color:#8fc5ff">${item.kind === 'video' ? '录屏' : item.kind === 'screenshot' ? '截图' : '输入日志'}</a>`),
            ...clips.map(item => `<span style="color:#8fc5ff">整场片段 ${formatDuration(item.start_ms)}–${formatDuration(item.end_ms)}</span>`),
        ].join(' · ');
    }
    function popupSessionPairs() {
        const rows = state.sessionEvidence || [];
        return rows.filter(item => item.kind === 'session_video').map(video => ({
            video,
            inputlog: rows.find(item => item.kind === 'session_inputlog' && item.duration_ms === video.duration_ms && Math.abs(new Date(item.created_at) - new Date(video.created_at)) <= 10000),
        })).filter(pair => pair.inputlog);
    }
    function waitForVideoEvent(video, type, timeoutMs = 10000) {
        return new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error(`${type} 超时`)), timeoutMs);
            video.addEventListener(type, () => { clearTimeout(timer); resolve(); }, {once: true});
            video.addEventListener('error', () => { clearTimeout(timer); reject(new Error('录像读取失败')); }, {once: true});
        });
    }
    async function submitPopupClip(editor) {
        const pair = popupSessionPairs().find(item => item.video.id === editor.querySelector('[data-role="session-select"]').value);
        if (!pair || !context.scoring_point_id) return setStatus('请选择整场录像和评分点', true);
        const startMs = Math.round(Number(editor.querySelector('[data-role="clip-start"]').value) * 1000);
        const endMs = Math.round(Number(editor.querySelector('[data-role="clip-end"]').value) * 1000);
        const video = editor.querySelector('video');
        let frame = null, frameError = '';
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
            frame = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
            if (!frame) frameError = '浏览器返回空截图';
        } catch (error) { frameError = error.message; }
        const requestId = `clip-${Date.now()}-${++requestSequence}`;
        postToControl({
            type: 'annotation-clip-submit', request_id: requestId,
            payload: {...context, annotator_name: state.annotatorName, source_evidence_id: pair.video.id,
                source_inputlog_id: pair.inputlog.id, start_ms: startMs, end_ms: endMs,
                note: editor.querySelector('[data-role="clip-note"]').value.trim(), frame_error: frameError},
            frame,
        });
        setStatus('正在保存整场录像片段…');
    }
    function renderScoringPanel() {
        if (!popupMode) return;
        createScoringPanel();
        identityLabel.textContent = `${state.identity.task_title || context.task_id} · ${state.identity.adapter_id || context.model_build} · 第 ${state.identity.round_number || context.round_position + 1} 轮`;
        if (!state.scoringPoints.length) {
            scoringBody.innerHTML = '<p style="color:#91a0b2">等待主标注页发送评分点…</p>';
            return;
        }
        const sessionPairs = popupSessionPairs();
        const sessionEditor = sessionPairs.length ? `<section data-role="session-editor" style="margin-bottom:8px;padding:8px;border:1px solid #38536e;border-radius:7px;background:#101925">
            <strong style="color:#cfe5ff">整场录像片段</strong><p style="margin:3px 0;color:#91a0b2">先点评分点，再从整场录像选择起止时间。</p>
            <select data-role="session-select" style="width:100%;padding:4px;background:#111923;color:#fff;border:1px solid #465468">${sessionPairs.map((pair, index) => `<option value="${escapeHtml(pair.video.id)}">整场 ${index + 1} · ${formatDuration(pair.video.duration_ms)}</option>`).join('')}</select>
            <video controls preload="metadata" style="width:100%;max-height:190px;margin-top:5px;background:#000" src="${escapeHtml(new URL(sessionPairs[0].video.preview_url, location.origin).href)}"></video>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:5px;margin-top:5px"><label>起点秒<input data-role="clip-start" type="number" min="0" step=".1" value="0" style="width:100%"></label><label>终点秒<input data-role="clip-end" type="number" min="0" step=".1" value="5" style="width:100%"></label></div>
            <input data-role="clip-note" placeholder="片段备注（可选）" style="width:100%;margin-top:5px"><button data-role="clip-save" type="button" style="margin-top:5px">保存到当前评分点</button>
        </section>` : '<p style="color:#718095">整场录制停止并上传后，可在这里为评分点选片段。</p>';
        scoringBody.innerHTML = sessionEditor + state.scoringPoints.map(point => {
            const key = currentKey(point.point_id);
            const row = state.verdicts.get(key) || {};
            const draft = state.drafts.get(key) || {};
            const category = draft.note_category || row.note_category || unknownCategories[0];
            const note = draft.note ?? row.note ?? '';
            return `<article data-point="${escapeHtml(point.point_id)}" style="margin-bottom:8px;padding:8px;border:1px solid ${context.scoring_point_id === point.point_id ? '#4a9eff' : '#344152'};border-radius:7px;background:#171e27">
                <div style="display:flex;gap:6px;align-items:center"><code style="color:#8fc5ff">${escapeHtml(point.point_id)}</code><span data-role="saved" style="margin-left:auto;color:#82d991">${row.verdict ? '已保存' : ''}</span></div>
                <p style="margin:5px 0;color:#bac6d4"><b style="color:#8190a2">怎么测：</b>${escapeHtml(point.operation)}</p>
                <p style="margin:5px 0;color:#bac6d4"><b style="color:#8190a2">通过标准：</b>${escapeHtml(point.expected_result)}</p>
                <div data-role="buttons" style="display:grid;grid-template-columns:repeat(3,1fr);gap:4px;margin:7px 0">
                    ${[['pass','通过'],['fail','不通过'],['unknown','无法判断']].map(([value,label]) => `<button type="button" data-verdict="${value}" style="padding:5px;border:1px solid ${row.verdict === value ? '#4a9eff' : '#465468'};border-radius:5px;background:${row.verdict === value ? '#214668' : '#222c38'};color:#fff;cursor:pointer">${label}</button>`).join('')}
                </div>
                <label data-role="category" style="display:${row.verdict === 'unknown' ? 'block' : 'none'};margin-bottom:5px;color:#9fadc0">原因类别<select style="display:block;width:100%;margin-top:3px;padding:5px;background:#111923;color:#fff;border:1px solid #465468;border-radius:4px">${unknownCategories.map(value => `<option ${value === category ? 'selected' : ''}>${escapeHtml(value)}</option>`).join('')}</select></label>
                <textarea data-role="note" rows="2" placeholder="不通过/无法判断须具体说明，至少 10 字" style="width:100%;padding:6px;resize:vertical;background:#111923;color:#fff;border:1px solid #465468;border-radius:4px">${escapeHtml(note)}</textarea>
                <div data-role="evidence" style="margin-top:5px;color:#8190a2">证据：${evidenceSummary(key)}</div>
            </article>`;
        }).join('');
        const sessionEditorElement = scoringBody.querySelector('[data-role="session-editor"]');
        if (sessionEditorElement) {
            const select = sessionEditorElement.querySelector('[data-role="session-select"]');
            select.addEventListener('change', () => {
                const pair = popupSessionPairs().find(item => item.video.id === select.value);
                sessionEditorElement.querySelector('video').src = new URL(pair.video.preview_url, location.origin).href;
            });
            sessionEditorElement.querySelector('[data-role="clip-save"]').addEventListener('click', () => submitPopupClip(sessionEditorElement));
        }
        scoringBody.querySelectorAll('article').forEach(card => {
            const pointId = card.dataset.point;
            card.addEventListener('click', event => {
                if (event.target.closest('button,textarea,select,a')) return;
                context.scoring_point_id = pointId;
                updatePoint();
                renderScoringPanel();
            });
            const key = currentKey(pointId);
            const noteInput = card.querySelector('[data-role="note"]');
            const categoryInput = card.querySelector('[data-role="category"] select');
            const saveDraft = () => state.drafts.set(key, {note: noteInput.value, note_category: categoryInput.value});
            noteInput.addEventListener('input', saveDraft);
            categoryInput.addEventListener('change', saveDraft);
            card.querySelectorAll('[data-verdict]').forEach(button => button.addEventListener('click', () => submitPopupVerdict(card, pointId, button.dataset.verdict)));
        });
    }
    function submitPopupVerdict(card, pointId, verdict) {
        context.scoring_point_id = pointId;
        updatePoint();
        const note = card.querySelector('[data-role="note"]').value.trim();
        const noteCategory = card.querySelector('[data-role="category"] select').value;
        card.querySelector('[data-role="category"]').style.display = verdict === 'unknown' ? 'block' : 'none';
        if (['fail', 'unknown'].includes(verdict) && !substantiveNote(note)) {
            setStatus('备注请具体描述现象、期望和出问题步骤（至少 10 字）', true);
            return;
        }
        if (verdict === 'unknown' && !unknownCategories.includes(noteCategory)) {
            setStatus('无法判断必须选择原因类别', true);
            return;
        }
        const key = currentKey(pointId);
        if (verdict === 'fail' && !(state.evidence.get(key) || []).some(item => ['screenshot','video','inputlog'].includes(item.kind)) && !(state.clips.get(key) || []).length) {
            setStatus('不通过需要先附截图或合格录屏', true);
            return;
        }
        const requestId = `verdict-${Date.now()}-${++requestSequence}`;
        const payload = {...context, scoring_point_id: pointId, annotator_name: state.annotatorName, verdict, note, note_category: verdict === 'unknown' ? noteCategory : null};
        if (postToControl({type: 'annotation-verdict-submit', request_id: requestId, payload})) setStatus('正在保存判定…');
    }

    function canvas() {
        const candidates = [...document.querySelectorAll('canvas')];
        return candidates.sort((a, b) => (b.width * b.height) - (a.width * a.height))[0] || null;
    }
    function sendEvidence(kind, blob, durationMs = null, note = '', boundContext = context) {
        if (!boundContext.scoring_point_id) {
            setStatus('未绑定评分点或轮次，证据未保存', true);
            return;
        }
        const requestId = `evidence-${Date.now()}-${++requestSequence}`;
        if (postToControl({
            type: 'annotation-evidence', request_id: requestId, kind, blob, duration_ms: durationMs,
            note, annotator_name: state.annotatorName, context: {...boundContext},
        })) setStatus(`${kind.includes('video') ? '视频' : kind.includes('inputlog') ? '输入日志' : '截图'}待上传…`);
    }
    function relativeEvent(event) {
        const targetCanvas = canvas();
        const rect = targetCanvas?.getBoundingClientRect();
        return {
            type: event.type,
            t_ms: Math.round(performance.now() - startedAt),
            key: event.key,
            code: event.code,
            repeat: event.repeat,
            button: event.button,
            buttons: event.buttons,
            client_x: event.clientX,
            client_y: event.clientY,
            canvas_x: rect && event.clientX !== undefined ? Math.round(event.clientX - rect.left) : undefined,
            canvas_y: rect && event.clientY !== undefined ? Math.round(event.clientY - rect.top) : undefined,
            delta_x: event.deltaX,
            delta_y: event.deltaY,
            delta_z: event.deltaZ,
        };
    }
    function logEvent(event) {
        if (!startedAt || event.target.closest?.('#arena-annotation-recorder,#arena-popup-scoring')) return;
        events.push(relativeEvent(event));
    }
    const inputTypes = ['keydown', 'keyup', 'mousedown', 'mouseup', 'mousemove', 'click', 'wheel'];
    function attachListeners() {
        if (listenersAttached) return;
        inputTypes.forEach(type => window.addEventListener(type, logEvent, {capture: true, passive: true}));
        listenersAttached = true;
    }
    function detachListeners() {
        if (!listenersAttached) return;
        inputTypes.forEach(type => window.removeEventListener(type, logEvent, {capture: true}));
        listenersAttached = false;
    }

    function formatDuration(ms) {
        const seconds = Math.max(0, Math.floor(ms / 1000));
        return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
    }
    function formatBytes(bytes) {
        if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
        return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
    }
    function updateRecordingStatus() {
        if (!startedAt) return;
        const duration = performance.now() - startedAt;
        const prefix = recordingMode === 'session' ? '整场录制中' : '单点录制中';
        const warning = estimatedBytes > 500 * 1024 * 1024 ? ' · 已超过 500MB，请考虑停止' : '';
        setStatus(`${prefix} ${formatDuration(duration)} · 约 ${formatBytes(estimatedBytes)}${warning}`, Boolean(warning));
    }
    function startRecording(mode = 'point') {
        if (mode === 'point' && !context.scoring_point_id) {
            setStatus('请先选择评分点', true);
            return;
        }
        const target = canvas();
        if (!target || !target.captureStream || !window.MediaRecorder) {
            setStatus('此浏览器或游戏 canvas 不支持录制', true);
            return;
        }
        try {
            const stream = target.captureStream(30);
            const preferred = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']
                .find(type => MediaRecorder.isTypeSupported(type));
            recorder = new MediaRecorder(stream, preferred ? {mimeType: preferred} : undefined);
            chunks = [];
            events = [];
            estimatedBytes = 0;
            recordingMode = mode;
            recordingContext = {...context, scoring_point_id: mode === 'session' ? '__session__' : context.scoring_point_id};
            startedAt = performance.now();
            attachListeners();
            recorder.ondataavailable = event => {
                if (!event.data.size) return;
                chunks.push(event.data);
                estimatedBytes += event.data.size;
                updateRecordingStatus();
            };
            recorder.onerror = event => setStatus(`录制失败: ${event.error?.message || 'unknown error'}`, true);
            recorder.onstop = () => {
                const duration = Math.max(0, Math.round(performance.now() - startedAt));
                const finishedMode = recordingMode;
                clearInterval(recordingTimer);
                recordingTimer = null;
                detachListeners();
                const recording = new Blob(chunks, {type: recorder.mimeType || 'video/webm'});
                const log = new Blob([JSON.stringify({
                    format: 'threejs-arena-inputlog-v1',
                    started_at: new Date(Date.now() - duration).toISOString(),
                    duration_ms: duration,
                    context: {...recordingContext}, events,
                }, null, 2)], {type: 'application/json'});
                startedAt = 0;
                const strongEvents = events.filter(event => ['keydown','keyup','mousedown','mouseup','click','wheel'].includes(event.type)).length;
                const moveEvents = events.filter(event => event.type === 'mousemove').length;
                if (duration < 3000) {
                    setStatus(`录制时间太短（${(duration / 1000).toFixed(1)} 秒），请重录；静态问题建议改用截图`, true);
                } else if (finishedMode === 'point' && strongEvents === 0 && moveEvents < 3) {
                    setStatus('没有记录到键盘/鼠标操作；请重录并实际操作，或改用截图', true);
                } else {
                    const prefix = finishedMode === 'session' ? 'session_' : '';
                    sendEvidence(`${prefix}inputlog`, log, duration, '', recordingContext);
                    sendEvidence(`${prefix}video`, recording, duration, '', recordingContext);
                }
                recorder.stream.getTracks().forEach(track => track.stop());
                recorder = null;
                recordingContext = null;
                recordingMode = null;
                recordButton.textContent = '开始单点评分录制';
                sessionButton.textContent = '开始整场录制';
                recordButton.disabled = false;
                sessionButton.disabled = false;
            };
            recorder.start(1000);
            recordButton.disabled = mode === 'session';
            sessionButton.disabled = mode === 'point';
            if (mode === 'session') sessionButton.textContent = '停止整场录制';
            else recordButton.textContent = '停止单点评分录制';
            recordingTimer = setInterval(updateRecordingStatus, 500);
            updateRecordingStatus();
        } catch (error) {
            startedAt = 0;
            recordingContext = null;
            detachListeners();
            recorder = null;
            setStatus(`无法开始录制: ${error.message}`, true);
        }
    }
    function stopRecording() {
        if (recorder && recorder.state !== 'inactive') recorder.stop();
    }

    function screenshot() {
        if (!context.scoring_point_id) {
            setStatus('请先选择评分点', true);
            return;
        }
        const target = canvas();
        if (!target) {
            setStatus('没有找到游戏 canvas', true);
            return;
        }
        setStatus('等待下一帧截图…');
        requestAnimationFrame(() => requestAnimationFrame(() => {
            try {
                const probe = document.createElement('canvas');
                probe.width = 16;
                probe.height = 16;
                const ctx = probe.getContext('2d', {willReadFrequently: true});
                ctx.drawImage(target, 0, 0, 16, 16);
                const pixels = ctx.getImageData(0, 0, 16, 16).data;
                let allBlack = true;
                for (let index = 0; index < pixels.length; index += 4) {
                    if (pixels[index] > 2 || pixels[index + 1] > 2 || pixels[index + 2] > 2) { allBlack = false; break; }
                }
                target.toBlob(blob => {
                    if (!blob) return setStatus('canvas 截图返回空数据', true);
                    if (allBlack) return setStatus('截图疑似全黑，请重试（可能未保留绘制缓冲）', true);
                    sendEvidence('screenshot', blob, null);
                }, 'image/png');
            } catch (error) {
                setStatus(`截图失败: ${error.message}`, true);
            }
        }));
    }

    recordButton.addEventListener('click', () => recorder ? stopRecording() : startRecording('point'));
    sessionButton.addEventListener('click', () => recorder ? stopRecording() : startRecording('session'));
    shotButton.addEventListener('click', screenshot);
    window.addEventListener('message', event => {
        if (!trustedMessageEvent(event)) return;
        const message = event.data;
        if (!message) return;
        if (message.type === 'annotation-bind') {
            if (recorder && recordingMode === 'point') stopRecording();
            Object.assign(context, message.context || {});
            updatePoint();
            if (!recorder) setStatus(context.scoring_point_id ? '已绑定，可录制' : '请选择评分点');
        }
        if (message.type === 'annotation-popup-bind' && popupMode) {
            Object.assign(context, message.context || {});
            state.identity = message.identity || {};
            state.annotatorName = message.annotator_name || '';
            state.scoringPoints = message.scoring_points || [];
            state.verdicts = new Map((message.verdicts || []).map(row => [pointKey(row.round_position, row.scoring_point_id), row]));
            state.evidence = new Map();
            state.clips = new Map();
            state.sessionEvidence = message.session_evidence || [];
            for (const item of message.evidence || []) {
                const key = pointKey(item.round_position, item.scoring_point_id);
                if (!state.evidence.has(key)) state.evidence.set(key, []);
                state.evidence.get(key).push(item);
            }
            for (const item of message.clips || []) {
                const key = pointKey(item.round_position, item.scoring_point_id);
                if (!state.clips.has(key)) state.clips.set(key, []);
                state.clips.get(key).push(item);
            }
            if (!context.scoring_point_id) context.scoring_point_id = state.scoringPoints[0]?.point_id || '';
            updatePoint();
            renderScoringPanel();
            setStatus(state.annotatorName ? '评分面板已同步' : '主页面未填写标注员姓名', !state.annotatorName);
        }
        if (message.type === 'annotation-evidence-result' && popupMode) {
            if (message.ok) {
                if (message.item.scoring_point_id === '__session__') state.sessionEvidence.push(message.item);
                else {
                    const key = pointKey(message.item.round_position, message.item.scoring_point_id);
                    if (!state.evidence.has(key)) state.evidence.set(key, []);
                    state.evidence.get(key).push(message.item);
                }
                renderScoringPanel();
                setStatus(message.item.scoring_point_id === '__session__' ? '整场证据已保存，可回主页面截取片段' : '证据已保存');
            } else setStatus(`证据上传失败：${message.error}`, true);
        }
        if (message.type === 'annotation-clip-result' && popupMode) {
            if (message.ok) {
                const item = message.item;
                const key = pointKey(item.round_position, item.scoring_point_id);
                if (!state.clips.has(key)) state.clips.set(key, []);
                state.clips.get(key).push(item);
                renderScoringPanel();
                setStatus(item.frame_error ? `片段已保存；抽帧失败：${item.frame_error}` : '片段已保存');
            } else setStatus(`片段保存失败：${message.error}`, true);
        }
        if (message.type === 'annotation-verdict-result' && popupMode) {
            if (message.ok) {
                const row = message.row;
                const key = pointKey(row.round_position, row.scoring_point_id);
                state.verdicts.set(key, row);
                state.drafts.delete(key);
                renderScoringPanel();
                setStatus('判定已保存并同步到主页面');
            } else setStatus(`判定保存失败：${message.error}`, true);
        }
        if (message.type === 'annotation-viewport-resized') {
            window.dispatchEvent(new Event('resize'));
        }
    });
    createScoringPanel();
    updatePoint();
    setStatus('录制器已就绪');
    if (popupMode) postToControl({type: 'annotation-popup-ready'});
    else postToControl({type: 'annotation-recorder-ready'});
})();
