#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_intake_check.py — P3-2 入场门禁测试套。

两部分：
  A. 合成游戏/合成spec单元测试（五检查维度 + 三档verdict + 通道目录驱动 + 回归）
  B. 集成测试：三个已知真例（T035/H05、T010/H02、T100音频）零漏报断言
     （依赖工作根目录的真实 pinned 源码，缺失时自动 skip）

运行：python3 -I test_intake_check.py   或   pytest -q test_intake_check.py
零API零凭据；只读。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import intake_check as ic  # noqa: E402

ROOT = HERE.parent  # hardbench35-final-20261111

A = ic.ACQUIRABLE
N = ic.NEEDS_REMEDIATION
X = ic.NOT_ACQUIRABLE


def write_game(dir_path: Path, body: str):
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "index.html").write_text(body, encoding="utf-8")
    return dir_path


# ---- 合成游戏源码（各通道模式的最小复现） ----------------------------------

GAME_PERSISTENT = """
<html><body><canvas id="c"></canvas><script>
const S = { log: [] };
function depart(from, to) { S.log.push({ t: 1, action: 'depart', from, to }); }
window.__arena_state = Object.freeze({
  mode: 'playing',
  budget: 100,
  log: S.log.slice(-40),
  events: S.events ? S.events : []
});
function frame() { requestAnimationFrame(frame); }
requestAnimationFrame(frame);
</script></body></html>
"""

GAME_TRANSIENT = """
<html><body><canvas id="c"></canvas><script>
var S = { events: [] };
function touch() { S.events.push({ k: 'touch' }); }
function processEvents() { for (var i = 0; i < S.events.length; i++) {} S.events.length = 0; }
var snap = VB.snapshot(S);
Object.defineProperty(window, '__arena_state', { get: function () { return snap; }, set: function () {} });
function snapshot(S) { return deepFreeze({ phase: S.phase, score_a: 1, ball_position: { x: 0 } }); }
var VB = { snapshot: snapshot };
requestAnimationFrame(frame);
</script></body></html>
"""

GAME_CALLBACK_ONLY = """
<html><body><canvas id="c"></canvas><script>
function makeEvents() { return { onCrash: null, onStartLine: null, onFinish: null, onGate: null }; }
const PEVENTS = makeEvents(), KEVENTS = makeEvents();
KEVENTS.onCrash = () => { spray(); };
window.__arena_state = Object.freeze({ game: 'X', state: 'run', position: { x: 0 } });
requestAnimationFrame(frame);
</script></body></html>
"""

GAME_AUDIO = """
<html><body><canvas id="c"></canvas><script>
const AC = window.AudioContext || window.webkitAudioContext;
function sfx() { const o = ctx.createOscillator(); o.type = 'sine'; }
window.__arena_state = Object.freeze({ mode: 'run', speed: 1 });
requestAnimationFrame(frame);
</script></body></html>
"""

GAME_NO_CANVAS_NO_RAF = """
<html><body><div id="hud">text only</div><script>
window.__arena_state = Object.freeze({ mode: 'menu' });
</script></body></html>
"""

GAME_WITH_COUNTERS = """
<html><body><canvas id="c"></canvas><script>
window.__arena_state = Object.freeze({ mode: 'run', webglBuffers: 12, textureCount: 4, shaderPrograms: 2 });
requestAnimationFrame(frame);
</script></body></html>
"""

GAME_T035_STYLE = """
<html><body><canvas id="c"></canvas><script>
var exported = Object.freeze({ mode: 'ready' });
try { Object.defineProperty(window, '__arena_state', { get: function () { return exported; }, set: function () {} }); } catch (e) {}
function rebuild() {
  exported = deepFreeze({ game: 'X', mode: 'run', budget: 100, members: [], convoy: null });
}
requestAnimationFrame(frame);
</script></body></html>
"""


def atom(atom_id, kinds, extra_text="", any_of=None):
    ev = [{"kind": k, "requirement": "r"} for k in kinds]
    contract = {
        "expected": "e " + extra_text,
        "conditions": ["c"],
        "cases": ["case " + extra_text],
        "evidence": ev,
    }
    if any_of is not None:
        contract["evidence_any_of"] = any_of
    return {"id": atom_id, "contract": contract}


def step_spec(atoms_by_criterion):
    return {
        "detailed_rubrics": {"checkpoint": 1, "rubrics": [
            {"criterion_id": cid, "weight": 1, "atoms": atoms, "unresolved": []}
            for cid, atoms in atoms_by_criterion.items()]}
    }


class IntakeUnitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="intake-test-")
        cls.catalog = ic.ChannelCatalog(HERE / "data" / "channel-catalog.json")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def scan(self, body):
        d = write_game(Path(self.tmp) / f"g{abs(hash(body)) % 10 ** 8}", body)
        return ic.GameScan(str(d)).full_scan()

    def eval_atom(self, body, kinds, extra_text="", any_of=None):
        scan = self.scan(body)
        return ic.evaluate_atom(atom("t.a01", kinds, extra_text, any_of), scan, self.catalog)

    # ① event 三模式 -------------------------------------------------------
    def test_event_persistent_acquirable(self):
        v, f = self.eval_atom(GAME_PERSISTENT, ["event"])
        self.assertEqual(v, A)
        self.assertTrue(any(x["result"] == "ok" and x["check"] == "kind=event" for x in f))

    def test_event_transient_needs_remediation(self):
        v, f = self.eval_atom(GAME_TRANSIENT, ["event"])
        self.assertEqual(v, N)
        self.assertTrue(any(x["result"] == "transient_events_cleared_each_step" for x in f))

    def test_event_callback_only_needs_remediation(self):
        v, f = self.eval_atom(GAME_CALLBACK_ONLY, ["event"])
        self.assertEqual(v, N)
        self.assertTrue(any(x["result"] == "callback_slots_only" for x in f))

    def test_event_transient_priority_over_coarse_export(self):
        """events每步清空 + 同时存在粗粒度持久导出 → 仍按 transient（保守零漏报）。"""
        body = GAME_TRANSIENT.replace(
            "var snap = VB.snapshot(S);",
            "var rally_history = S.history.slice(-10);\nvar snap = VB.snapshot(S);")
        v, f = self.eval_atom(body, ["event"])
        self.assertEqual(v, N)

    # ② image / ③ 逐帧 ----------------------------------------------------
    def test_image_with_canvas_ok(self):
        v, _ = self.eval_atom(GAME_PERSISTENT, ["image"])
        self.assertEqual(v, A)

    def test_image_without_canvas_not_acquirable(self):
        v, f = self.eval_atom(GAME_NO_CANVAS_NO_RAF, ["image"])
        self.assertEqual(v, X)
        self.assertTrue(any(x["result"] == "no_render_surface" for x in f))

    def test_perframe_with_frame_loop_note(self):
        v, f = self.eval_atom(GAME_PERSISTENT, ["state"], extra_text="逐帧连续采样位置")
        self.assertEqual(v, A)
        self.assertTrue(any(x["result"] == "ok_with_note" and "per-frame" in x["check"] for x in f))

    def test_perframe_without_frame_loop_not_acquirable(self):
        v, f = self.eval_atom(GAME_NO_CANVAS_NO_RAF, ["state"], extra_text="逐帧连续采样位置")
        self.assertEqual(v, X)
        self.assertTrue(any(x["result"] == "no_frame_loop" for x in f))

    # ④ source -------------------------------------------------------------
    def test_source_only_acquirable(self):
        v, f = self.eval_atom(GAME_NO_CANVAS_NO_RAF, ["source"])
        self.assertEqual(v, A)

    # ⑤ audio / geometry / video ------------------------------------------
    def test_audio_not_acquirable_even_with_webaudio(self):
        v, f = self.eval_atom(GAME_AUDIO, ["audio", "state"])
        self.assertEqual(v, X)
        self.assertTrue(any(x["result"] == "runtime_unsupported_kind" and x["check"] == "kind=audio" for x in f))

    def test_geometry_needs_remediation(self):
        v, f = self.eval_atom(GAME_PERSISTENT, ["geometry", "state"])
        self.assertEqual(v, N)

    def test_video_needs_remediation(self):
        v, _ = self.eval_atom(GAME_PERSISTENT, ["image", "video"])
        self.assertEqual(v, N)

    # ⑥ state 计数缺口（T035/H05 类） --------------------------------------
    def test_state_counter_gap_not_acquirable(self):
        v, f = self.eval_atom(GAME_T035_STYLE, ["state"],
                              extra_text="以第1轮R后为基线，存活缓冲/纹理/程序计数 createBuffer−deleteBuffer ≤5%")
        self.assertEqual(v, X)
        self.assertTrue(any(x["result"] == "counter_not_exported" for x in f))

    def test_state_counter_present_acquirable(self):
        """游戏若导出计数键（新游戏族可扩展）→ 可采：通道目录驱动而非硬编码任务。"""
        v, f = self.eval_atom(GAME_WITH_COUNTERS, ["state"],
                              extra_text="存活缓冲计数回到基线附近")
        self.assertEqual(v, A)

    def test_state_no_export_not_acquirable(self):
        body = "<html><body><canvas></canvas><script>requestAnimationFrame(f);</script></body></html>"
        v, f = self.eval_atom(body, ["state"])
        self.assertEqual(v, X)
        self.assertTrue(any(x["result"] == "no_state_export" for x in f))

    # any_of 分支 ------------------------------------------------------------
    def test_any_of_selects_clean_branch(self):
        v, f = self.eval_atom(GAME_PERSISTENT, ["state"],
                              any_of=[{"kind": "audio"}, {"kind": "event"}])
        self.assertEqual(v, A)
        self.assertTrue(any(x["result"] == "branch_selected" for x in f))

    # 时序原子路线分裂（P6 修复，v8a 语义分歧回归） --------------------------
    def test_timing_atom_route_split_remediated(self):
        """state/event 分属不同可选路线：无任何单一完整路线授权两类证据。"""
        a = atom("t.a01", ["state"], any_of=[{"kind": "event"}, {"kind": "video"}])
        a["template"] = {"temporal_mode": "response_delay"}
        v, f = ic.evaluate_atom(a, self.scan(GAME_PERSISTENT), self.catalog)
        self.assertEqual(v, N)
        self.assertTrue(any(x["result"] == "timing_route_split" for x in f))

    def test_timing_atom_joined_route_not_flagged(self):
        """对照：state+event 已在共同清单（任一路线并集即含两者）不拦。"""
        a = atom("t.a01", ["state", "event"], any_of=[{"kind": "image"}])
        a["template"] = {"temporal_mode": "response_delay"}
        v, f = ic.evaluate_atom(a, self.scan(GAME_PERSISTENT), self.catalog)
        self.assertTrue(any(x["result"] == "branch_selected" for x in f))
        self.assertFalse(any(x["result"] == "timing_route_split" for x in f))

    def test_timing_atom_no_route_needs_both_kinds(self):
        """r10 ACC-3 回归：无 evidence_any_of 的时序原子，common 必须同时含
        state+event（原先被 if branches: 守卫跳过——无路线绕过）。"""
        a = atom("t.a01", ["state"])   # 缺 event，无任何路线
        a["template"] = {"temporal_mode": "response_delay"}
        v, f = ic.evaluate_atom(a, self.scan(GAME_PERSISTENT), self.catalog)
        self.assertEqual(v, N)
        self.assertTrue(any(x["result"] == "timing_route_split" for x in f))

    def test_timing_atom_no_route_with_both_kinds_passes(self):
        """对照：common 含 state+event 的无路线时序原子正常评估。"""
        a = atom("t.a03", ["state", "event"])
        a["template"] = {"temporal_mode": "response_delay"}
        v, f = ic.evaluate_atom(a, self.scan(GAME_PERSISTENT), self.catalog)
        self.assertFalse(any(x["result"] == "timing_route_split" for x in f))

    def test_nontiming_route_split_not_flagged(self):
        """对照：非时序原子的分路线是合法 OR 取证模式，不拦。"""
        a = atom("t.a01", ["code"], any_of=[{"kind": "state"}, {"kind": "event"}])
        v, f = ic.evaluate_atom(a, self.scan(GAME_PERSISTENT), self.catalog)
        self.assertTrue(any(x["result"] == "branch_selected" for x in f))
        self.assertFalse(any(x["result"] == "timing_route_split" for x in f))

    # 状态导出形态解析 --------------------------------------------------------
    def test_parse_keys_regression_dotdotdot(self):
        """回归：键解析regex曾被 '...' (任意三字符) 吃掉键前缀。"""
        body = GAME_PERSISTENT
        scan = self.scan(body)
        self.assertIn("log", scan["state_export"]["exported_keys"])
        self.assertIn("budget", scan["state_export"]["exported_keys"])

    def test_state_export_handle_and_text_snapshot_forms(self):
        body_u032 = "<html><script>window.__neonSprint = { S, step, keys };</script></html>"
        scan = self.scan(body_u032)
        self.assertTrue(scan["state_export"]["present"])
        body_t009 = ("<html><script>window.render_game_to_text = function () {"
                     "return JSON.stringify({ phase: 1, score: 2, events: G.events.slice(-10) });};</script></html>")
        scan2 = self.scan(body_t009)
        self.assertTrue(scan2["state_export"]["present"])
        self.assertIn("phase", scan2["state_export"]["exported_keys"])

    # rubric 级文本推断（specifications 视图） -------------------------------
    def _rubric(self, text):
        return {"id": "H05", "text": text, "weight": 3}

    def test_rubric_text_audio_inference(self):
        v, f = ic.evaluate_rubric_text(self._rubric("评分点：蹄声音频节奏"), self.scan(GAME_AUDIO), self.catalog)
        self.assertEqual(v, X)

    def test_rubric_text_counter_inference(self):
        v, f = ic.evaluate_rubric_text(
            self._rubric("评分点：WebGL 存活资源（缓冲 createBuffer−deleteBuffer、纹理）不随轮次增长"),
            self.scan(GAME_T035_STYLE), self.catalog)
        self.assertEqual(v, X)

    def test_rubric_text_plain_inference_acquirable(self):
        v, _ = ic.evaluate_rubric_text(self._rubric("评分点：HUD显示余额正确"),
                                       self.scan(GAME_PERSISTENT), self.catalog)
        self.assertEqual(v, A)

    # 通道目录扩展性 ----------------------------------------------------------
    def test_catalog_extensible_schema(self):
        data = json.loads((HERE / "data" / "channel-catalog.json").read_text(encoding="utf-8"))
        for key in ("runtime_capabilities", "game_channel_facts", "remediations", "scan_signatures"):
            self.assertIn(key, data)
        for r in data["remediations"]:
            self.assertIn("status", r)
            self.assertIn("intake_verdict", r)
        # 已实证事实带证据行
        for fact in data["game_channel_facts"]:
            self.assertTrue(fact["evidence"], f"fact {fact['id']} 缺证据行")
            for ev in fact["evidence"]:
                self.assertIn("line", ev)

    # CLI 退出码 ---------------------------------------------------------------
    def test_cli_exit_codes(self):
        # 0=全可采：持久事件日志游戏 + state/image/event 原子
        spec_ok = step_spec({"C1": [atom("t.cp1.C1.a01", ["state", "image"])],
                             "H2": [atom("t.cp1.H2.a01", ["event"])]})
        p_ok = Path(self.tmp) / "spec-ok.json"
        p_ok.write_text(json.dumps(spec_ok), encoding="utf-8")
        rc_ok = ic.main(["--spec", str(p_ok),
                         "--game", str(write_game(Path(self.tmp) / "cli-ok", GAME_PERSISTENT))])
        self.assertEqual(rc_ok, 0)
        # 1=需补救：同一 spec 打在仅回调槽游戏上（event 原子需镜像补救）
        rc_remediate = ic.main(["--spec", str(p_ok),
                                "--game", str(write_game(Path(self.tmp) / "cli-cb", GAME_CALLBACK_ONLY))])
        self.assertEqual(rc_remediate, 1)
        # 2=不可采：audio 原子（runtime 无音频采集面，与游戏无关）
        spec_block = step_spec({"H9": [atom("t.cp1.H9.a01", ["audio"])]})
        p_block = Path(self.tmp) / "spec-block.json"
        p_block.write_text(json.dumps(spec_block), encoding="utf-8")
        rc_block = ic.main(["--spec", str(p_block),
                            "--game", str(write_game(Path(self.tmp) / "cli-audio", GAME_AUDIO))])
        self.assertEqual(rc_block, 2)


class IntakeBackfillTruthTest(unittest.TestCase):
    """三个已知真例零漏报（真实 pinned 源码集成测试；根目录缺失时 skip）。"""

    @classmethod
    def setUpClass(cls):
        cls.catalog = ic.ChannelCatalog(HERE / "data" / "channel-catalog.json")
        cls.ok = (ROOT / "specifications").is_dir()
        if cls.ok:
            cls.sources = ic.discover_game_sources(ROOT)

    def _check(self, task, criterion):
        spec = ROOT / "step-specifications" / f"{task}.json"
        game = self.sources.get(task)
        rep = ic.check_task(spec, game, self.catalog, mode="step")
        return [u for u in rep["units"] if u["parent"] == f"{task}/{criterion}"]

    def test_truth_T035_H05_not_acquirable(self):
        if not self.ok:
            self.skipTest("working root not found")
        units = self._check("T035", "H05")
        self.assertTrue(units, "T035/H05 atoms not found")
        for u in units:
            self.assertEqual(u["verdict"], X, f"{u['unit_id']} 应为不可采")
            self.assertTrue(any(f["result"] == "counter_not_exported" for f in u["findings"]))

    def test_truth_T010_H02_no_event_channel(self):
        if not self.ok:
            self.skipTest("working root not found")
        units = self._check("T010", "H02")
        self.assertEqual(len(units), 5)
        for u in units:
            self.assertNotEqual(u["verdict"], A, f"{u['unit_id']} 不得判可采")
            self.assertTrue(any(f["result"] == "callback_slots_only" for f in u["findings"]),
                            f"{u['unit_id']} 应报无事件导出通道")

    def test_truth_T100_audio_not_acquirable(self):
        if not self.ok:
            self.skipTest("working root not found")
        units = self._check("T100", "C10#7")
        audio_units = [u for u in units if "audio" in u["unit_id"]]
        self.assertEqual(len(audio_units), 3)
        for u in audio_units:
            self.assertEqual(u["verdict"], X, f"{u['unit_id']} 音频模态应不可采")

    def test_backfill_reports_exist_and_consistent(self):
        summary_p = HERE / "reports" / "backfill-summary.json"
        if not summary_p.is_file():
            self.skipTest("backfill reports not generated")
        d = json.loads(summary_p.read_text(encoding="utf-8"))
        self.assertEqual(d["view_503_parents"]["parents"], 503)
        self.assertEqual(sum(d["view_503_parents"]["verdicts"].values()), 503)
        # 三真例
        tc = d["known_truths_check"]
        self.assertTrue(all(u["verdict"] == X for u in tc["T035/H05_expect_NOT_ACQUIRABLE"]))
        self.assertTrue(all(u["verdict"] != A for u in tc["T010/H02_expect_event_channel_block"]))
        self.assertTrue(all(u["verdict"] == X for u in tc["T100_audio_expect_NOT_ACQUIRABLE"]
                            if "audio" in u["unit_id"]))
        # 历史相关性：门禁判不可采的原子史上无 PASS/FAIL 实判（零误杀）
        corr = d["historical_vote_correlation"]
        self.assertEqual(corr[X]["PASS"] + corr[X]["FAIL"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
