"use strict";

// All dynamic values below are explanatory examples, not evaluation outputs.
const atoms = {
  reach: {
    title: "A · 第五关能到达",
    pre: "上一关处于合法可完成状态，满足任务规定的过关条件；正常入口 E2E 还需验证此前的完整路径。",
    action: "完成过关操作，让游戏自己的关卡状态机推进。",
    post: "游戏通过正常转换进入第五关，实际可交互场景与关卡状态一致。",
    evidence: "关卡转换事件 / 关卡状态，加上实际场景切换的连续画面。只看到 HUD 上的数字 5 不够。",
    forbidden: "不能先把当前关卡改为 5，再宣称已经验证可到达。",
    local: "可从上一关临界状态测局部转换；通过只证明这段转换，不证明从新游戏开始能够到达。",
    e2e: "预算耗尽而未到达：记录 REACHABILITY_UNVERIFIED；明确观察到关卡转换错误，才是该转换的 FAIL。"
  },
  spawn: {
    title: "B · Boss 自然出现",
    pre: "第五关已实际激活，Boss 尚未生成，规定的生成条件尚差最后一个正常触发。",
    action: "完成最后一个触发，例如通过真实攻击消灭最后一个敌人；让正常逻辑处理生成。",
    post: "规定条件满足后，Boss 由正常生成逻辑出现在游戏中。",
    evidence: "触发前无 Boss、条件满足事件、随后实体和场景中出现 Boss；绑定同一时间线。",
    forbidden: "不得直接调用 spawnBoss()、注入 Boss 实体或写入 bossSpawned = true。",
    local: "可以准备生成条件之前的世界，但不能执行被测的生成行为。直接放入 Boss 不能使 B 通过。",
    e2e: "A 未完成时 B 缺少前提，记 BLOCKED，不额外声称已发现一个独立的 Boss 缺失缺陷。"
  },
  attack: {
    title: "C · Boss 会攻击玩家",
    pre: "Boss 与玩家处于合法战斗状态；玩家在规定范围，冷却满足，目标可被攻击。",
    action: "保持玩家为有效目标，推进真实游戏更新，让 AI 自主选择并执行攻击。",
    post: "在预先定义的观察窗口内，Boss 自主向有效玩家目标执行攻击。",
    evidence: "攻击事件、生成的攻击实体 / 轨迹与连续画面；一个 attack = true 标志不能替代行为证据。",
    forbidden: "不能直接调用发射函数，再声称 AI 会自主攻击。不能注入正确攻击效果掩盖未工作的 AI。",
    local: "可用经过验证的 Boss fixture 测 C；这是条件性局部能力，不为 B 的自然生成逻辑提供通过证据。",
    e2e: "先验证正常生成和战斗条件。未出现攻击时，区分观察窗口不够、前提不成立与 AI 真实失败。"
  },
  visual: {
    title: "D · 攻击的视觉语义是火球",
    pre: "真实攻击已经生成，观察相机可见；画面由实际游戏渲染，而不是测试器拼接。",
    action: "记录发射、飞行与接触的短序列。按原需求判断可辨认的火球外观，不擅自规定颜色或贴图。",
    post: "游戏真实产生的攻击在画面中可被辨认为火球。",
    evidence: "连续关键帧 / 视频的视觉判定；运行事件只帮助定位时刻。对象名 fireball 不能证明看起来像火球。",
    forbidden: "不能替换为正确火球模型，不把内部 type 字段作为视觉通过的充分证据。",
    local: "从合规攻击前状态触发真实攻击后取证；C 无法产生攻击时 D 仍是未验证，不能凭源代码猜通过。",
    e2e: "若攻击未进入画面，需要补充合规视角或重采证据。没看见不等于已经证实视觉失败。"
  }
};

let currentMode = "e2e";
let currentAtom = "reach";
const modeButtons = Array.from(document.querySelectorAll("[data-mode]"));
const atomButtons = Array.from(document.querySelectorAll("[data-atom]"));

function renderAtom() {
  const atom = atoms[currentAtom];
  const container = document.getElementById("atom-detail");
  const heading = document.createElement("h4");
  heading.textContent = atom.title;
  const description = document.createElement("dl");
  const rows = [
    ["前置条件 P", atom.pre],
    ["短交互 a", atom.action],
    ["预期 Q", atom.post],
    ["证据", atom.evidence],
    ["禁止的干预", atom.forbidden],
    [currentMode === "e2e" ? "E2E 解释" : "局部测试解释", atom[currentMode]]
  ];
  rows.forEach(([label, value], index) => {
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value;
    if (index === 4) detail.className = "forbidden";
    description.append(term, detail);
  });
  container.replaceChildren(heading, description);
  modeButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.mode === currentMode)));
  atomButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.atom === currentAtom)));
  document.getElementById("mode-note").textContent = currentMode === "e2e"
    ? "E2E 检查路径是否自然连通。上游未到达时，下游缺少证据，不应伪装成独立的功能失败。"
    : "局部测试缩短到达前提的成本，不证明前提能自然到达；不得把被测行为本身当成 setup 执行。";
}

modeButtons.forEach(button => button.addEventListener("click", () => {
  currentMode = button.dataset.mode;
  renderAtom();
}));
atomButtons.forEach(button => button.addEventListener("click", () => {
  currentAtom = button.dataset.atom;
  renderAtom();
}));

function renderScore() {
  const status = document.getElementById("demo-verdict").value;
  const passed = status === "pass" ? 4 : 3;
  const unknown = status === "unknown" ? 1 : 0;
  const verified = 4 - unknown;
  const low = passed / 4 * 100;
  const high = (passed + unknown) / 4 * 100;
  const fields = [
    ["正式 parent 分数", "保持不变 · 不重算"],
    ["子项构成（演示）", `${passed} 通过 / ${4 - passed - unknown} 失败 / ${unknown} 未知`],
    ["验证覆盖率", `${verified}/4 = ${verified / 4 * 100}%`],
    ["已验证项通过率", `${passed}/${verified} = ${passed / verified * 100}%`],
    ["固定分母的通过区间", `${low}%–${high}%`]
  ];
  const list = document.createElement("dl");
  fields.forEach(([key, value]) => {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = key;
    detail.textContent = value;
    row.append(term, detail);
    list.append(row);
  });
  const note = document.createElement("p");
  note.textContent = "区间下界 = P/N，上界 = (P+U)/N；不是统计置信区间。未知不能通过缩小分母被隐藏。";
  document.getElementById("score-output").replaceChildren(list, note);
}

document.getElementById("demo-verdict").addEventListener("change", renderScore);

const sourceDetails = Array.from(document.querySelectorAll("#sources details"));
function revealSource() {
  const id = decodeURIComponent(location.hash.slice(1));
  const target = sourceDetails.find(detail => detail.id === id);
  if (target) {
    target.open = true;
    // Native fragment navigation can precede opening a closed disclosure.
    requestAnimationFrame(() => target.scrollIntoView({block: "start"}));
  }
}
document.querySelectorAll('a[href^="#src-"]').forEach(link => link.addEventListener("click", () => {
  const target = document.getElementById(link.getAttribute("href").slice(1));
  if (target) target.open = true;
}));
window.addEventListener("hashchange", revealSource);

const navigation = Array.from(document.querySelectorAll("nav a"));
const sections = Array.from(document.querySelectorAll("main > section[id]"));
let scrollQueued = false;
function updateNavigation() {
  let current = sections[0];
  for (const section of sections) {
    if (section.getBoundingClientRect().top <= 170) current = section;
  }
  navigation.forEach(link => {
    if (link.getAttribute("href") === `#${current.id}`) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  });
  scrollQueued = false;
}
window.addEventListener("scroll", () => {
  if (!scrollQueued) {
    scrollQueued = true;
    requestAnimationFrame(updateNavigation);
  }
}, {passive: true});

let closedBeforePrint = [];
window.addEventListener("beforeprint", () => {
  closedBeforePrint = Array.from(document.querySelectorAll("details:not([open])"));
  closedBeforePrint.forEach(detail => { detail.open = true; });
});
window.addEventListener("afterprint", () => {
  closedBeforePrint.forEach(detail => { detail.open = false; });
  closedBeforePrint = [];
});
document.getElementById("print-button").addEventListener("click", () => window.print());

renderAtom();
renderScore();
revealSource();
updateNavigation();
