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

  // Данные провинций {id: {population, development, infrastructure}} версии from → версии to.
  // Пересечение старой o и новой n = доля o в back[n] × площадь n. Население старой провинции делится между
  // новыми пропорционально площади пересечения (наибольшие остатки — сумма сохраняется точно);
  // развитость и инфраструктура — средние старых значений, взвешенные по площади пересечения.
  // areaOf(id) — площадь провинции текущей (последней) версии; для промежуточных версий площади нет — берётся 1.
  function migrateProvinces(provs, from, to, migrations, areaOf) {
    const steps = (migrations && migrations.steps) || [];
    let cur = {};
    for (const k in provs) cur[String(k)] = provs[k];
    let v = from;
    while (v < to) {
      const st = steps.find(s => s.from === v);
      if (!st) throw new Error('Нет таблицы соответствия для версии карты ' + v);
      const last = st.to === to, inter = new Map(), byNew = {};   // inter: старый id → [[новый id, площадь]]
      for (const n in st.back) {
        const an = last && areaOf ? (areaOf(+n) || 0) : 1;
        for (const [o, share] of st.back[n]) {
          const w = share * an;
          if (!(w > 0)) continue;
          if (!inter.has(String(o))) inter.set(String(o), []);
          inter.get(String(o)).push([n, w]);
          (byNew[n] = byNew[n] || []).push([String(o), w]);
        }
      }
      const pop = {};
      for (const [o, parts] of inter) {
        const p = cur[o]; if (!p) continue;
        const total = Math.max(0, Math.round(+p.population || 0)), sw = parts.reduce((a, x) => a + x[1], 0);
        const raw = parts.map(x => total * x[1] / sw), base = raw.map(Math.floor);
        let rest = total - base.reduce((a, x) => a + x, 0);
        raw.map((r, i) => [r - base[i], i]).sort((a, b) => b[0] - a[0]).slice(0, rest).forEach(([, i]) => base[i]++);
        parts.forEach(([n], i) => { pop[n] = (pop[n] || 0) + base[i]; });
      }
      const nxt = {};
      for (const n in byNew) {
        let sw = 0, d = 0, f = 0;
        for (const [o, w] of byNew[n]) { const p = cur[o]; if (!p) continue; sw += w; d += w * (+p.development || 1); f += w * (+p.infrastructure || 1); }
        if (!sw) continue;   // новая суша без данных — заполнит игра
        nxt[n] = {population: pop[n] || 0, development: Math.round(d / sw), infrastructure: Math.round(f / sw)};
      }
      cur = nxt; v = st.to;
    }
    return cur;
  }

  const api = {migrateOwners, migrateProvinces, AMBIGUOUS};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.MapMigrate = api;
})(typeof window !== 'undefined' ? window : this);
