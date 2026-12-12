// Перевод сценария со старой версии карты на текущую по таблицам соответствия из map_migrations.js.
// Тот же алгоритм, что migrate_owners в tools/map_versions.py (на нём проверяет tools/test_migration.py).
// Работает и в браузере (window.MapMigrate), и в node (require).
(function (root) {
  const AMBIGUOUS = 0.70;

  // owners {id: страна} версии from → {owners, ambiguous: {новый id: {share, owner, step}}, path: [версии]}
  function migrateOwners(owners, from, to, migrations) {
    const steps = (migrations && migrations.steps) || [];
    let cur = {}, amb = {};
    for (const k in owners) cur[String(k)] = owners[k];
    const path = [from];
    let v = from;
    while (v < to) {
      const st = steps.find(s => s.from === v);
      if (!st) throw new Error('Нет таблицы соответствия для версии карты ' + v);
      const nxt = {}, namb = {};
      for (const n in st.back) {
        const parts = st.back[n], w = new Map(), src = new Map();
        for (const [o, share] of parts) {
          const key = Object.prototype.hasOwnProperty.call(cur, String(o)) ? cur[String(o)] : null;
          w.set(key, (w.get(key) || 0) + share);
          if (!src.has(key)) src.set(key, []);
          src.get(key).push(String(o));
        }
        if (!w.size) continue; // новая суша: раньше здесь провинций не было, остаётся ничьей
        let owner, best = -1, total = 0;
        for (const [key, s] of w) {
          total += s;
          // при равенстве: владелец важнее ничьей земли, затем по алфавиту (как в Python)
          if (s > best || (s === best && better(key, owner))) { best = s; owner = key; }
        }
        if (owner !== null) nxt[n] = owner;
        const share = best / total;
        if (share < AMBIGUOUS) namb[n] = {share: Math.round(share * 1000) / 1000, owner, step: st.to};
        else {
          const prev = src.get(owner).filter(o => amb[o]).map(o => amb[o]);
          if (prev.length) namb[n] = prev.reduce((a, b) => (b.share < a.share ? b : a));
        }
      }
      cur = nxt; amb = namb; v = st.to; path.push(v);
    }
    return {owners: cur, ambiguous: amb, path};
  }
  function better(a, b) {
    if (b === null) return a !== null;
    if (a === null) return false;
    return a > b;
  }

  const api = {migrateOwners, AMBIGUOUS};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.MapMigrate = api;
})(typeof window !== 'undefined' ? window : this);
