([expr, argName, arg]) => {
  const S = window.__arena_state;
  const shape = v => ({ok: true, v: v === true,
    raw: v === undefined ? 'undefined' : (typeof v === 'object' ? JSON.stringify(v).slice(0, 200) : String(v))});
  const tries = [];
  const mk = (src) => { try { return new Function('S', src); } catch (e) { return null; } };
  if (argName) {
    const f = mk('return (' + expr + ')');
    if (f) tries.push(['arg-arrow', () => f(S)(arg)]);
  }
  const a = mk('return (' + expr + '\n);');
  if (a) tries.push(['expr', () => a(S)]);
  const b = mk('return (function(){' + expr + '\n}).call(null);');
  if (b) tries.push(['body', () => b(S)]);
  const c = mk('return (' + expr + ')');
  if (c) tries.push(['arrow', () => c(S)()]);
  let lastErr = null;
  for (const pair of tries) {
    try { const v = pair[1](); if (v !== undefined) { const r = shape(v); r.how = pair[0]; return r; } }
    catch (e) { lastErr = pair[0] + ': ' + String(e).slice(0, 160); }
  }
  return {ok: false, err: lastErr || 'no value'};
}
