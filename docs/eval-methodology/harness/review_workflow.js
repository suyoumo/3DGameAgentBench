export const meta = {
  name: 'sota-final-round-review',
  description: 'Blind judge + adversarial verify of final-round game artifacts per task, worker pool (args.workers, default 10)',
  phases: [{ title: 'Judge', detail: 'anonymous judge plays each candidate and grades final rubric (resumes partial reviews)' }, { title: 'Verify', detail: 'second judge tries to refute decisive verdicts, then refresh Desktop report' }],
}
const ROOT = '/Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena'
const SUMMARY = { type: 'object', properties: { key: { type: 'string' }, ok: { type: 'boolean' }, skipped: { type: 'boolean' }, notes: { type: 'string' } }, required: ['key', 'ok'] }
const queue = args.keys.slice()
const WORKERS = args.workers || 10
const FINE = args.mode === 'fine'  // supplement pass: add atomic/general layer to already-judged tasks
let done = 0
let failStreak = 0

async function reviewOne(key) {
  const j = await agent(`You are an anonymous game-evaluation judge. Working directory: ${ROOT}\n\nTask KEY = ${key}. OWNER = pipeline.${FINE ? ' MODE = fine-supplement: this task was already judged on the rubric; keep every existing verdict untouched and only add the fine-grained layer (atomic_items, then atomic + general for each candidate not listed in dropped_letters), then set complete:true.' : ''}\n\nRead the full protocol at \`scripts/sota_eval/judge_prompt.md\` and follow it exactly — including step 0 of the output section (resume a partial OUTPUT_DATA/sota_eval/reviews/${key}.json; if every candidate is already graded return skipped:true immediately). It tells you where the rubric (OUTPUT_DATA/sota_eval/rubrics/${key}.json) and the anonymous candidates (OUTPUT_DATA/sota_eval/stage/${key}/) are, how to play each game in a browser session, the strict grading rules, and the output file. Use session dirs /tmp/sota_sess/${key}_<LETTER>. Always stop your browser sessions before finishing.\n\nReturn {key, ok, skipped, notes} where notes is one line: per-candidate PASS/PARTIAL/FAIL counts and any tooling problem.`,
    { label: `judge:${key}`, phase: 'Judge', schema: SUMMARY, agentType: 'general-purpose' })
  const v = await agent(`You are an anonymous adversarial verifier. Working directory: ${ROOT}\n\nTask KEY = ${key}. OWNER = pipeline.${FINE ? ' MODE = fine (follow the last section of verify_prompt.md).' : ''}\n\nRead \`scripts/sota_eval/verify_prompt.md\` and follow it exactly (it refers you to judge_prompt.md for tooling and grading rules). If OUTPUT_DATA/sota_eval/reviews/${key}.json is missing or has no candidates, return {key, ok:false, notes:'no review'} immediately. Use session dirs /tmp/sota_sess/${key}_v_<LETTER>; stop them before finishing. Write OUTPUT_DATA/sota_eval/reviews/${key}.verify.json.\n\nAs your very last step run: export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin; ${ROOT}/.venv/bin/python ${ROOT}/scripts/sota_eval/aggregate.py\n\nReturn {key, ok, notes} where notes is one line: how many verdicts you changed and in which direction.`,
    { label: `verify:${key}`, phase: 'Verify', schema: SUMMARY, agentType: 'general-purpose' })
  done++
  // Both agents dead (e.g. "API Error: 403 · Please run /login"): an outage, not a task result.
  // Stop pulling new tasks after a few in a row instead of burning through the whole queue.
  if (!j && !v) {
    failStreak++
    if (failStreak >= 5 && queue.length) {
      log(`halting: ${failStreak} consecutive tasks with no agent result (API/auth outage?); ${queue.length} tasks left unstarted`)
      queue.length = 0
    }
  } else {
    failStreak = 0
  }
  log(`${done}/${args.keys.length} done — ${key}: judge ${j ? (j.skipped ? 'resumed/skipped' : 'ok') : 'failed'}; verify ${v ? v.notes : 'failed'}`)
  return v || { key, ok: false, notes: 'verify failed' }
}

async function worker() {
  const out = []
  while (queue.length) {
    const key = queue.shift()
    out.push(await reviewOne(key).catch(e => ({ key, ok: false, notes: String(e) })))
  }
  return out
}

const results = (await Promise.all(Array.from({ length: WORKERS }, () => worker()))).flat()
return { total: results.length, failed: results.filter(r => !r || !r.ok).map(r => r && r.key) }
