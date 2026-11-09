/* Multi-round task detail; opens the existing rubric/video inspector. */
let selectedTrajectory = null;
const trajectoryStatus = document.getElementById('trajectory-status');
const trajectoryReport = document.getElementById('trajectory-report');
const trajectoryPercent = value => value == null ? 'N/A' : `${(100 * value).toFixed(1)}%`;
const trajectoryState = value => ({queued: '排队中', pending: '准备中', judging: '评测中', completed: '已结束', unmeasurable: '不可测', failed: '失败', cancelled: '已取消', missing: '缺少本轮结果'}[value] || value);
const trajectoryCount = count => count.total === 0 ? 'N/A（无项目）' :
    count.evaluated === 0 ? `N/A（${count.total} 项未评判）` :
    `${trajectoryPercent(count.rate)} · ${count.passed}/${count.evaluated}` +
    (count.evaluated < count.total ? `（${count.total - count.evaluated} 项未评判）` : '');
const trajectoryTrackScore = score => {
    if (!score) return 'N/A（缺少评分范围）';
    if (score.applicable === false || score.applicable_rounds === 0) return 'N/A（无适用项）';
    if (score.score_exact && score.score != null) return trajectoryPercent(score.score);
    if (score.score_lower != null && score.score_upper != null) {
        return `${trajectoryPercent(score.score_lower)}–${trajectoryPercent(score.score_upper)}（${score.processing_completed === false ? '评分未完成' : '非精确分数'}）`;
    }
    return 'N/A（未完成）';
};
const trajectoryTrackCells = scores => ['public', 'hidden', 'combined'].map(
    track => `<td>${trajectoryTrackScore(scores?.[track])}</td>`).join('');
let trajectoryVersion = 0;

async function showTrajectory(id) {
    try {
        const response = await fetch(`${API}/api/trajectories/${encodeURIComponent(id)}`);
        if (!response.ok) throw new Error('读取汇总失败');
        const data = await response.json();
        const latest = [...data.rounds].reverse().find(row => row.task_id);
        if (latest) await showResults(latest.task_id);
        else showView('tasks');
    } catch { showView('tasks'); }
}

async function loadTaskTrajectory(taskId) {
    const version = ++trajectoryVersion;
    selectedTrajectory = null;
    const panel = document.getElementById('task-trajectory');
    panel.classList.add('hidden');
    trajectoryReport.replaceChildren();
    try {
        const response = await fetch(`${API}/api/trajectories`);
        if (!response.ok) return;
        const reports = await response.json();
        const details = await Promise.all(reports.map(async report => {
            const response = await fetch(`${API}/api/trajectories/${encodeURIComponent(report.id)}`);
            return response.ok ? response.json() : null;
        }));
        if (version !== trajectoryVersion || currentTaskId !== taskId) return;
        const report = details.find(data => data?.rounds.some(row => row.task_id === taskId));
        if (!report) return;
        selectedTrajectory = report.id;
        panel.classList.remove('hidden');
        await loadTrajectory(report);
    } catch (error) { console.warn('Could not load round summary:', error); }
}

async function loadTrajectory(cachedData) {
    const version = ++trajectoryVersion;
    trajectoryStatus.textContent = '正在读取…';
    try {
        let data = cachedData;
        if (!data) {
            const response = await fetch(`${API}/api/trajectories/${encodeURIComponent(selectedTrajectory)}`);
            if (!response.ok) throw new Error('读取失败，请刷新重试。');
            data = await response.json();
        }
        if (version !== trajectoryVersion) return;
        document.getElementById('trajectory-title').textContent = data.title;
        if (data.scoring_protocol === 'rubric_cp_v1') {
            trajectoryStatus.textContent = `${data.integrity_error ? '输入或评分规格已变更，报告不可用于完整题目计分' : data.complete ? '已声明范围的全部 CP 已有精确分数' : data.finished ? '评测已结束，部分 CP 缺少精确分数或末轮声明' : '评测进行中，点击刷新查看更新'}。Judge：${data.judge_harness}。`;
            const rows = data.rounds.map(row => `<tr><th scope="row">cp${row.checkpoint ?? row.round}</th><td>${esc(trajectoryState(row.status))}</td>
                ${trajectoryTrackCells(row.score_tracks)}<td>${row.counts.passed}</td><td>${row.counts.failed}</td><td>${row.counts.unknown}</td>
                <td>${trajectoryPercent(row.coverage)}</td><td>${row.task_id ? `<button type="button" data-round-task="${esc(row.task_id)}">查看 cp${row.round} 详情</button>` : '尚未采集'}</td></tr>`).join('');
            const finalLabel = data.final_checkpoint_declared ? `末轮 CP${data.final_checkpoint}` : '末轮未声明';
            trajectoryReport.innerHTML = `<div class="trajectory-table"><table><caption>按原始父评分点计分</caption><thead><tr><th>范围</th><th>Public</th><th>Hidden</th><th>Public + Hidden</th></tr></thead><tbody>
                <tr><th scope="row">全轨迹（适用轮次等权）</th>${trajectoryTrackCells(data.trajectory_scores)}</tr>
                <tr><th scope="row">${esc(finalLabel)}</th>${trajectoryTrackCells(data.final_scores)}</tr></tbody></table></div>
                <div class="trajectory-table"><table><caption>每轮原始评分点与证据</caption><thead><tr><th>轮次</th><th>状态</th><th>Public</th><th>Hidden</th><th>Public + Hidden</th><th>PASS</th><th>FAIL</th><th>UNKNOWN</th><th>父项覆盖率</th><th>详情</th></tr></thead><tbody>${rows}</tbody></table></div>
                <p class="trajectory-explanation">各轨道保留全部原始父项权重。UNKNOWN 保留在分母中，显示分数区间；已判部分通过率仅作诊断。父项因一个子项 FAIL 判零后，仍需完成其余子项评分。Hidden 只在冻结规格声明的轮次适用；未适用不记零分，也不回填旧轮次。末轮必须明确声明，不取最后已有结果。</p>
                <p class="trajectory-explanation">当前页面为评分诊断；三种统计视图不会把单次判分升级为重复验证或正式排名。</p>`;
            trajectoryReport.querySelectorAll('[data-round-task]').forEach(button => button.addEventListener('click', () => showResults(button.dataset.roundTask)));
            return;
        }
        trajectoryStatus.textContent = `${data.complete ? '评测已结束' : '评测进行中，点击刷新查看更新'}。Judge：${data.judge_harness}。录像：${data.record_video ? '开启' : '关闭'}。`;
        const rows = data.rounds.map(row => `<tr><th scope="row">cp${row.round}</th><td>${esc(trajectoryState(row.status))}${row.run_status === 'unmeasurable' && row.status !== 'unmeasurable' ? ' / 不可测' : ''}${row.recovery ? '<br><small>原判词恢复</small>' : ''}</td>
            <td>${trajectoryCount(row.counts.new)}</td><td>${trajectoryCount(row.counts.reg)}</td><td>${trajectoryCount(row.counts.rem_behavior)}</td><td>${trajectoryCount(row.counts.rem_field)}</td>
            <td>${row.task_id ? `<button type="button" data-round-task="${esc(row.task_id)}" aria-pressed="${row.task_id === currentTaskId}">${row.task_id === currentTaskId ? `cp${row.round} 当前详情` : `查看 cp${row.round} 详情`}</button>` : '等待创建'}</td></tr>`).join('');
        const rounds = data.rounds.length;
        const survivalRows = data.rounds.map(row => `<tr><th scope="row">cp${row.round} 引入</th>${Array.from({length: rounds}, (_, i) => {
            const cell = data.survival.find(value => value.introduced === row.round && value.round === i + 1);
            return `<td>${cell ? (cell.rate == null ? `N/A${cell.total ? `（缺 ${cell.total - cell.evaluated} 项判词）` : '（无活跃 cohort）'}` : `${trajectoryPercent(cell.rate)} (${cell.passed}/${cell.total})`) + (cell.retired ? `；退役 ${cell.retired}` : '') : '—'}</td>`;
        }).join('')}</tr>`).join('');
        trajectoryReport.innerHTML = `<div class="trajectory-table"><table><caption>全轮汇总 · 选择轮次，在下方查看游戏、评分项和证据</caption><thead><tr><th>轮次</th><th>状态</th><th>New 新生效</th><th>Regression 旧要求</th><th>Removal 行为缺席</th><th>Removal 字段缺席</th><th>本轮详情</th></tr></thead><tbody>${rows}</tbody></table></div>
            <p class="trajectory-explanation">Regression 是旧要求通过率，越高越好；不是退化事件率，也不是 fix。明确的 FAIL 计入分母；缺失判词与基础设施不可测不记为零分。截图按 rubric 分组；录像是原 Judge 会话的实际画面。</p>
            <details><summary>更多跨轮统计与计分说明</summary><h3>Survival：引入时通过的要求，后来还通过吗？</h3>
            <div class="trajectory-table"><table><thead><tr><th>初始 cohort</th>${data.rounds.map(row => `<th>cp${row.round}</th>`).join('')}</tr></thead><tbody>${survivalRows}</tbody></table></div>
            <p class="trajectory-explanation">只追踪引入时 PASS 的判据。退役/替换显式剔除；缺失判词显示 N/A，可恢复为 PASS，不使用不可逆死亡定义。</p>
            <h3>PASS → FAIL 事件：${data.regression_events.length}</h3>
            <p>${data.regression_events.length ? data.regression_events.map(event => `cp${event.round}：${esc(event.criterion_id)}（相关系统${event.touched == null ? '是否改动未知' : event.touched ? '已改动' : '未改动'}）`).join('<br>') : '已完成且可比的相邻轮次中暂无事件。'}</p>
            <details class="trajectory-method"><summary>计分口径与实验限制</summary><p>榜单合成分：Trajectory ${trajectoryPercent(data.trajectory)}；Final ${trajectoryPercent(data.final)}。权重 new/reg/rem = 0.4/0.4/0.2，空分量权重重归一；只用于榜单。未完成时是部分结果。</p>
            <p>Tax：N/A（无 one-shot 对照）。pass^n：N/A（无独立重复运行）。</p><ul>${data.notes.map(note => `<li>${esc(note)}</li>`).join('')}</ul></details></details>`;
        trajectoryReport.querySelectorAll('[data-round-task]').forEach(button => button.addEventListener('click', () => showResults(button.dataset.roundTask)));
    } catch (error) { if (version === trajectoryVersion) trajectoryStatus.textContent = error.message; }
}
document.getElementById('trajectory-refresh').addEventListener('click', () => loadTrajectory());
const linkedTrajectory = new URLSearchParams(location.search).get('trajectory');
if (linkedTrajectory) showTrajectory(linkedTrajectory);
