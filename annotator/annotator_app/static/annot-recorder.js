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
        verdicts: new Map(), evidence: new Map(), drafts: new Map(),
    };
    const unknownCategories = ['评估点设计不合理', '评估点无法人评', '资源/资产加载问题导致无法判定', '其他'];
    const lowInformationNotes = new Set(['差','不行','不好','无','na','n/a','ok','呵呵','垃圾','low','bad','poor','weak','no','nope','none','-','。','、']);
    let recorder = null;
    let chunks = [];
    let events = [];
    let startedAt = 0;
    let recordingContext = null;
    let listenersAttached = false;
    let requestSequence = 0;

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
        <button data-action="record" type="button">开始录制</button>
        <button data-action="shot" type="button">截图</button>
        <span style="max-width:300px;color:#9aa7b6">静态问题优先截图；需演示操作过程才用录屏。</span>
        <span data-role="status" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#aab7c8"></span>`;
    for (const button of toolbar.querySelectorAll('button')) {
        button.style.cssText = 'border:1px solid #52647b;border-radius:5px;background:#20334a;color:#fff;padding:4px 8px;cursor:pointer;font:inherit';
    }
    (document.body || document.documentElement).appendChild(toolbar);

    const pointLabel = toolbar.querySelector('[data-role="point"]');
    const statusLabel = toolbar.querySelector('[data-role="status"]');
    const recordButton = toolbar.querySelector('[data-action="record"]');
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
        if (!items.length) return '<span style="color:#718095">暂无证据</span>';
        return items.map(item => `<a href="${escapeHtml(new URL(item.url, controlOrigin).href)}" target="_blank" style="color:#8fc5ff">${item.kind === 'video' ? '录屏' : item.kind === 'screenshot' ? '截图' : '输入日志'}</a>`).join(' · ');
    }
    function renderScoringPanel() {
        if (!popupMode) return;
        createScoringPanel();
        identityLabel.textContent = `${state.identity.task_title || context.task_id} · ${state.identity.adapter_id || context.model_build} · 第 ${state.identity.round_number || context.round_position + 1} 轮`;
        if (!state.scoringPoints.length) {
            scoringBody.innerHTML = '<p style="color:#91a0b2">等待主标注页发送评分点…</p>';
            return;
        }
        scoringBody.innerHTML = state.scoringPoints.map(point => {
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
        if (verdict === 'fail' && !(state.evidence.get(key) || []).some(item => ['screenshot','video','inputlog'].includes(item.kind))) {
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
            setStatus('未绑定评分点，证据未保存', true);
            return;
        }
        const requestId = `evidence-${Date.now()}-${++requestSequence}`;
        if (postToControl({
            type: 'annotation-evidence', request_id: requestId, kind, blob, duration_ms: durationMs,
            note, annotator_name: state.annotatorName, context: {...boundContext},
        })) setStatus(`${kind === 'video' ? '视频' : kind === 'inputlog' ? '输入日志' : '截图'}待上传…`);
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

    function startRecording() {
        if (!context.scoring_point_id) {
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
            recordingContext = {...context};
            startedAt = performance.now();
            attachListeners();
            recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
            recorder.onerror = event => setStatus(`录制失败: ${event.error?.message || 'unknown error'}`, true);
            recorder.onstop = () => {
                const duration = Math.max(0, Math.round(performance.now() - startedAt));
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
                } else if (strongEvents === 0 && moveEvents < 3) {
                    setStatus('没有记录到键盘/鼠标操作；请重录并实际操作，或改用截图', true);
                } else {
                    sendEvidence('inputlog', log, duration, '', recordingContext);
                    sendEvidence('video', recording, duration, '', recordingContext);
                }
                recorder.stream.getTracks().forEach(track => track.stop());
                recorder = null;
                recordingContext = null;
                recordButton.textContent = '开始录制';
            };
            recorder.start(1000);
            recordButton.textContent = '停止录制';
            setStatus('录制中（视频 + 输入）');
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

    recordButton.addEventListener('click', () => recorder ? stopRecording() : startRecording());
    shotButton.addEventListener('click', screenshot);
    window.addEventListener('message', event => {
        if (!trustedMessageEvent(event)) return;
        const message = event.data;
        if (!message) return;
        if (message.type === 'annotation-bind') {
            if (recorder) stopRecording();
            Object.assign(context, message.context || {});
            updatePoint();
            setStatus(context.scoring_point_id ? '已绑定，可录制' : '请选择评分点');
        }
        if (message.type === 'annotation-popup-bind' && popupMode) {
            Object.assign(context, message.context || {});
            state.identity = message.identity || {};
            state.annotatorName = message.annotator_name || '';
            state.scoringPoints = message.scoring_points || [];
            state.verdicts = new Map((message.verdicts || []).map(row => [pointKey(row.round_position, row.scoring_point_id), row]));
            state.evidence = new Map();
            for (const item of message.evidence || []) {
                const key = pointKey(item.round_position, item.scoring_point_id);
                if (!state.evidence.has(key)) state.evidence.set(key, []);
                state.evidence.get(key).push(item);
            }
            if (!context.scoring_point_id) context.scoring_point_id = state.scoringPoints[0]?.point_id || '';
            updatePoint();
            renderScoringPanel();
            setStatus(state.annotatorName ? '评分面板已同步' : '主页面未填写标注员姓名', !state.annotatorName);
        }
        if (message.type === 'annotation-evidence-result' && popupMode) {
            if (message.ok) {
                const key = pointKey(message.item.round_position, message.item.scoring_point_id);
                if (!state.evidence.has(key)) state.evidence.set(key, []);
                state.evidence.get(key).push(message.item);
                renderScoringPanel();
                setStatus('证据已保存');
            } else setStatus(`证据上传失败：${message.error}`, true);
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
