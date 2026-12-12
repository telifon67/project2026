// Отчёт о переводе встроенных сценариев старой версии карты на текущую (game/migrate.js).
// Запуск из корня проекта: node tools/report_migration.js старый_map_data.js [ещё…]
//   старый map_data.js берётся из git, например: git show <коммит>:game/map_data.js > /tmp/map_v2.js
// Для каждого сценария старого файла: владельцы переводятся по цепочке таблиц game/map_migrations.js
// и сравниваются с владельцами встроенного сценария того же года в текущем game/map_data.js.
// Отчёт — tools/out/migration_report.txt (провинции, где владелец не совпал, от крупных к мелким).
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
function load(p, name) { const w = {}; new Function('window', fs.readFileSync(p, 'utf8'))(w); return w[name]; }
const M = require(path.join(ROOT, 'game', 'migrate.js'));
const MIG = load(path.join(ROOT, 'game', 'map_migrations.js'), 'MAP_MIGRATIONS');
const NEW = load(path.join(ROOT, 'game', 'map_data.js'), 'MAP_DATA');
const area = {}, name = {};
for (const p of NEW.provinces) { area[p.id] = p.area; name[p.id] = p.name; }
const total = Object.values(area).reduce((a, b) => a + b, 0);
const out = [];
for (const src of process.argv.slice(2)) {
  const OLD = load(src, 'MAP_DATA');
  for (const s of OLD.scenarios) {
    const ns = NEW.scenarios.find(x => x.year === s.year);
    if (!ns) continue;
    const r = M.migrateOwners(s.owners, OLD.mapVersion, NEW.mapVersion, MIG);
    const diff = [];
    let da = 0;
    for (const id in area) {
      const a = r.owners[id] || null, b = ns.owners[id] || null;
      if (a !== b) { diff.push([id, a, b]); da += area[id]; }
    }
    out.push(`Версия ${OLD.mapVersion} → ${NEW.mapVersion}, сценарий ${s.year} (путь ${r.path.join(' → ')}): ` +
      `владелец не совпал у ${diff.length} из ${Object.keys(area).length} провинций ` +
      `(${(da / total * 100).toFixed(2)}% площади), неоднозначных ${Object.keys(r.ambiguous).length}`);
    for (const [id, a, b] of diff.sort((x, y) => area[y[0]] - area[x[0]]))
      out.push(`    ${String(id).padStart(5)} ${name[id].padEnd(32)} ${area[id].toFixed(1).padStart(7)} ед.²  ` +
        `перевод: ${a}, встроенный: ${b}` + (r.ambiguous[id] ? `  (неоднозначная, доля ${r.ambiguous[id].share})` : ''));
  }
}
fs.mkdirSync(path.join(ROOT, 'tools', 'out'), {recursive: true});
fs.writeFileSync(path.join(ROOT, 'tools', 'out', 'migration_report.txt'), out.join('\n') + '\n');
console.log(out.join('\n'));
