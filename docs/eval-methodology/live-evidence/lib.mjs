// live-evidence 可复用库：评审规程"实机取证增强"的脚手架。
// 依赖：npm i playwright-core；浏览器用本机 Chrome（env CHROME_PATH 可覆盖，默认 macOS 路径）。
import { chromium } from 'playwright-core';
import { copyFileSync, readFileSync, writeFileSync, existsSync, rmSync } from 'node:fs';
import { join, sep } from 'node:path';

export const CHROME = process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';

// 无头 + SwiftShader：无 GPU 环境也能跑 WebGL 取证
export async function launch() {
  return chromium.launch({
    executablePath: CHROME,
    headless: true,
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-sandbox', '--mute-audio'],
  });
}

// —— 增强一：可信输入。按键类评分点一律走 page.keyboard（CDP trusted），
// 不要用 dispatchEvent(new KeyboardEvent(...))：合成事件 isTrusted=false，部分游戏直接忽略。
export const press = (page, key) => page.keyboard.press(key);
export const hold = (page, key) => page.keyboard.down(key);
export const release = (page, key) => page.keyboard.up(key);

// —— 状态轮询：__arena_state 在。返回原始对象（各候选字段名不同，按题适配 brief）。
export const state = page => page.evaluate(() => window.__arena_state ?? null);

// 轮询等待谓词成立：await waitFor(page, s => s?.phase === 'running', { timeoutMs: 10000 })
export async function waitFor(page, pred, { timeoutMs = 10000, intervalMs = 300 } = {}) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const s = await state(page);
    if (s && pred(s)) return s;
    await page.waitForTimeout(intervalMs);
  }
  return null;
}

// —— 增强三：DOM HUD 对账。没有 __arena_state 时，HUD 文本就是逐帧刷新的状态总线。
// 抓取所有含数字的可见文本节点，前后两次抓取做 diff 即可对账（开火 18→17、承伤 50→44）。
export async function readHud(page) {
  return page.evaluate(() => {
    const out = {};
    const walk = el => {
      for (const n of el.querySelectorAll('*')) {
        if (n.children.length) continue;
        const t = (n.textContent || '').trim();
        if (t && /\d/.test(t) && t.length <= 60) {
          const k = t.replace(/[\d.]+/g, '#').slice(0, 30);
          out[k] = t;
        }
      }
    };
    walk(document.body);
    return out;
  });
}

// HUD 数值对账：抓两次，返回 key → {before, after} 中发生变化的条目
export async function diffHud(page, action, { settleMs = 600 } = {}) {
  const before = await readHud(page);
  await action();
  await page.waitForTimeout(settleMs);
  const after = await readHud(page);
  const changes = {};
  for (const k of new Set([...Object.keys(before), ...Object.keys(after)]))
    if (before[k] !== after[k]) changes[k] = { before: before[k] ?? null, after: after[k] ?? null };
  return changes;
}

// —— 增强二：注入式进度控制。只在临时副本上做：把注入表达式追加到最后一个 </script> 前，
// 模块作用域内的闭包变量挂到 window.__INJ，随后可传送/构造/对账。原件一个字节不动。
export function makeInjectedCopy(srcPath, dstPath, injExpr) {
  let html = readFileSync(srcPath, 'utf8');
  const i = html.lastIndexOf('</script>');
  if (i < 0) throw new Error('no </script> found');
  html = html.slice(0, i) + `\n;window.__INJ = Object.assign(window.__INJ || {}, { ${injExpr} });\n` + html.slice(i);
  writeFileSync(dstPath, html);
  return dstPath;
}

// 一条命令完成"临时副本 + 伺服就绪"：在轮次目录里生成 .inj-<pid>.html（同目录 → 相对资源路径不断），
// 返回 { file, urlPath, cleanup() }。urlPath 形如 /games/<题>/<模型>/<轮>/.inj-xxx.html（调用方拼主机端口）。
// 轮次目录按 <gamesRoot>/<题>/<模型>/<轮> 布局时 urlPath 自动推导（用 inject-run.mjs 时无需关心）。
// 三件套布局（index/source.txt + main.js + styles.css）：闭包在 main.js 里，注入副本改为 main.inj-<pid>.js，
// HTML 副本把引用改过去。原件一个字节不动，cleanup() 删除全部临时文件。
export function stageInject(roundDir, injExpr) {
  const src = join(roundDir, 'source.txt');
  if (!existsSync(src)) throw new Error(`找不到 ${src}（轮次目录应含 source.txt）`);
  const tag = `${process.pid}-${Date.now() % 100000}`;
  const mainJs = join(roundDir, 'main.js');
  const roundRel = roundDir.split(sep).slice(-3).map(encodeURIComponent).join('/');

  const created = [];
  const cleanup = () => { for (const f of created) { try { rmSync(f); } catch {} } };

  if (existsSync(mainJs)) {
    const htmlFile = `.inj-${tag}.html`, jsFile = `main.inj-${tag}.js`;
    let html = readFileSync(src, 'utf8');
    if (!html.includes('main.js')) throw new Error('source.txt 未引用 main.js，请人工确认三件套布局');
    html = html.replaceAll('main.js', jsFile);
    const i = html.lastIndexOf('</script>');
    writeFileSync(join(roundDir, htmlFile), i >= 0
      ? html.slice(0, i) + `\n` + html.slice(i)
      : html);
    created.push(join(roundDir, htmlFile));
    let js = readFileSync(mainJs, 'utf8');
    js += `\n;window.__INJ = Object.assign(window.__INJ || {}, { ${injExpr} });\n`;
    writeFileSync(join(roundDir, jsFile), js);
    created.push(join(roundDir, jsFile));
    return { file: htmlFile, urlPath: `/games/${roundRel}/${htmlFile}`, cleanup };
  }

  const file = `.inj-${tag}.html`;
  makeInjectedCopy(src, join(roundDir, file), injExpr);
  created.push(join(roundDir, file));
  return { file, urlPath: `/games/${roundRel}/${file}`, cleanup };
}

// —— 里程碑连拍：自动驾驶主循环里调用。defs = [{ hit(state)->string|null }]，
// 首次命中的里程碑触发连拍（间隔内每帧都截），避免"只在触发瞬间截一张"撞上特效帧。
export function milestoneWatcher(outDir, page, { burst = 4, intervalMs = 800 } = {}) {
  const seen = new Map();
  return async (tag, shotName) => {
    if (seen.has(tag)) return;
    seen.set(tag, true);
    for (let i = 0; i < burst; i++) {
      await page.screenshot({ path: `${outDir}/${shotName.replace(/[:%]/g, '')}-${i}.png`, timeout: 15000 }).catch(() => {});
      await page.waitForTimeout(intervalMs);
    }
  };
}

// —— 增强四兜底：重场景 page.screenshot 超时时用画布导出（毫秒级）
export async function canvasShot(page, path) {
  const url = await page.evaluate(() => {
    const c = document.querySelector('canvas');
    return c ? c.toDataURL('image/png') : null;
  });
  if (!url) return null;
  writeFileSync(path, Buffer.from(url.split(',')[1], 'base64'));
  return path;
}

// 打开一局并开始（开始键常见 Enter/Space，都试一遍；4.5s 等 boot）
export async function openAndStart(ctx, url, startKeys = ['Enter']) {
  const page = await ctx.newPage();
  const errs = [];
  page.on('pageerror', e => errs.push(String(e.message).slice(0, 120)));
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForTimeout(4500);
  for (const k of startKeys) await press(page, k);
  await page.waitForTimeout(3500);
  page.__errs = errs;
  return page;
}

export const encPath = (...segs) => segs.map(encodeURIComponent).join('/');
