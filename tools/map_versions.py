"""Версии карты и таблицы соответствия провинций (old_id → new_id) между версиями.

Каждая сборка, которая пишет карту в game/, вызывает register(...). Функция:
  1) сравнивает новую геометрию провинций с геометрией прошлой версии (game/map_history/geometry_v<N>.json);
  2) если карта не изменилась (те же номера, каждая провинция совпадает с прежней на ≥ 98%), версия остаётся N;
  3) иначе версия становится N+1: считается таблица соответствия N → N+1 по площадям пересечения
     и дописывается в game/map_migrations.js, а упрощённая геометрия новой версии заменяет прежнюю.
Таблицы всех прошлых версий хранятся в map_migrations.js (цепочка 1→2→3…), игра применяет их по очереди.

Таблица одного шага:
  fwd  {old_id: [new_id, доля]}         — куда ушла старая провинция: новая с наибольшим пересечением,
                                          доля = пересечение / площадь старой;
  back {new_id: [[old_id, доля], ...]}  — из чего состоит новая провинция: старые провинции по убыванию,
                                          доля = пересечение / площадь новой (куски меньше 1% отброшены).
Владельцы переводятся по back (так новая провинция получает владельца, даже если при делении
стала «не главной» частью старой): у новой провинции владелец тот, кому раньше принадлежала наибольшая
доля её площади. Если эта доля меньше 70% — перевод неоднозначен, провинция попадает в список.
Новая суша, где в прошлой версии не было ни одной провинции, остаётся ничьей и в список не попадает.

Первая версия: если истории ещё нет, а в game/map_data.js лежит карта без mapVersion, она считается версией 1:
её контуры читаются из путей d. Так старые сценарии и сохранения (29 провинций) тоже переводятся.

Тот же алгоритм перевода есть в game/migrate.js (его использует игра); migrate_owners здесь — копия для тестов.
"""
import glob, json, os, re
from datetime import date
import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.ops import unary_union

STORE_SIMPLIFY = 0.3      # допуск упрощения хранимой геометрии, ед. карты
STORE_DIGITS = 1          # знаков после запятой в хранимых координатах
SAME_SHARE = 0.98         # провинция «та же», если совпадает с прежней на столько
MIN_PIECE = 0.01          # куски пересечения меньше этой доли новой провинции не записываются
AMBIGUOUS = 0.70          # порог неоднозначного перевода

HISTORY_DIR = 'map_history'
MIGRATIONS_JS = 'map_migrations.js'
JS_PREFIX = 'window.MAP_MIGRATIONS = '


# ---------------------------------------------------------------- геометрия
def polys_of(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    return [q for p in getattr(g, 'geoms', []) for q in polys_of(p)]


def simplify_for_store(provs):
    """{id: geom} → {id: geom}, упрощено как покрытие (общие границы соседей упрощаются одинаково)."""
    ids = sorted(provs)
    arr = np.array([provs[i] for i in ids], dtype=object)
    try:
        arr = shapely.coverage_simplify(arr, STORE_SIMPLIFY)
    except Exception:
        arr = shapely.simplify(arr, STORE_SIMPLIFY, preserve_topology=True)
    out = {}
    for i, g in zip(ids, arr):
        g = shapely.set_precision(g, 10 ** -STORE_DIGITS)
        g = shapely.make_valid(g) if not g.is_valid else g
        g = unary_union(polys_of(g))
        out[i] = g if not g.is_empty else provs[i]
    return out


def geom_to_rings(g):
    """MultiPolygon → [[внешнее кольцо, дыры...], ...], кольца без повторной последней точки."""
    res = []
    for p in polys_of(g):
        rings = []
        for r in [p.exterior, *p.interiors]:
            c = [[round(x, STORE_DIGITS), round(y, STORE_DIGITS)] for x, y in list(r.coords)[:-1]]
            if len(c) >= 3:
                rings.append(c)
        if rings:
            res.append(rings)
    return res


def rings_to_geom(polys):
    out = []
    for rings in polys:
        p = Polygon(rings[0], rings[1:])
        out += polys_of(p if p.is_valid else shapely.make_valid(p))
    return unary_union(out)


def path_to_geom(d):
    """Путь SVG из map_data.js ('M x,y L x,y ... Z ...', внешние кольца и дыры) → геометрия (чёт-нечет)."""
    g = Polygon()
    for ring in re.findall(r'M([^MZ]+)Z', d):
        pts = [tuple(map(float, xy.split(','))) for xy in ring.split('L')]
        if len(pts) < 3:
            continue
        p = Polygon(pts)
        p = p if p.is_valid else shapely.make_valid(p)
        g = g.symmetric_difference(p)
    return unary_union(polys_of(g))


def read_map_data(path):
    """game/map_data.js → объект MAP_DATA (или None)."""
    if not os.path.exists(path):
        return None
    s = open(path, encoding='utf-8').read()
    i = s.index('{', s.index('window.MAP_DATA'))
    return json.loads(s[i:s.rindex('}') + 1])


# ---------------------------------------------------------------- таблица соответствия
def compute_step(old, new):
    """old, new: {id: geom}. Возвращает {'fwd': {...}, 'back': {...}} (ключи — строки, как в JSON)."""
    oid = sorted(old)
    nid = sorted(new)
    og = np.array([old[i] for i in oid], dtype=object)
    ng = np.array([new[i] for i in nid], dtype=object)
    oa = shapely.area(og)
    na = shapely.area(ng)
    a, b = shapely.STRtree(og).query(ng, predicate='intersects')  # a — индекс в ng, b — в og
    inter = shapely.area(shapely.intersection(ng[a], og[b]))
    best_fwd = {}   # old → (пересечение, new)
    back = {str(i): [] for i in nid}
    for x, y, s in zip(a, b, inter):
        if s <= 0:
            continue
        o, n = oid[y], nid[x]
        if s > best_fwd.get(o, (0, None))[0]:
            best_fwd[o] = (s, n)
        if na[x] > 0 and s / na[x] >= MIN_PIECE:
            back[str(n)].append([o, round(float(s / na[x]), 3)])
    for v in back.values():
        v.sort(key=lambda t: -t[1])
    fwd = {}
    for k, o in enumerate(oid):
        if o in best_fwd and oa[k] > 0:
            s, n = best_fwd[o]
            fwd[str(o)] = [n, round(float(s / oa[k]), 3)]
        else:
            fwd[str(o)] = [None, 0]
    return {'fwd': fwd, 'back': back}


def is_identity(step, old_ids, new_ids):
    if set(old_ids) != set(new_ids):
        return False
    for i in old_ids:
        f = step['fwd'][str(i)]
        b = step['back'][str(i)]
        if f[0] != i or f[1] < SAME_SHARE or not b or b[0][0] != i or b[0][1] < SAME_SHARE:
            return False
    return True


# ---------------------------------------------------------------- перевод владельцев (копия game/migrate.js)
def migrate_owners(owners, steps, from_version, to_version):
    """owners {str(id): страна}; steps — список шагов из MAP_MIGRATIONS.
    Возвращает (owners, ambiguous), ambiguous {str(new_id): {'share': доля, 'owner': страна, 'step': to}}."""
    cur = {str(k): v for k, v in owners.items()}
    amb = {}
    by_from = {s['from']: s for s in steps}
    v = from_version
    while v < to_version:
        st = by_from.get(v)
        if st is None:
            raise ValueError(f'нет таблицы соответствия для версии карты {v}')
        nxt, namb = {}, {}
        for n, parts in st['back'].items():
            w, src = {}, {}
            for o, share in parts:
                key = cur.get(str(o))           # None — ничья земля
                w[key] = w.get(key, 0) + share
                src.setdefault(key, []).append(str(o))
            if not w:                           # новая суша: раньше здесь провинций не было, остаётся ничьей
                continue
            owner = max(w, key=lambda k: (w[k], k is not None, k or ''))
            if owner is not None:
                nxt[n] = owner
            share = w[owner] / sum(w.values())
            if share < AMBIGUOUS:
                namb[n] = {'share': round(share, 3), 'owner': owner, 'step': st['to']}
            else:                               # неоднозначность прошлых шагов переходит по цепочке
                prev = [amb[o] for o in src[owner] if o in amb]
                if prev:
                    namb[n] = min(prev, key=lambda t: t['share'])
        cur, amb, v = nxt, namb, st['to']
    return cur, amb


# ---------------------------------------------------------------- файлы версий
def load_migrations(game_dir):
    p = os.path.join(game_dir, MIGRATIONS_JS)
    if not os.path.exists(p):
        return None
    s = open(p, encoding='utf-8').read()
    i = s.index(JS_PREFIX) + len(JS_PREFIX)
    return json.loads(s[i:s.rindex('}') + 1])


def save_migrations(game_dir, mig):
    with open(os.path.join(game_dir, MIGRATIONS_JS), 'w', encoding='utf-8') as fh:
        fh.write('// Сгенерировано tools/map_versions.py. Таблицы соответствия провинций между версиями карты.\n')
        fh.write('// back: {новый id: [[старый id, доля площади новой], ...]}, fwd: {старый id: [новый id, доля площади старой]}\n')
        fh.write(JS_PREFIX + json.dumps(mig, ensure_ascii=False, separators=(',', ':')) + ';\n')


def load_geometry(path):
    j = json.load(open(path, encoding='utf-8'))
    return j['version'], {int(k): rings_to_geom(v) for k, v in j['provinces'].items()}


def save_geometry(game_dir, version, provs, note):
    d = os.path.join(game_dir, HISTORY_DIR)
    os.makedirs(d, exist_ok=True)
    for old in glob.glob(os.path.join(d, 'geometry_v*.json')):
        os.remove(old)
    with open(os.path.join(d, f'geometry_v{version}.json'), 'w', encoding='utf-8') as fh:
        json.dump({'version': version, 'note': note, 'simplify': STORE_SIMPLIFY,
                   'provinces': {str(i): geom_to_rings(g) for i, g in sorted(provs.items())}},
                  fh, ensure_ascii=False, separators=(',', ':'))


def latest_geometry(game_dir):
    fs = glob.glob(os.path.join(game_dir, HISTORY_DIR, 'geometry_v*.json'))
    if not fs:
        return None
    fs.sort(key=lambda f: int(re.search(r'_v(\d+)\.json$', f).group(1)))
    return load_geometry(fs[-1])


def register(game_dir, provs, note=''):
    """provs {id: геометрия в единицах карты} — карта, которая сейчас пишется в game/. Возвращает mapVersion."""
    provs = {int(k): g for k, g in provs.items()}
    mig = load_migrations(game_dir) or {'current': 0, 'steps': []}
    prev = latest_geometry(game_dir)
    if prev is None:
        md = read_map_data(os.path.join(game_dir, 'map_data.js'))
        if md is not None and 'mapVersion' not in md:
            # карта, собранная до появления версий, — версия 1
            v1 = simplify_for_store({p['id']: path_to_geom(p['d']) for p in md['provinces']})
            save_geometry(game_dir, 1, v1, 'карта до появления версий (из map_data.js)')
            mig['current'] = 1
            prev = (1, v1)
            print('  [версии] прежняя карта из game/map_data.js записана как версия 1')
    stored = simplify_for_store(provs)
    if prev is None:
        v = max(1, mig['current'])
        save_geometry(game_dir, v, stored, note)
        mig['current'] = v
        save_migrations(game_dir, mig)
        print(f'  [версии] истории нет, карта записана как версия {v}')
        return v
    pv, pg = prev
    # сравнение — в одинаково упрощённом виде (тот же вход даёт ту же геометрию), таблица — по полной новой
    if is_identity(compute_step(pg, stored), list(pg), list(stored)):
        if mig['current'] != pv:
            mig['current'] = pv
        save_migrations(game_dir, mig)
        print(f'  [версии] геометрия не изменилась, версия карты остаётся {pv}')
        return pv
    v = pv + 1
    step = compute_step(pg, provs)
    amb = sum(1 for b in step['back'].values() if not b or b[0][1] < AMBIGUOUS)
    mig['steps'] = [s for s in mig['steps'] if s['from'] < pv]
    mig['steps'].append({'from': pv, 'to': v, 'date': date.today().isoformat(), 'note': note,
                         'provinces': len(provs), **step})
    mig['current'] = v
    save_migrations(game_dir, mig)
    save_geometry(game_dir, v, stored, note)
    print(f'  [версии] новая версия карты {v} (было {pv}): провинций {len(pg)} → {len(provs)}, '
          f'новых провинций без явного предка (< {AMBIGUOUS:.0%} от одной старой): {amb}')
    return v
