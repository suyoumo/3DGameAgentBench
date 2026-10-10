// 跑酷类点检（工作样例）：开局直道换道 / 跳跃 / 收集 / R 重置，全部走可信键盘。
// 用法：node examples/breakfast-check.mjs "http://127.0.0.1:8765/games/1-早餐桌冲刺/GLM-5.3/9/index.html"
// 字段适配点：换道看 target_lane 或 lane；高度看 jump_height/airborne，按候选源码微调。
import { launch, openAndStart, press, hold, release, state, waitFor } from '../lib.mjs';

const URL = process.argv[2];
if (!URL) { console.error('用法: node breakfast-check.mjs <游戏URL>'); process.exit(1); }
const brief = s => s && ({
  phase: s.phase, lane: s.lane, target: s.target_lane ?? null, dist: Math.round(s.distance ?? s.d ?? 0),
  collected: s.collected ?? s.berries ?? null, combo: s.combo ?? null,
});

const browser = await launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await openAndStart(ctx, URL);
const R = { url: URL };

// 1) 开局直道换道（真实键盘，两次复测——单次不响应即记录）
await waitFor(page, s => s.phase === 'running', { timeoutMs: 8000 });
const laneSeq = [];
for (const k of ['a', 'd', 'a']) {
  laneSeq.push(brief(await state(page)));
  await press(page, k);
  await page.waitForTimeout(450);
}
laneSeq.push(brief(await state(page)));
R.laneChange = laneSeq.map(b => `${b.lane}${b.target != null ? '→' + b.target : ''}`).join(' | ');

// 2) 跳跃（可信 Space）
const h0 = (await state(page))?.jump_height ?? (await state(page))?.y ?? 0;
await press(page, ' ');
await page.waitForTimeout(300);
let maxH = 0, air = 0;
for (let i = 0; i < 20; i++) {
  const s = await state(page);
  const h = s?.jump_height ?? s?.y ?? 0;
  if (h > maxH) maxH = h;
  if (h > h0 + 0.05) air++;
  await page.waitForTimeout(80);
}
R.jump = `maxH=${Math.round(maxH * 100) / 100} airSamples=${air}`;

// 3) 长跑观察收集与死亡（自动驾驶：随机跳/换道）
await hold(page, ' ');
let deaths = 0, lastD = 0, collected0 = (await state(page))?.collected ?? 0;
const t0 = Date.now();
while (Date.now() - t0 < 60000) {
  const s = await state(page);
  if (s) {
    if (s.deaths != null && s.deaths > deaths) deaths = s.deaths;
    if (s.distance ?? s.d) lastD = Math.max(lastD, s.distance ?? s.d);
  }
  await press(page, Math.random() < 0.5 ? 'a' : 'd');
  await page.waitForTimeout(700);
}
R.longRun = `60s deaths=${deaths} maxD=${Math.round(lastD)} collected=${((await state(page))?.collected ?? collected0)}`;

// 4) R 重置归零检查
await press(page, 'r');
await page.waitForTimeout(900);
R.reset = brief(await state(page));

R.pageErrors = page.__errs.slice(0, 3);
console.log(JSON.stringify(R, null, 1));
await browser.close();
