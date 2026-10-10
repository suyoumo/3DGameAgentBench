// 通用注入验证执行器：机制与题目解耦。
// 机械活（临时副本 staging、伺服路径、开始、清理）全在这里；
// 题目相关只有 recipe 文件（inject 挂什么闭包 + run 验什么），写法见 ../inject-guide.md。
//
// 用法：node examples/inject-run.mjs <轮次目录绝对路径> <recipe文件> [端口=8765]
// 前置：serve.mjs 已用对应 games 根目录启动（node serve.mjs 8765 <games根>）
import { launch, stageInject, openAndStart, state, press } from '../lib.mjs';
import { resolve } from 'node:path';

const [roundDir, recipePath, portArg] = process.argv.slice(2);
if (!roundDir || !recipePath) {
  console.error('用法: node examples/inject-run.mjs <轮次目录绝对路径> <recipe文件> [端口=8765]');
  console.error('示例: node examples/inject-run.mjs /path/games/1-早餐桌冲刺/GLM-5.3/9 examples/recipes/breakfast-tray.js');
  process.exit(1);
}
const port = Number(portArg) || 8765;

const recipe = await import(resolve(recipePath));
if (!recipe.inject || typeof recipe.run !== 'function') {
  console.error('recipe 必须导出 inject（字符串，闭包名列表）与 run（函数）。写法见 inject-guide.md 第 2 节。');
  process.exit(1);
}

const staged = stageInject(resolve(roundDir), recipe.inject);   // 原件不动，临时副本用完即删
const browser = await launch();
let out;
try {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await openAndStart(ctx, `http://127.0.0.1:${port}${staged.urlPath}`, recipe.start ?? ['Enter']);
  const report = await recipe.run({
    page,
    state: () => state(page),            // 绑定好 page，配方里无参调用
    press: k => press(page, k),
    waitForTimeout: ms => page.waitForTimeout(ms),
    screenshot: (p, timeout = 15000) => page.screenshot({ path: p, timeout }).catch(() => {}),
  });
  out = { round: resolve(roundDir), recipe: recipePath, report, pageErrors: page.__errs.slice(0, 3) };
} catch (e) {
  out = { round: resolve(roundDir), recipe: recipePath, error: String(e.message || e) };
} finally {
  await browser.close().catch(() => {});
  staged.cleanup();
}
console.log(JSON.stringify(out, null, 1));
