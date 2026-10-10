// 配方：早餐桌冲刺 · 末轮倾斜托盘（传送用法）
// 验证目标：末段托盘"在场且在工作"——传送上去后，倾斜角序列应持续变化。
// 字段定位：__arena_state 暴露表里有 in_tray_section / tray_tilt_angle（见 inject-guide.md 第 5 节）。
// 关键坑（通用）：路线多为懒构建（段随玩家推进生成），开局直接 find 会扑空——
// 先逐步推 playerS 让构建循环把末段建出来，目标段出现后再落位。
export const inject = 'G, route';
export const start = ['Enter'];

export async function run({ page, state, press, waitForTimeout, screenshot }) {
  // 传送（懒构建过路模式）：推进 playerS 触发懒构建；过路期间每帧强制复活（phase='running'），
  // 途中撞到障碍死掉会被下一帧救活，只有最终落位（盘面中央、安全）后停止干预。
  const tp = await page.evaluate(async () => {
    const { G, route } = window.__INJ;
    for (let i = 0; i < 120; i++) {
      G.playerS += 150;                                  // 推进；构建循环每帧补建到 playerS+VIEW_AHEAD+160
      if (G.phase !== 'running') G.phase = 'running';    // 过路复活
      await new Promise(r => setTimeout(r, 30));         // 让 update 跑起来
      const tray = (route.segs || []).find(sg => sg.type === 'tray');
      if (tray) {
        G.playerS = tray.rampEnd + 2;                    // 落到盘面上（过坡道）
        if (G.phase !== 'running') G.phase = 'running';
        return { ok: true, trayStart: Math.round(tray.s0), landed: Math.round(tray.rampEnd + 2), phase: G.phase };
      }
    }
    return { ok: false, builtSegs: route.segs?.length ?? 0, types: [...new Set((route.segs || []).map(s => s.type))], phase: G.phase };
  });
  if (!tp.ok) { await screenshot('/tmp/inject-tray.png'); return { teleport: tp, verdict: 'FAIL：推到 18000 单位仍无 tray 段——末轮未实现，翻源码定档' }; }

  // 传送中如果死掉/没开跑，重开一局再落位一次
  if (tp.phase !== 'running') {
    await press('Enter'); await waitForTimeout(1200);
    await page.evaluate(() => {
      const { G, route } = window.__INJ;
      const tray = route.segs.find(sg => sg.type === 'tray');
      if (tray) G.playerS = tray.rampEnd + 2;
    });
  }

  // 对账（多点探测）：倾斜是按盘面位置编排的关键帧（TRAY_FLOOR=100），托盘上前进极慢等不起——
  // 直接传到 5 个深度各读一次 tilt，把位置函数映射出来。探针深度避开已知障碍位（横扫障碍会打死探针）。
  const probes = [];
  for (const depth of [8, 34, 54, 76, 92]) {
    await page.evaluate(d => {
      const { G, route } = window.__INJ;
      const tray = route.segs.find(sg => sg.type === 'tray');
      G.playerS = tray.rampEnd + d;
      if (G.phase !== 'running') G.phase = 'running';   // 落位复活
    }, depth);
    await waitForTimeout(250);
    await page.evaluate(() => { const { G } = window.__INJ; if (G.phase !== 'running') G.phase = 'running'; });  // 横扫障碍致死后再复活
    await waitForTimeout(150);
    const s = await state();
    probes.push({ depth, tilt: s?.tray_tilt_angle ?? null, inTray: s?.in_tray_section ?? null, alive: s?.phase === 'running' });
  }
  await page.evaluate(() => { const { G, route } = window.__INJ; const t = route.segs.find(sg => sg.type === 'tray'); G.playerS = t.rampEnd + 54; });
  await waitForTimeout(600);
  await screenshot('/tmp/inject-tray.png');
  // 判定：只统计"活着且在盘上"的探针；非零 tilt 须随深度变化（恒定非零 = 布景，如实锤过的 0.057 恒定案）
  const liveTilts = probes.filter(p => p.alive && p.inTray).map(p => p.tilt);
  const nonZero = liveTilts.filter(v => (v ?? 0) !== 0);
  return {
    teleport: tp,
    probes,
    verdict: new Set(nonZero).size >= 2
      ? 'PASS：倾斜角随盘面深度变化，托盘在工作'
      : 'FAIL：倾斜角恒定（0 或单一值），疑似布景（对照源码 TRAY_TILT_KEYS 关键帧表确认后定档）',
  };
}
