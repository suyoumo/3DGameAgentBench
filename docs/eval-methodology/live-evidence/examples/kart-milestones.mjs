// 竞速类（工作样例）：W 自动驾驶长跑 + 里程碑触发连拍（摩天轮/回环/滑翔/脱落路证据采集）。
// 用法：node examples/kart-milestones.mjs "http://127.0.0.1:8765/games/3-云端嘉年华卡丁车/GLM-5.3/6/index.html" [输出目录]
// 字段适配点：flight_state / loop_progress / transfer_state / riding_carrier 的有无与命名按候选微调。
import { launch, openAndStart, press, hold, release, state, milestoneWatcher } from '../lib.mjs';
import { mkdirSync } from 'node:fs';

const URL = process.argv[2];
const OUT = process.argv[3] || '/tmp/kart-milestones';
if (!URL) { console.error('用法: node kart-milestones.mjs <游戏URL> [输出目录]'); process.exit(1); }
mkdirSync(OUT, { recursive: true });

const snap = s => s && ({
  lap: s.lap, speed: Math.round((s.speed ?? 0) * 10) / 10, pos: s.race_position ?? null,
  flight: s.flight_state ?? null, loop: s.loop_progress ?? null,
  transfer: s.transfer_state ?? s.ride_state ?? null, riding: s.riding_carrier ?? s.riding ?? null,
});

// 里程碑定义：返回标签字符串则触发连拍
const MILES = [
  ['登台', b => (b.transfer === 'riding' || (typeof b.riding === 'number' && b.riding > 0) || b.riding === true)],
  ['驶出', b => b.transfer === 'exited'],
  ['滑翔', b => b.flight && !['road', 'ground'].includes(b.flight)],
  ['回环', b => typeof b.loop === 'number' && b.loop >= 0],
];

const browser = await launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await openAndStart(ctx, URL);
const shoot = milestoneWatcher(OUT, page, { burst: 4, intervalMs: 800 });

await hold(page, 'w');
const fired = new Set();
const t0 = Date.now();
let lastSpeeds = [], stuck = 0;
while (Date.now() - t0 < 240000 && fired.size < MILES.length) {
  const b = snap(await state(page));
  if (!b) { await page.waitForTimeout(400); continue; }
  lastSpeeds.push(b.speed); if (lastSpeeds.length > 6) lastSpeeds.shift();
  if (lastSpeeds.reduce((x, y) => x + y, 0) / lastSpeeds.length < 0.8) stuck++; else stuck = 0;

  for (const [tag, hit] of MILES) {
    if (!fired.has(tag) && hit(b)) {
      fired.add(tag);
      console.log(`里程碑 ${tag}: ${JSON.stringify(b)}`);
      await shoot(tag, `mile-${tag}`);
    }
  }
  // 简易纠偏 + 卡死倒车恢复
  if (stuck > 4) {
    await release(page, 'w'); await hold(page, 's');
    await page.waitForTimeout(700);
    await release(page, 's'); await hold(page, 'w');
    stuck = 0; lastSpeeds = [];
  } else if (Math.floor((Date.now() - t0) / 2400) % 2 === 0) {
    await press(page, 'a'); await page.waitForTimeout(110);
  } else {
    await press(page, 'd'); await page.waitForTimeout(110);
  }
  await page.waitForTimeout(600);
}
await release(page, 'w');
console.log(JSON.stringify({ fired: [...fired], out: OUT, pageErrors: page.__errs.slice(0, 3) }, null, 1));
await browser.close();
