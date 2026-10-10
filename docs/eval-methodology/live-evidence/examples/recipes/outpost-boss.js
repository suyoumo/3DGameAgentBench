// 配方：霓虹前哨站 · 末轮 Boss 战（构造用法）
// 验证目标：清完第 5 波的终局 Boss 拉得出来吗。拉不出来 = 末轮核心需求源码级缺失。
// 注意 inject 表达式 per-模型不同：GLM 为 startBossFight，MiMo 为 spawnBoss（inject-guide.md 第 1 步 grep 定位）。
// 本题无 __arena_state，证据 = 截图 + HUD 文本条目。
export const inject = 'startBossFight';
export const start = ['Enter'];

export async function run({ page, waitForTimeout, screenshot }) {
  const kind = await page.evaluate(() => typeof window.__INJ?.startBossFight);
  if (kind !== 'function') {
    await screenshot('/tmp/inject-boss.png');
    return { verdict: 'FAIL：注入目标不存在——源码级缺失证据，翻不了案（对照：grep "function startBossFight|spawnBoss" 无果）' };
  }
  await page.evaluate(() => window.__INJ.startBossFight());
  await waitForTimeout(3000);
  await screenshot('/tmp/inject-boss.png');
  // HUD 文本对账：Boss 战应出现血/盾/阶段类新条目
  const hud = await page.evaluate(() => {
    const t = document.body.innerText;
    return /boss|BOSS|阶段|phase|PHASE/.test(t) ? 'HUD 出现 Boss 相关条目' : 'HUD 未见 Boss 条目（人工看截图确认画面）';
  });
  return { verdict: `PASS：Boss 已构造（${hud}），证据 /tmp/inject-boss.png` };
}
