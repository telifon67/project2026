"""Проверка перевода сценария между версиями карты.

1) Собирает карту провинций три раза (tools/build_provinces.py --no-images) в tools/out/test_migration/:
   base — обычные MIN_AREA/MAX_AREA, small — MIN/MAX × 0.6, large — MIN/MAX × 1.5.
2) Регистрирует их как версии 1 → 2 → 3 во временной папке «game» тем же tools/map_versions.register,
   что и настоящая сборка (с упрощённой хранимой геометрией и таблицами соответствия).
3) Берёт сценарий 1936 на версии 1 (owner_1936 из base) и переводит его кодом игры game/migrate.js
   (через node; копия на Python сверяется с ним): напрямую 1 → 2 и цепочкой 1 → 2 → 3.
4) Сравнивает результат с настоящими owner_1936 версий 2 и 3: сколько провинций сменили владельца
   (должно быть близко к нулю) и сколько попало в список неоднозначных (пересечение < 70%).
5) Пишет tools/out/test_migration/report.txt и debug_migration.png
   (красные — сменили владельца, жёлтые — неоднозначные).

Запуск из корня проекта: python tools/test_migration.py [--reuse]   (--reuse — не пересобирать карты, если уже есть)
Код выхода 1, если владельца сменило больше 1% провинций.
"""
import argparse, json, os, shutil, subprocess, sys, tempfile
import shapely
from shapely.geometry import shape
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import map_versions as mv  # noqa: E402

OUT = os.path.join(HERE, 'out', 'test_migration')
VARIANTS = [('base', 1.0, 1.0), ('small', 0.6, 0.6), ('large', 1.5, 1.5)]
FAIL_SHARE = 0.01

ap = argparse.ArgumentParser()
ap.add_argument('--reuse', action='store_true', help='не пересобирать карты, если они уже собраны')
args = ap.parse_args()
os.makedirs(OUT, exist_ok=True)

# ---------------------------------------------------------------- 1) три сборки
maps = {}
for name, smin, smax in VARIANTS:
    d = os.path.join(OUT, name)
    gj = os.path.join(d, 'provinces_balanced.geojson')
    if not (args.reuse and os.path.exists(gj)):
        print(f'Сборка {name}: MIN_AREA × {smin}, MAX_AREA × {smax}…', flush=True)
        r = subprocess.run([sys.executable, os.path.join(HERE, 'build_provinces.py'), '--out', d, '--no-images',
                            '--min-scale', str(smin), '--max-scale', str(smax)],
                           capture_output=True, text=True)
        if r.returncode:
            print(r.stdout[-3000:], r.stderr[-3000:])
            sys.exit(f'сборка {name} упала')
    j = json.load(open(gj, encoding='utf-8'))
    feats = {f['properties']['id']: f for f in j['features']}
    maps[name] = {'geom': {i: shape(f['geometry']) for i, f in feats.items()},
                  'props': {i: f['properties'] for i, f in feats.items()},
                  'countries': j.get('countries', {})}
    print(f'  {name}: провинций {len(feats)}')

# ---------------------------------------------------------------- 2) версии 1 → 2 → 3, как при настоящих сборках
game = tempfile.mkdtemp(prefix='test_migration_game_')
try:
    vers = {}
    for name, *_ in VARIANTS:
        vers[name] = mv.register(game, maps[name]['geom'], f'test_migration: {name}')
    # повторная сборка той же карты не должна давать новую версию
    again = mv.register(game, maps['large']['geom'], 'test_migration: large повторно')
    mig = mv.load_migrations(game)
    shutil.copy(os.path.join(game, mv.MIGRATIONS_JS), os.path.join(OUT, 'map_migrations_test.js'))
finally:
    shutil.rmtree(game, ignore_errors=True)
assert [vers[n] for n, *_ in VARIANTS] == [1, 2, 3], vers
assert again == 3, f'повторная сборка без изменений дала версию {again}'

# ---------------------------------------------------------------- 3) перевод сценария 1936
base = maps['base']
scen = {'name': 'Тест 1936', 'mapVersion': 1,
        'owners': {str(i): p['owner_1936'] for i, p in base['props'].items()}}


def migrate_js(owners, frm, to):
    code = ("const M=require(process.argv[1]);let s='';process.stdin.on('data',d=>s+=d).on('end',()=>{"
            "const a=JSON.parse(s);process.stdout.write(JSON.stringify(M.migrateOwners(a.owners,a.from,a.to,a.mig)));});")
    r = subprocess.run(['node', '-e', code, os.path.join(ROOT, 'game', 'migrate.js')],
                       input=json.dumps({'owners': owners, 'from': frm, 'to': to, 'mig': mig}),
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


have_node = shutil.which('node') is not None
lines = ['Проверка перевода сценария 1936 между версиями карты', '']
lines.append('Сборки: ' + ', '.join(f'{n} (MIN×{a}, MAX×{b}) — {len(maps[n]["geom"])} пров., версия {vers[n]}'
                                    for n, a, b in VARIANTS))
lines.append(f'Повторная сборка без изменений: версия осталась {again}')
for s in mig['steps']:
    raw = sum(1 for b in s['back'].values() if not b or b[0][1] < mv.AMBIGUOUS)
    lines.append(f'Шаг {s["from"]} → {s["to"]}: новых провинций, у которых нет одной старой с пересечением ≥ 70%: '
                 f'{raw} из {len(s["back"])} (это нормально при другом делении; для владельцев считается доля страны)')
lines.append('Код перевода: ' + ('game/migrate.js через node, сверен с копией на Python' if have_node
                                 else 'node не найден, только копия на Python из map_versions.py'))
lines.append('')

ok = True
results = {}
for target in ('small', 'large'):
    to = vers[target]
    py_owners, py_amb = mv.migrate_owners(scen['owners'], mig['steps'], 1, to)
    if have_node:
        js = migrate_js(scen['owners'], 1, to)
        if js['owners'] != py_owners or set(js['ambiguous']) != set(py_amb):
            ok = False
            lines.append(f'!!! game/migrate.js и Python разошлись для версии {to}')
        owners, amb = js['owners'], js['ambiguous']
    else:
        owners, amb = py_owners, py_amb
    t = maps[target]
    changed = [i for i, p in t['props'].items() if owners.get(str(i)) != p['owner_1936']]
    tot_area = sum(p['area'] for p in t['props'].values())
    ch_area = sum(t['props'][i]['area'] for i in changed)
    chain = ' → '.join(str(v) for v in range(1, to + 1))
    lines.append(f'Версия 1 → {to} ({target}, цепочка {chain}):')
    lines.append(f'  сменили владельца: {len(changed)} из {len(t["props"])} провинций '
                 f'({len(changed) / len(t["props"]):.1%}), {ch_area / tot_area:.2%} площади')
    lines.append(f'  неоднозначных (доля владельца < 70%): {len(amb)}')
    names = lambda c: t['countries'].get(c, {}).get('name', c) if c else 'ничья'
    for i in sorted(changed, key=lambda i: -t['props'][i]['area']):
        p = t['props'][i]
        a = amb.get(str(i))
        lines.append(f'    сменила: {i:5d} {p["name"][:38]:38s} {p["area"]:7.1f}  было бы {names(p["owner_1936"])}, '
                     f'стало {names(owners.get(str(i)))}' + (f'  (в списке неоднозначных, доля {a["share"]:.0%})' if a else ''))
    for i, a in sorted(amb.items(), key=lambda kv: kv[1]['share']):
        if int(i) in changed:
            continue
        p = t['props'][int(i)]
        lines.append(f'    неоднозначна: {int(i):5d} {p["name"][:38]:38s} доля {a["share"]:.0%}, '
                     f'владелец {names(a["owner"])} (верно)')
    lines.append('')
    if len(changed) > FAIL_SHARE * len(t['props']):
        ok = False
    results[target] = (changed, amb, owners)

lines.append('ИТОГ: ' + ('пройдено' if ok else f'НЕ пройдено (порог {FAIL_SHARE:.0%} провинций или расхождение JS/Python)'))
report = '\n'.join(lines)
print(report)
open(os.path.join(OUT, 'report.txt'), 'w', encoding='utf-8').write(report + '\n')

# ---------------------------------------------------------------- 5) картинка: итог цепочки на версии 3
j = json.load(open(os.path.join(OUT, 'base', 'provinces_balanced.geojson'), encoding='utf-8'))
VX, VY, VW, VH = j['projection']['view']
S = 2
SEA = (28, 52, 72)
panels = []
for target in ('small', 'large'):
    changed, amb, owners = results[target]
    t = maps[target]
    img = Image.new('RGB', (VW * S, VH * S), SEA)
    dr = ImageDraw.Draw(img)
    tx = lambda x, y: ((x - VX) * S, (y - VY) * S)

    def col(i):
        if i in changed:
            return (230, 40, 40)
        if str(i) in amb:
            return (255, 210, 40)
        c = t['countries'].get(owners.get(str(i)), {}).get('color', '#777777')
        r, g, b = (int(c[k:k + 2], 16) for k in (1, 3, 5))
        return ((r + 2 * 70) // 3, (g + 2 * 80) // 3, (b + 2 * 75) // 3)  # приглушённо
    for i, g in t['geom'].items():
        for poly in mv.polys_of(g):
            dr.polygon([tx(*p) for p in poly.exterior.coords], fill=col(i), outline=(30, 30, 30))
            for h in poly.interiors:
                dr.polygon([tx(*p) for p in h.coords], fill=SEA)
    try:
        fnt = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 26)
    except OSError:
        fnt = ImageFont.load_default()
    title = (f'Версия 1 → {vers[target]} ({target}, {len(t["geom"])} пров.): красные — сменили владельца '
             f'({len(changed)}), жёлтые — неоднозначные ({len(amb)})')
    dr.text((12, 10), title, fill=(255, 255, 255), font=fnt, stroke_width=3, stroke_fill=(0, 0, 0))
    panels.append(img)
sheet = Image.new('RGB', (panels[0].width, panels[0].height * 2 + 6), (255, 255, 255))
for k, p in enumerate(panels):
    sheet.paste(p, (0, k * (p.height + 6)))
sheet.save(os.path.join(OUT, 'debug_migration.png'), optimize=True)
print(f'Сохранено: {OUT}/report.txt, debug_migration.png')
sys.exit(0 if ok else 1)
