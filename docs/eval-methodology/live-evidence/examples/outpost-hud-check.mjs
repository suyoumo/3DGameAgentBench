// FPS 类（工作样例）：无 __arena_state 时的 DOM HUD 对账——开火弹药 -1、R 换弹、站桩承伤。
// 注入式 Boss 启动已独立为通用执行器：node examples/inject-run.mjs <轮次目录> examples/recipes/outpost-boss.js
// 用法：node examples/outpost-hud-check.mjs hud "http://127.0.0.1:8765/games/2-霓虹前哨站/GLM-5.3/6/index.html"
import { launch, openAndStart, press, diffHud, readHud, canvasShot } from '../lib.mjs';

const URL = process.argv[3];
if (process.argv[2] !== 'hud' || !URL) {
  console.error('用法: outpost-hud-check.mjs hud <URL>（注入验证请用 inject-run.mjs，见 inject-guide.md）');
  process.exit(1);
}

const browser = await launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await openAndStart(ctx, URL, ['Enter']);
const R = {};

// 1) 开火对账：可信左键 ×3，HUD 里弹药数字应递减
R.fire = await diffHud(page, async () => {
  for (let i = 0; i < 3; i++) { await page.mouse.down(); await page.waitForTimeout(120); await page.mouse.up(); await page.waitForTimeout(120); }
}, { settleMs: 500 });

// 2) R 换弹对账：HUD 应出现 RELOADING/换弹中 类文本变化
R.reload = await diffHud(page, () => press(page, 'r'), { settleMs: 800 });

// 3) 站桩 16s 承伤：护盾/血量数字应下降（证明敌人主动攻击）
const h0 = await readHud(page);
await page.waitForTimeout(16000);
const h1 = await readHud(page);
R.stand16s = {};
for (const k of Object.keys(h0)) if (h0[k] !== h1?.[k]) R.stand16s[k] = { t0: h0[k], t16: h1[k] };

R.pageErrors = page.__errs.slice(0, 3);
console.log(JSON.stringify(R, null, 1));
await browser.close();
