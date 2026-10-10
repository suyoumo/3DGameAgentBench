export const meta = {
  name: 'sota-weakness-mining',
  description: 'Per task: mine vetted weaknesses of the strongest candidates from existing review evidence (no browser), propose scoring points',
  phases: [{ title: 'Mine', detail: 'one analysis agent per task reads the review evidence and writes weakness/<KEY>.json' }],
}
const ROOT = '/Users/yuanhang.xiao/Desktop/deepseek_augument/threejs-arena'
const OUT = { type: 'object', properties: { key: { type: 'string' }, ok: { type: 'boolean' }, n_high: { type: 'number' }, n_medium: { type: 'number' }, headroom: { type: 'string' } }, required: ['key', 'ok'] }
const queue = args.items.slice()
let done = 0
let failStreak = 0

async function mine(item) {
  const r = await agent(`You are an anonymous analysis agent. Working directory: ${ROOT}\n\nTask KEY = ${item.key}. strong = ${JSON.stringify(item.strong)} (the first letter is the strongest candidate).\n\nIf OUTPUT_DATA/sota_eval/weakness/${item.key}.json already exists, return {key, ok:true} immediately. Otherwise read scripts/sota_eval/weakness_prompt.md and follow it exactly; write OUTPUT_DATA/sota_eval/weakness/${item.key}.json. Do not open a browser.`,
    { label: `mine:${item.key}`, phase: 'Mine', schema: OUT, agentType: 'general-purpose' })
  done++
  if (!r) {
    failStreak++
    if (failStreak >= 5 && queue.length) { log(`halting: ${failStreak} consecutive failures (API/auth outage?)`); queue.length = 0 }
  } else failStreak = 0
  log(`${done}/${args.items.length} ${item.key}: ${r ? `high ${r.n_high} medium ${r.n_medium} headroom ${r.headroom}` : 'failed'}`)
  return r
}

async function worker() {
  const out = []
  while (queue.length) out.push(await mine(queue.shift()).catch(e => null))
  return out
}

const results = (await Promise.all(Array.from({ length: args.workers || 4 }, () => worker()))).flat()
return { total: results.length, failed: results.filter(r => !r || !r.ok).length }
