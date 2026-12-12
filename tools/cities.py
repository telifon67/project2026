"""Города провинций: главный город, до трёх крупных городов, исторические названия, столицы.

Источник — Natural Earth 10m populated places (tools/sources/ne_populated_places.geojson.gz, без интернета).
  - Город относится к провинции, внутри которой лежит (прибрежный, чуть вне контура, — к ближайшей не дальше NEAR).
  - Главный город — крупнейший по населению (POP_MAX) из городов не меньше BIG жителей, при равенстве —
    административный центр; если таких нет — ближайший к центру провинции малый город; если городов нет
    совсем — по исторической области (game/data/historical_areas.json: ближайшая точка не дальше AREA_NEAR),
    а если и её нет — по региону; такие провинции — в tools/out/no_city.txt.
  - Поле region — административная единица 1936 г. (game/data/regions_1936.json: по главному городу или коду
    admin-1 Natural Earth), где известна; иначе — регион Natural Earth. Таблицу генератор только читает.
  - Названия — NAME_RU (Natural Earth), поправки — RU_FIX ниже.
  - Исторические названия 1936/1939 — game/data/city_names_historical.json (правится руками, генератор только читает):
    [{"city": NAME_EN, "ru": современное, "names": {"1936": ..., "1939": ...}} или "byOwner": {tag: название}]
    byOwner — название, если провинция в этот год принадлежит стране tag (Позен у Германии, Познань у Польши).
  - Столицы — поле capital в game/data/countries.json (название города, современное или историческое).
"""
import gzip, json, math, os, re, sys
from shapely.geometry import Point
from shapely.ops import nearest_points
from shapely.strtree import STRtree

BIG = 20000          # «город»: население не меньше этого; меньше — «малый город»
NEAR = 2.0           # ед. карты: город чуть вне контура провинции (берег) относится к ближайшей
CAP_NEAR = 30.0      # столица за краем карты (Тегеран, Каир) — к ближайшей провинции, точка — на её краю
TOP = 3              # сколько крупных городов хранить у провинции
AREA_NEAR = 40.0     # ед. карты (≈250 км): историческая область для провинции без городов — не дальше этого
ADMIN_RANK = {'Admin-0 capital': 0, 'Admin-0 capital alt': 1, 'Admin-0 region capital': 2,
              'Admin-1 capital': 3, 'Admin-1 region capital': 4}
# названия Natural Earth, которые в игре пишем иначе (современные переименования без исторического смысла)
RU_FIX = {'Klagenfurt': 'Клагенфурт', 'Dombarovsky': 'Домбаровский'}


def load_places(sources, proj):
    with gzip.open(os.path.join(sources, 'ne_populated_places.geojson.gz'), 'rt', encoding='utf-8') as fh:
        feats = json.load(fh)['features']
    out = []
    for f in feats:
        p = f['properties']
        lon, lat = f['geometry']['coordinates']
        x, y = proj(lon, lat)
        en = p.get('NAME_EN') or p.get('NAME')
        ru = RU_FIX.get(en) or (p.get('NAME_RU') or '').strip() or en
        out.append({'en': en, 'local': p.get('NAME'), 'ru': ru, 'pop': int(p.get('POP_MAX') or 0),
                    'rank': ADMIN_RANK.get(p.get('FEATURECLA'), 9), 'x': x, 'y': y})
    return out


def load_rules(path):
    rules = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else []
    by = {}
    for r in rules:
        for k in [r['city'], *r.get('also', [])]:
            by[k] = r
    return rules, by


def year_names(city, owners, rule):
    """{год: название} для города по правилу (или None)."""
    if not rule:
        return None
    out = {}
    for y, tag in owners.items():
        n = (rule.get('names') or {}).get(y) or (rule.get('byOwner') or {}).get(tag)
        if n and n != city['ru']:
            out[y] = n
    return out or None


def load_areas(path, proj):
    if not os.path.exists(path):
        return []
    return [{'name': a['name'], 'xy': proj(a['lon'], a['lat'])} for a in json.load(open(path, encoding='utf-8'))['areas']]


def load_towns(path, proj):
    """Малые города (game/data/towns_extra.json) — для названий провинций без городов Natural Earth."""
    if not os.path.exists(path):
        return []
    return [{'name': t['name'], 'xy': proj(t['lon'], t['lat'])} for t in json.load(open(path, encoding='utf-8'))['towns']]


def load_regions(path):
    d = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
    return d.get('byCity') or {}, d.get('byAdmin1') or {}


def base_key(k):
    for ch in '#@~':
        k = k.split(ch)[0]
    return k


def assign(final, places, years, rules_path, capitals, out_dir, areas=None, regions=None, towns=None):
    """Возвращает {id провинции: {'name', 'names', 'cx', 'cy', 'cities', 'inside', 'region'?}};
    пишет no_city.txt и historical_names.txt. areas — исторические области (load_areas), regions — load_regions."""
    areas = areas or []
    towns = towns or []
    by_city, by_adm = regions or ({}, {})
    used_areas = set()
    geoms = [f['geom'] for f in final]
    tree = STRtree(geoms)
    inside = {f['id']: [] for f in final}
    town_in = {}   # id провинции → малые города из towns_extra.json внутри неё
    for t in towns:
        for i in tree.query(Point(*t['xy']), predicate='intersects'):
            town_in.setdefault(final[int(i)]['id'], []).append(t)
    for c in places:
        pt = Point(c['x'], c['y'])
        hit = tree.query(pt, predicate='intersects')
        if len(hit):
            i = int(hit[0])
        else:
            i = int(tree.nearest(pt))
            dist = geoms[i].distance(pt)
            is_cap = c['ru'] in capitals or c['en'] in capitals
            if dist > (CAP_NEAR if is_cap else NEAR):
                continue
            if dist > NEAR:   # точка столицы — на краю провинции, внутри карты
                q = nearest_points(geoms[i].buffer(-0.5) if geoms[i].buffer(-0.5).area else geoms[i], pt)[0]
                c = {**c, 'x': q.x, 'y': q.y, 'pop': 0}
        inside[final[i]['id']].append(c)
    _, rules = load_rules(rules_path)
    used_rules, applied, no_city, res = set(), [], [], {}
    for f in final:
        cs = sorted(inside[f['id']], key=lambda c: (-c['pop'], c['rank'], c['ru']))
        big = [c for c in cs if c['pop'] >= BIG]
        if big:
            main = min(big, key=lambda c: (-c['pop'], c['rank']))
        elif cs:
            main = min(cs, key=lambda c: (math.hypot(c['x'] - f['lx'], c['y'] - f['ly']), c['rank']))
        else:
            main = None
        owners = {str(y): f[f'owner_{y}'] for y in years}
        top = ([main] if main else []) + [c for c in big if c is not main][:TOP - 1]
        # столицы стран всегда в списке городов провинции, чтобы игра находила их по названию
        top += [c for c in cs if c not in top and (c['ru'] in capitals or c['en'] in capitals)]
        cities = []
        for c in top:
            rule = rules.get(c['en']) or rules.get(c['local'])
            yn = year_names(c, owners, rule)
            if rule:
                used_rules.add(id(rule))
            if yn:
                applied.append((f, c, yn, c is main))
            e = {'name': c['ru'], 'pop': c['pop'], 'x': round(c['x'], 1), 'y': round(c['y'], 1)}
            if yn:
                e['names'] = yn
            cities.append(e)
        if main:
            name, cx, cy = main['ru'], main['x'], main['y']
            names = {str(y): (cities[0].get('names') or {}).get(str(y), name) for y in years}
        elif town_in.get(f['id']):
            # без городов Natural Earth: малый город из towns_extra.json, ближайший к центру провинции
            t = min(town_in[f['id']], key=lambda t: math.hypot(t['xy'][0] - f['lx'], t['xy'][1] - f['ly']))
            name, (cx, cy) = t['name'], t['xy']
            names = {str(y): name for y in years}
            no_city.append(f)
        else:
            name, cx, cy = f['name'], f['lx'], f['ly']
            # без городов: часть, названная по региону со стороной света или номером («Коми — юг 2»), —
            # по исторической области: ближайшая свободная точка, затем ближайшая занятая
            cand = [] if not re.search(r' — | \d+$', name) else sorted((math.hypot(a['xy'][0] - f['lx'], a['xy'][1] - f['ly']), k) for k, a in enumerate(areas))
            cand = [(d, k) for d, k in cand if d <= AREA_NEAR]
            free = [(d, k) for d, k in cand if k not in used_areas]
            if free or cand:
                k = (free or cand)[0][1]
                used_areas.add(k)
                name = areas[k]['name']
            names = {str(y): name for y in years}
            no_city.append(f)
        # ключ «NAME_EN|страна» — для одноимённых городов (Брест в Белоруссии и во Франции)
        region = (by_city.get(f"{main['en']}|{f['country']}") or by_city.get(main['en'])) if main else None
        region = region or by_adm.get(base_key(f['key']))
        res[f['id']] = {'name': name, 'names': names, 'cx': round(cx, 1), 'cy': round(cy, 1), 'cities': cities,
                        'inside': inside[f['id']]}   # все города провинции — для распределения населения (province_stats.py)
        if region:
            res[f['id']]['region'] = region
    # уникальность: одинаковые названия главных городов — с уточнением региона, затем номером
    groups = {}
    for f in final:
        groups.setdefault(res[f['id']]['name'], []).append(f)
    for n, fs in groups.items():
        if len(fs) < 2:
            continue
        for k, f in enumerate(sorted(fs, key=lambda f: f['id'])):
            reg = res[f['id']].get('region') or f.get('rname') or ''
            q = f'{n} ({reg})' if reg and reg != n and len({g.get("rname") for g in fs}) == len(fs) else f'{n} {k + 1}'
            r = res[f['id']]
            r['names'] = {y: (q if v == n else v) for y, v in r['names'].items()}
            r['name'] = q
            if r['cities']:
                r['cities'][0]['name'] = q
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, 'no_city.txt'), 'w', encoding='utf-8') as fh:
        fh.write(f'# Провинции без городов Natural Earth (название — по исторической области или региону): {len(no_city)}\n')
        for f in sorted(no_city, key=lambda f: f['id']):
            fh.write(f"{f['id']}\t{f['key']}\t{res[f['id']]['name']}\t1936: {f['owner_1936']}\t1939: {f['owner_1939']}\n")
    with open(os.path.join(out_dir, 'historical_names.txt'), 'w', encoding='utf-8') as fh:
        fh.write(f'# Применённые исторические названия ({len(applied)}): провинция, город, по годам\n')
        for f, c, yn, is_main in sorted(applied, key=lambda a: (a[0]['id'], -a[1]['pop'])):
            ys = ', '.join(f'{y}: {n}' for y, n in sorted(yn.items()))
            fh.write(f"{c['ru']} → {ys}\t({'главный город' if is_main else 'город'} провинции {f['id']}, "
                     f"владелец {f['owner_1936']}/{f['owner_1939']})\n")
        unused = [r for r in json.load(open(rules_path, encoding='utf-8'))] if os.path.exists(rules_path) else []
        unused = [r for r in unused if id(rules.get(r['city'])) not in used_rules]
        if unused:
            fh.write(f'\n# Правила без подходящего города среди главных и крупных городов провинций ({len(unused)}):\n')
            for r in unused:
                fh.write(f"{r['city']} ({r.get('ru', '')})\n")
    print(f'  [города] с главным городом: {len(final) - len(no_city)}, без городов: {len(no_city)} '
          f'(tools/out/no_city.txt); исторических названий: {len(applied)} (tools/out/historical_names.txt)')
    return res


def find_capitals(countries, pnames):
    """{tag: ключ провинции} по названию города столицы; неизвестный город — понятная ошибка."""
    idx = {}
    for key, e in pnames.items():
        ns = {e['name'], *e['names'].values()}
        for c in e.get('cities', []):
            ns |= {c['name'], *(c.get('names') or {}).values()}
        for n in ns:
            idx.setdefault(n.lower(), []).append(key)
    out, bad = {}, []
    for c in countries:
        cap = c.get('capital')
        if not cap:
            continue
        keys = idx.get(cap.lower())
        if not keys:
            bad.append(f"{c['tag']} ({c['name']}): «{cap}»")
        else:
            out[c['tag']] = keys[0]
    if bad:
        sys.exit('Столица не найдена среди городов провинций (game/data/countries.json, поле capital):\n  '
                 + '\n  '.join(bad) + '\nНазвание должно совпадать с городом провинции (province_names.json: name, '
                 'names или cities) — современным или историческим.')
    return out
