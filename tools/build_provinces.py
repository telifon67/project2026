"""Шаг 1: сырые провинции из Natural Earth admin-1 (10m) для карты Европы.

Что делает:
  1) читает исходные данные из tools/sources/ (Natural Earth admin-1, historical-basemaps; без интернета,
     обновление — python tools/update_sources.py);
  2) оставляет то, что попадает в окно view, переводит в проекцию игры и обрезает по окну;
  3) упрощает контуры как покрытие (shapely.coverage_simplify): общая граница соседей
     упрощается один раз, поэтому щелей и наложений не появляется;
  4) приклеивает осколки, острова и целые провинции меньше порога площади
     к ближайшей провинции той же страны;
  5) пишет tools/out/provinces_raw.geojson и tools/out/debug_raw.png.

Проекция и окно view берутся из build_1939.py: оттуда читаются (без запуска скрипта)
LON0, LAT0, R, proj() и VX, VY, VW, VH. Координаты в geojson — в единицах карты игры
(ось y направлена вниз), площадь — в квадратных единицах карты (1 ед. ≈ 6,37 км, 1 ед.² ≈ 40,6 км²).

Шаг 2–3 (исторические границы и баланс, вторая половина файла):
  6) строит границы 1914, 1936 и 1939 годов (historical-basemaps + build_1939.py + ручные правки
     из списков EDITS_*), режет по ним и по дополнительным линиям 1938–1941 (HIST_LINES) провинции
     и записывает каждой owner_1914/1936/1939;
  7) ячейка = набор владельцев по всем годам + зоны HIST_LINES; мелкие провинции (MIN по REGIONS/DENSITY)
     сливаются только внутри ячейки,
     осколки без соседа своей ячейки приклеиваются к соседу (список — tools/out/slivers.txt);
  8) крупные провинции делятся на части примерно равной площади (k-means + Вороной);
  9) пишет tools/out/provinces_balanced.geojson, stats.txt и картинки debug_balanced.png,
     debug_owners_<год>.png, debug_zoom_<регион>.png, debug_hist_lines.png (отчёт — hist_lines.txt).

Шаг 4–5 (экспорт в игру):
 10) острова: 12 крупных (KEEP_ISLANDS) — отдельные провинции, мелкие — к ближайшей провинции своей ячейки;
 11) пишет game/map_data.js (прежний формат MAP_DATA + edges — общие участки границ соседей, b = 0 для
     берега, + countries — копия базы game/data/countries.json, + scenarios 1936 и 1939 со странами-ссылками
     по tag; scenario = 1936) и game/provinces.png, вызывает map_versions.register();
     tools/out/debug_edges.png — картинка границ.

Запуск из корня проекта: python tools/build_provinces.py
Параметры (для опытов и tools/test_migration.py):
  --min-scale K, --max-scale K  — умножить MIN_AREA / MAX_AREA всех регионов на K;
  --out DIR                     — куда писать результаты вместо tools/out;
  --no-images                   — не рисовать картинки шага 2–3 (быстрее);
  --game DIR                    — куда писать map_data.js и provinces.png (по умолчанию game/; при --out — никуда).
"""
import argparse, ast, gzip, json, math, os, sys
import numpy as np
import shapely
import geopandas as gpd
from shapely.geometry import box, mapping
from shapely.ops import unary_union
from shapely.algorithms.polylabel import polylabel
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'out')
# Исходные данные лежат в репозитории (tools/sources/, см. README там): генератор работает без интернета.
# Обновить их из Natural Earth и historical-basemaps — отдельной командой: python tools/update_sources.py
SOURCES = os.path.join(HERE, 'sources')


def read_source(name):
    path = os.path.join(SOURCES, name)
    if not os.path.exists(path):
        sys.exit(f'Нет {path}. Исходные данные генератора скачиваются отдельно: python tools/update_sources.py')
    with gzip.open(path, 'rt', encoding='utf-8') as fh:
        return json.load(fh)['features']

CLIP_LL = box(-45, 25, 100, 85)   # грубый фильтр в градусах (как в build_1939.py), до проекции
SIMPLIFY = 0.25                   # допуск упрощения, ед. карты (≈1,6 км)
MIN_AREA = 8.0                    # порог площади осколка/провинции, ед.² (≈325 км²)
MIN_COUNTRY = 1.0                 # страна меньше этого (Монако, Ватикан…) приклеивается к соседу
KM_PER_UNIT = 6.371               # 1 ед. карты в км (R проекции = 1000, радиус Земли 6371 км); 1 ед.² ≈ 40,6 км²
# Озёра (Natural Earth lakes 10m, tools/sources/ne_lakes.geojson.gz) вырезаются из суши, если площадь не меньше
# порога. Берутся только природные озёра (featurecla Lake и Alkaline Lake — Ван, Туз): водохранилищ (Рыбинское,
# Куйбышевское…) в 1936 г. не было. LAKE_NATURAL — природные озёра, которые Natural Earth отметил как водохранилища.
LAKE_MIN_KM2 = 250
LAKE_KINDS = {'Lake', 'Alkaline Lake'}
LAKE_NATURAL = {"Lake Il'Men'"}   # Ильмень: подпор Новгородской ГЭС мал, озеро природное

# ---------------------------------------------------------------- шаг 2–3: исторические границы и баланс
HIST_YEARS = [1914, 1936, 1939]   # годы, чьи границы обязательны; 1936 — основной сценарий (1 января 1936)

# Размер провинций по регионам, ед.² карты (1 ед.² ≈ 40,6 км²). Регион провинции определяется по её центру.
#   MIN_AREA — провинция меньше этого сливается с соседом своей ячейки;
#   MAX_AREA — провинция больше этого делится на части примерно равной площади.
REGIONS = {
    #  код        название                                    MIN_AREA  MAX_AREA
    'europe': ('Европа',                                         220,      700),
    'mena':   ('Сев. Африка, Ближний Восток, Закавказье',        450,     1400),
    'desert': ('Пустыни (Сахара, Аравия, Сирийская)',           1500,     6000),
    'sparse': ('Малонаселённые: Урал, Сибирь, Ср. Азия, Крайний Север, Гренландия', 900, 3000),
}
# Плотность провинций в Европе по странам (страна — современная, по Natural Earth adm0_a3; регион europe).
# Страны не из таблицы берут MIN/MAX региона. Север Италии — 'ITA_N' (центр провинции севернее ITA_N_LAT).
# Ориентиры: департамент Франции ≈ 5–6 тыс. км² ≈ 140 ед.²; провинция Нидерландов ≈ 3,5 тыс. км².
DENSITY = {
    #  страна     MIN_AREA  MAX_AREA
    'FRA':   (55,  250),   # ≈ по департаментам: больше 250 ед.² (≈10 тыс. км²) делится, мельче 55 — сливается
    'DEU':   (55,  130),
    'POL':   (55,  130),
    'CZE':   (50,  130),
    'SVK':   (50,  130),
    'AUT':   (50,  130),
    'HUN':   (50,  130),
    'CHE':   (35,  110),
    'NLD':   (30,   90),
    'BEL':   (30,   90),
    'LUX':   (20,   70),
    'DNK':   (35,  110),
    'GBR':   (50,  130),
    'IRL':   (50,  130),
    'EST':   (50,  130),
    'LVA':   (50,  130),
    'LTU':   (50,  130),
    'ITA_N': (50,  130),
}
ITA_N_LAT = 43.8
_ap = argparse.ArgumentParser(description='Провинции карты: Natural Earth admin-1 + исторические границы')
_ap.add_argument('--min-scale', type=float, default=1.0, help='множитель MIN_AREA всех регионов')
_ap.add_argument('--max-scale', type=float, default=1.0, help='множитель MAX_AREA всех регионов')
_ap.add_argument('--out', default=None, help='папка результатов (по умолчанию tools/out)')
_ap.add_argument('--no-images', action='store_true', help='не рисовать картинки шага 2–3')
_ap.add_argument('--game', default=None, help='куда писать map_data.js и provinces.png (по умолчанию game/, '
                                              'а при --out — никуда)')
ARGS = _ap.parse_args()
if ARGS.out:
    OUT = os.path.abspath(ARGS.out)
if ARGS.min_scale != 1 or ARGS.max_scale != 1:
    REGIONS = {k: (t, round(mn * ARGS.min_scale), round(mx * ARGS.max_scale)) for k, (t, mn, mx) in REGIONS.items()}
    DENSITY = {k: (round(mn * ARGS.min_scale), round(mx * ARGS.max_scale)) for k, (mn, mx) in DENSITY.items()}
    print('Размеры провинций изменены:', ', '.join(f'{k} {mn}–{mx}' for k, (_, mn, mx) in REGIONS.items()))

# Контуры регионов (долгота, широта); всё, что не попало ни в один, — Европа. Проверка идёт по порядку.
REGION_SHAPES = {
    'desert': [
        # Сахара (ниже прибрежной полосы)
        [(-30, 15), (-30, 30.5), (-1, 31.6), (3, 32.6), (8, 32.6), (10.3, 31.3), (15, 31.2), (19, 30.1),
         (20.5, 31.2), (24, 31.4), (29, 30.6), (30.4, 29.8), (32.4, 30.4), (34.2, 31.2), (34.9, 29.5), (35, 15)],
        # Сирийская и Аравийская пустыни
        [(35, 15), (34.9, 29.5), (35.6, 30.6), (36.3, 31.6), (37.2, 32.6), (38.5, 34.0), (40.3, 34.9),
         (42.0, 34.1), (43.6, 32.4), (46.0, 30.6), (48.2, 29.6), (48.2, 15)],
    ],
    'mena': [
        [(-30, 15), (-30, 36), (-5.6, 35.95), (-2, 36.0), (0, 36.3), (3, 37.0), (8, 37.3), (10, 37.6),
         (11.5, 37.2), (12, 36.0), (13, 34.5), (28.4, 34.5), (28.4, 36.3), (27.5, 36.6),
         (26.9, 37.8), (26.25, 38.25), (26.25, 38.6), (26.55, 39.5), (26.2, 39.9), (26.6, 40.35),
         (27.5, 40.45), (29.0, 40.95), (29.1, 41.25), (39.7, 43.5), (42.5, 42.8), (45, 42.2), (47.5, 41.4),
         (49.6, 40.5), (51, 37), (53, 37.2), (61, 35), (61, 15)],
    ],
    'sparse': [
        [(-80, 58), (-80, 89), (-10, 89), (-10, 72), (-28, 68), (-40, 63), (-45, 58)],  # Гренландия
        [(32, 64.6), (32, 80), (58.5, 80), (58.5, 64.6)],           # Кольский п-ов, тундра Архангельской обл., Коми
        [(58.5, 89), (58.5, 67), (59, 62), (59.5, 57), (58.5, 51.5), (51.5, 51), (51, 47), (53, 45),
         (52.5, 41.5), (53, 37.2), (61, 35), (120, 35), (120, 89)],
    ],
}


# ---------------------------------------------------------------- проекция и окно из build_1939.py
def load_projection():
    """Берёт из build_1939.py только присваивания констант проекции/окна и функцию proj."""
    src = open(os.path.join(HERE, 'build_1939.py'), encoding='utf-8').read()
    want = {'LON0', 'LAT0', 'R', 'VX', 'VY', 'VW', 'VH', 'proj', 'unproj'}
    nodes = []
    for n in ast.parse(src).body:
        if isinstance(n, ast.FunctionDef) and n.name in want:
            nodes.append(n)
        elif isinstance(n, ast.Assign):
            names = {e.id for t in n.targets for e in ast.walk(t) if isinstance(e, ast.Name)}
            if names & want:
                nodes.append(n)
    ns = {'math': math, 'np': np}
    exec(compile(ast.Module(nodes, []), 'build_1939.py', 'exec'), ns)
    missing = want - ns.keys()
    if missing:
        sys.exit(f'В build_1939.py не найдено: {", ".join(sorted(missing))}')
    return ns


PJ = load_projection()
proj = PJ['proj']
VX, VY, VW, VH = PJ['VX'], PJ['VY'], PJ['VW'], PJ['VH']
VIEW = box(VX, VY, VX + VW, VY + VH)


def project(g):
    return shapely.transform(g, lambda a: np.array([proj(x, y) for x, y in a]))


def polys_of(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    return [p for p in getattr(g, 'geoms', []) for p in polys_of(p)]


# ---------------------------------------------------------------- 1) данные
# Natural Earth 10m admin-1: объекты, чей охват пересекает CLIP_LL (tools/sources/ne_admin1.geojson.gz)
cols = ['adm1_code', 'name', 'name_ru', 'name_en', 'adm0_a3', 'admin']
gdf = gpd.GeoDataFrame.from_features(read_source('ne_admin1.geojson.gz'), columns=[*cols, 'geometry'], crs='EPSG:4326')
print('Natural Earth: провинций в грубом окне', len(gdf))

# ---------------------------------------------------------------- 2) проекция и обрезка по окну
recs = []
for row in gdf.itertuples():
    g = shapely.make_valid(row.geometry).intersection(CLIP_LL)
    if g.is_empty:
        continue
    g = shapely.make_valid(project(g)).intersection(VIEW)
    g = unary_union(polys_of(g))
    if g.is_empty or g.area <= 0:
        continue
    recs.append({'key': row.adm1_code, 'name': row.name_ru or row.name_en or row.name,
                 'name_en': row.name_en or row.name, 'country': row.adm0_a3,
                 'country_name': row.admin, 'geom': g})
print('В окне view после обрезки:', len(recs))

# ---------------------------------------------------------------- 2а) озёра
LAKES = []
for f in read_source('ne_lakes.geojson.gz'):
    pr = f['properties']
    if (pr.get('featurecla') not in LAKE_KINDS and pr.get('name') not in LAKE_NATURAL) or not f['geometry']:
        continue
    g = shapely.make_valid(shapely.geometry.shape(f['geometry'])).intersection(CLIP_LL)
    if g.is_empty:
        continue
    g = shapely.make_valid(project(g)).intersection(VIEW)
    if g.area * KM_PER_UNIT ** 2 >= LAKE_MIN_KM2:
        LAKES.append((pr.get('name_ru') or pr.get('name') or '?', g))
LAKES.sort(key=lambda t: -t[1].area)
if LAKES:
    lake_u = unary_union([g for _, g in LAKES])
    from shapely.strtree import STRtree
    lake_tree = STRtree([r['geom'] for r in recs])
    for i in lake_tree.query(lake_u, predicate='intersects'):
        recs[i]['geom'] = unary_union(polys_of(shapely.make_valid(recs[i]['geom'].difference(lake_u))))
    recs = [r for r in recs if not r['geom'].is_empty and r['geom'].area > 0]
    print(f'Озёр вырезано: {len(LAKES)} (от {LAKE_MIN_KM2} км²): ' +
          ', '.join(f'{n} {g.area * KM_PER_UNIT ** 2:,.0f}'.replace(',', ' ') for n, g in LAKES[:12]) + '…')

# ---------------------------------------------------------------- 3) упрощение как покрытие
geoms = np.array([r['geom'] for r in recs], dtype=object)
bad = shapely.coverage_invalid_edges(geoms)
n_bad = int(np.sum(~shapely.is_empty(bad)))
if n_bad:
    print(f'Внимание: у {n_bad} провинций рёбра не совпадают с соседями (исходные данные)')
simp = shapely.coverage_simplify(geoms, SIMPLIFY, simplify_boundary=True)
for r, g in zip(recs, simp):
    r['geom'] = unary_union(polys_of(shapely.make_valid(g)))
recs = [r for r in recs if not r['geom'].is_empty]
for r in recs:
    r['orig'] = r['geom'].area


# ---------------------------------------------------------------- 4) осколки и мелкие провинции
def shared(a, b):
    """Длина общей границы (с небольшим допуском на неточность координат)."""
    return a.boundary.intersection(b.buffer(0.05)).length


def best_target(part, cands):
    """Сосед с самой длинной общей границей, иначе ближайший."""
    if not cands:
        return None
    near = [c for c in cands if part.distance(c['geom']) < 0.05]
    if near:
        return max(near, key=lambda c: shared(part, c['geom']))
    return min(cands, key=lambda c: part.distance(c['geom']))


by_country = {}
for r in recs:
    by_country.setdefault(r['country'], []).append(r)

moved_parts = merged_provs = 0
# 4а) отдельные мелкие части (острова, осколки обрезки) — к ближайшей провинции той же страны
for r in recs:
    parts = sorted(polys_of(r['geom']), key=lambda p: -p.area)
    if len(parts) < 2:
        continue
    keep = [parts[0]]
    for p in parts[1:]:
        if p.area >= MIN_AREA:
            keep.append(p)
            continue
        rest = unary_union([q for q in parts if q is not p])
        cands = [{'geom': rest, 'self': True}] + [c for c in by_country[r['country']] if c is not r]
        t = best_target(p, cands)
        if t.get('self'):
            keep.append(p)
        else:
            t.setdefault('extra', []).append(p)
            moved_parts += 1
    r['geom'] = unary_union(keep)
for r in recs:
    if r.get('extra'):
        r['geom'] = unary_union([r['geom'], *r.pop('extra')])

# 4б) целые провинции меньше порога — к соседу той же страны (от меньших к большим)
alive = list(recs)
while True:
    small = [r for r in alive if r['geom'].area < MIN_AREA]
    small.sort(key=lambda r: r['geom'].area)
    done = False
    for r in small:
        same = [c for c in alive if c is not r and c['country'] == r['country']]
        t = best_target(r['geom'], same)
        if t is None:
            if r['geom'].area >= MIN_COUNTRY:
                continue  # страна целиком мельче порога (Мальта, Андорра…) — оставляем
            t = best_target(r['geom'], [c for c in alive if c is not r])
        t['geom'] = unary_union([t['geom'], r['geom']])
        if r['orig'] > t['orig'] and r['country'] == t['country']:
            # имя и ключ остаются у исходно более крупной части (Гернси, а не Сарк)
            for k in ('key', 'name', 'name_en', 'orig'):
                t[k], r[k] = r[k], t[k]
        t.setdefault('merged', []).extend([r['key'], *r.get('merged', [])])
        alive.remove(r)
        merged_provs += 1
        done = True
        break
    if not done:
        break
recs = alive
print(f'Приклеено осколков: {moved_parts}, поглощено мелких провинций: {merged_provs}')

# ---------------------------------------------------------------- нумерация, центры
for r in recs:
    main = max(polys_of(r['geom']), key=lambda p: p.area)
    c = main.centroid
    r['_sort'] = (round((c.y - VY) / 40), c.x)  # полосами сверху вниз, внутри полосы слева направо
recs.sort(key=lambda r: r['_sort'])
for i, r in enumerate(recs):
    r['id'] = i + 1
    main = max(polys_of(r['geom']), key=lambda p: p.area)
    lab = polylabel(main, 0.5)
    r['lx'], r['ly'] = round(lab.x, 1), round(lab.y, 1)
    r['area'] = round(r['geom'].area, 2)

ok = shapely.coverage_is_valid(np.array([r['geom'] for r in recs], dtype=object))
print('Покрытие без щелей и наложений:', 'да' if ok else 'НЕТ')
areas = np.array([r['area'] for r in recs])
print(f'Провинций: {len(recs)}')
print(f'Площадь, ед.²: мин {areas.min():.2f}, медиана {np.median(areas):.2f}, макс {areas.max():.2f}')
print(f'Площадь, км²:  мин {areas.min() * 40.6:.0f}, медиана {np.median(areas) * 40.6:.0f}, '
      f'макс {areas.max() * 40.6:.0f}')

# ---------------------------------------------------------------- 5) geojson
os.makedirs(OUT, exist_ok=True)
feats = []
for r in recs:
    g = shapely.set_precision(r['geom'], 0.01)
    feats.append({'type': 'Feature',
                  'properties': {'id': r['id'], 'key': r['key'], 'name': r['name'], 'name_en': r['name_en'],
                                 'country': r['country'], 'country_name': r['country_name'],
                                 'area': r['area'], 'lx': r['lx'], 'ly': r['ly'],
                                 'merged': r.get('merged', [])},
                  'geometry': mapping(g)})
with open(os.path.join(OUT, 'provinces_raw.geojson'), 'w', encoding='utf-8') as fh:
    json.dump({'type': 'FeatureCollection',
               'projection': {'note': 'координаты в единицах карты игры, y вниз; см. proj() в build_1939.py',
                              'view': [VX, VY, VW, VH]},
               'features': feats}, fh, ensure_ascii=False, separators=(',', ':'))

# ---------------------------------------------------------------- 5) отладочная картинка
S = 3  # пикселей на единицу карты
img = Image.new('RGB', (VW * S, VH * S), (28, 52, 72))
dr = ImageDraw.Draw(img)
rng = np.random.default_rng(1)
tx = lambda x, y: ((x - VX) * S, (y - VY) * S)
for r in recs:
    colr = tuple(int(v) for v in rng.integers(110, 245, 3))
    for poly in polys_of(r['geom']):
        dr.polygon([tx(*p) for p in poly.exterior.coords], fill=colr)
        for h in poly.interiors:
            dr.polygon([tx(*p) for p in h.coords], fill=(28, 52, 72))
for r in recs:
    for poly in polys_of(r['geom']):
        for ring in [poly.exterior, *poly.interiors]:
            dr.line([tx(*p) for p in ring.coords], fill=(0, 0, 0), width=1)
try:
    font = ImageFont.load_default(size=11)
except TypeError:
    font = ImageFont.load_default()
for r in recs:
    x, y = tx(r['lx'], r['ly'])
    dr.text((x, y), str(r['id']), fill=(0, 0, 0), font=font, anchor='mm',
            stroke_width=2, stroke_fill=(255, 255, 255))
img.save(os.path.join(OUT, 'debug_raw.png'), optimize=True)
print('Сохранено: tools/out/provinces_raw.geojson, tools/out/debug_raw.png')


# ================================================================ ШАГ 2–3: исторические границы и баланс
print('\n=== Шаг 2–3: исторические границы и баланс ===')
import heapq, re
from shapely.geometry import Polygon, MultiPoint
from shapely.strtree import STRtree

ROOT = os.path.dirname(HERE)
unproj = PJ['unproj']

# Страны (теги) во всех годах: название и цвет для отладочных картинок.
# Правило: владелец — тот, кто фактически правит территорией. Колонии и протектораты (Алжир, Тунис,
# Марокко, Ливия) — у метрополии; мандаты Лиги Наций и Египет — отдельные страны.
TAGS = {
    'GER': ('Германия', '#7d8471'), 'FRA': ('Франция', '#4a7fd0'), 'ENG': ('Великобритания', '#c9444f'),
    'IRE': ('Ирландия', '#5fb565'), 'SPA': ('Испания', '#e0b93a'), 'POR': ('Португалия', '#2f8f66'),
    'ITA': ('Италия', '#3fa36f'), 'SWI': ('Швейцария', '#d96b6b'), 'SLO': ('Словакия', '#6d9fd8'),
    'POL': ('Польша', '#e07c9b'), 'DAN': ('Данциг', '#b9a6dc'), 'LIT': ('Литва', '#cf9a35'),
    'LAT': ('Латвия', '#a8573f'), 'EST': ('Эстония', '#4579ad'), 'FIN': ('Финляндия', '#dfe6ee'),
    'SWE': ('Швеция', '#5a91d6'), 'NOR': ('Норвегия', '#b85a4f'), 'DEN': ('Дания', '#d07f60'),
    'ICE': ('Исландия', '#86b0d8'), 'HOL': ('Нидерланды', '#e8953f'), 'BEL': ('Бельгия', '#d9b556'),
    'LUX': ('Люксембург', '#93c0e2'), 'HUN': ('Венгрия', '#9cb86e'), 'ROM': ('Румыния', '#dcc85e'),
    'YUG': ('Югославия', '#7385c2'), 'BUL': ('Болгария', '#80b380'), 'GRE': ('Греция', '#74b8e0'),
    'TUR': ('Турция', '#c07d60'), 'SOV': ('СССР', '#ad4040'), 'AUT': ('Австрия', '#e9e2c4'),
    'CZE': ('Чехословакия', '#5f87b8'), 'ALB': ('Албания', '#b0485a'), 'AND': ('Андорра', '#c9a0d0'),
    'AUH': ('Австро-Венгрия', '#e2d6a6'), 'RUS': ('Российская империя', '#5e8a4f'),
    'OTT': ('Османская империя', '#8fbf8a'), 'SER': ('Сербия', '#a05a6a'), 'MNT': ('Черногория', '#c27f8f'),
    'EGY': ('Египет', '#d8c38a'), 'SYR': ('Сирия и Ливан (мандат Франции)', '#7fa3d8'),
    'PAL': ('Палестина (мандат Британии)', '#e08a8a'), 'TRJ': ('Трансиордания', '#d9a0a0'),
    'IRQ': ('Ирак', '#8fb0a0'), 'PER': ('Персия / Иран', '#b9c97a'), 'SAU': ('Саудовская Аравия', '#a3a35f'),
    'NEJ': ('Неджд', '#a3a35f'), 'KUW': ('Кувейт', '#c0a0c0'), 'AFG': ('Афганистан', '#a08a6a'),
    'XIN': ('Синьцзян', '#c8a878'), 'ETH': ('Эфиопия', '#6aa060'), 'SUD': ('Судан', '#b09060'),
}

# Названия стран в historical-basemaps → теги. Общая таблица и отличия по годам.
HB_TAGS = {
    'France': 'FRA', 'Spain': 'SPA', 'Portugal': 'POR', 'Belgium': 'BEL', 'Netherlands': 'HOL',
    'Luxembourg': 'LUX', 'Switzerland': 'SWI', 'Denmark': 'DEN', 'Norway': 'NOR', 'Sweden': 'SWE',
    'Greece': 'GRE', 'Bulgaria': 'BUL', 'Romania': 'ROM', 'Albania': 'ALB', 'Andorra': 'AND',
    'United Kingdom of Great Britain and Ireland': 'ENG', 'United Kingdom': 'ENG', 'Malta': 'ENG',
    'British Protectorate': 'ENG', 'British Raj': 'ENG', 'India': 'ENG', 'Ireland': 'IRE',
    'Kingdom of Italy': 'ITA', 'Italy': 'ITA', 'Libya': 'ITA',
    'Algeria': 'FRA', 'Algeria (France)': 'FRA', 'Tunisia': 'FRA', 'Morocco': 'FRA', 'Morocco (France)': 'FRA',
    'French West Africa': 'FRA', 'French Equatorial Africa': 'FRA',
    'Spanish Morocco': 'SPA', 'Rio De Oro': 'SPA', 'Spanish Sahara': 'SPA',
    'Egypt': 'EGY', 'Anglo-Egyptian Sudan': 'SUD', 'Sudan': 'SUD',
    'Persia': 'PER', 'Iran': 'PER', 'Afghanistan': 'AFG', 'Kuwait': 'KUW', 'Xinjiang': 'XIN',
    'Arabia (Nejd)': 'NEJ', 'Saudi Arabia': 'SAU', 'Hejaz': 'SAU', 'Hail': 'SAU', "Emirate of Bin Shal'an": 'SAU',
    'Syria (France)': 'SYR', 'Israel': 'PAL', 'Mandatory Palestine (GB)': 'TRJ', 'Mesopotamia (GB)': 'IRQ',
    'German Empire': 'GER', 'Germany': 'GER', 'Austro-Hungarian Empire': 'AUH', 'Russian Empire': 'RUS',
    'Grand Duchy of Finland': 'RUS', 'Ottoman Empire': 'OTT', 'Serbia': 'SER', 'Montenegro': 'MNT',
    'Turkey': 'TUR', 'USSR': 'SOV', 'Poland': 'POL', 'Czechoslovakia': 'CZE', 'Hungary': 'HUN',
    'Yugoslavia': 'YUG', 'Finland': 'FIN', 'Estonia': 'EST', 'Latvia': 'LAT', 'Lithuania': 'LIT',
}
HB_TAGS_YEAR = {
    1914: {'Georgia': 'RUS', 'Armenia': 'RUS', 'Azerbaijan': 'RUS',  # в world_1914 выделены отдельно
           'Iceland': 'DEN'},                                         # Исландия — владение Дании до 1918
    1938: {'Armenia': 'SOV', 'Iceland': 'ICE'},
}


# ---------------------------------------------------------------- источники территорий для правок
def to_map(g_ll):
    """Геометрия в градусах → единицы карты, обрезанная по окну."""
    g = shapely.make_valid(g_ll).intersection(CLIP_LL)
    if g.is_empty:
        return Polygon()
    g = shapely.make_valid(project(g)).intersection(VIEW)
    return unary_union(polys_of(g))


def M(*countries, names=()):
    """Современная территория по Natural Earth: страны целиком и/или провинции по name_en."""
    return unary_union([r['geom'] for r in recs if r['country'] in countries or r['name_en'] in names])


def LL(*pts):
    return to_map(Polygon(pts))


_hb_cache = {}


def hb_features(year):
    """Объекты historical-basemaps world_<year> (1930 — локальный data_dl/world_1930.geojson)."""
    if year in _hb_cache:
        return _hb_cache[year]
    if year == 1930:
        feats = json.load(open(os.path.join(ROOT, 'data_dl', 'world_1930.geojson'), encoding='utf-8'))['features']
    else:   # tools/sources/hb_world_<year>.geojson.gz — объекты в окне карты
        feats = read_source(f'hb_world_{year}.geojson.gz')
    out = []
    for f in feats:
        if not f['geometry']:
            continue
        g = to_map(shapely.geometry.shape(f['geometry']))
        if not g.is_empty:
            out.append((f['properties'].get('NAME'), g))
    _hb_cache[year] = out
    return out


def H(year, name):
    return unary_union([g for n, g in hb_features(year) if n == name])


def load_1939_geoms():
    """Контуры стран 1939 года из build_1939.py (код до раздела «проекция»), в градусах."""
    src = open(os.path.join(HERE, 'build_1939.py'), encoding='utf-8').read()
    mark = '# ---------------------------------------------------------------- проекция'
    if mark not in src or "SRC = 'data_dl/world_1930.geojson'" not in src:
        sys.exit('build_1939.py изменился: не найден раздел «проекция» или SRC')
    head = src.split(mark)[0].replace("SRC = 'data_dl/world_1930.geojson'",
                                      'SRC = ' + repr(os.path.join(ROOT, 'data_dl', 'world_1930.geojson')))
    ns = {}
    exec(compile(head, 'build_1939.py', 'exec'), ns)
    return ns['geoms']


G39_LL = load_1939_geoms()
G39 = {k: to_map(g) for k, g in G39_LL.items()}
MEMEL = LL((20.9, 55.3), (21.0, 56.0), (21.6, 56.0), (22.0, 55.6), (22.15, 55.07), (21.3, 55.2))  # как в build_1939.py
HATAY = M(names=('Hatay',))
DODECANESE = M(names=('South Aegean',)).intersection(LL((26.5, 35.3), (28.6, 35.3), (28.6, 37.6), (26.5, 37.6)))

# ---------------------------------------------------------------- ручные правки границ
# Каждая правка: (год события, комментарий, действие, страна, территория).
#   'give' — территория отходит стране (у остальных вырезается);
#   'set'  — у страны остаётся ровно эта территория, лишнее отдаётся соседям (заполнение по близости).
EDITS = {
    1914: [  # основа: world_1914
        (1913, 'Южная Добруджа у Румынии (Бухарестский мир 1913) = современные Добрич и Силистра; '
               'в world_1914 она болгарская', 'give', 'ROM', M(names=('Dobrich', 'Silistra'))),
        (1914, 'Нормандские острова — владение британской короны', 'give', 'ENG', M('JEY', 'GGY')),
        (1914, 'Мальта — британская колония', 'give', 'ENG', M('MLT')),
        (1768, 'Корсика — французская; в world_1914 итальянская', 'give', 'FRA',
         M(names=('Haute-Corse', 'Corse-du-Sud'))),
        (1814, 'Фарерские острова — владение Дании; в world_1914 британские', 'give', 'DEN', M('FRO')),
        (1881, 'Граница Персии с Россией и Турцией (1828–1913) = современная граница Ирана',
         'give', 'PER', M('IRN')),
        (1913, 'Крит в составе Греции (Лондонский мир 1913); в world_1914 без имени',
         'give', 'GRE', M(names=('Crete',))),
        (1912, 'Додеканес занят Италией (итало-турецкая война 1912); в world_1914 без имени',
         'give', 'ITA', DODECANESE),
        (1913, 'Лесбос, Хиос, Самос — у Греции (1912–1913); в world_1914 османские',
         'give', 'GRE', M(names=('North Aegean',))),
        (1878, 'Закавказье, Карсская и Батумская области — у России (Берлинский конгресс 1878); '
               'в world_1914 Карс османский', 'give', 'RUS',
         M('ARM', 'GEO', 'AZE', names=('Kars', 'Ardahan', 'Artvin', 'Iğdır'))),
        (1809, 'Аландские острова — часть Великого княжества Финляндского', 'give', 'RUS', M('ALD')),
        (1278, 'Андорра — независимое княжество; в world_1914 французская', 'give', 'AND', M('AND')),
        (1914, 'Сирия, Ливан, Палестина, Месопотамия — османские; в world_1914 часть Сирийской пустыни у Неджда',
         'give', 'OTT', M('SYR', 'LBN', 'ISR', 'PSE', 'IRQ')),
        (1906, 'Синай у Египта (граница 1906 г. = современная)', 'give', 'EGY', M('EGY')),
    ],
    1936: [  # основа: world_1938, изменения 1936–1938 откатываются
        (1923, 'Турция в границах Лозаннского мира и договоров 1921–1926 (= современные, без Хатая); '
               'в world_1938 восток Анатолии подписан как Armenia и Syria', 'set', 'TUR', M('TUR').difference(HATAY)),
        (1921, 'Армянская ССР в составе СССР (Карсский договор 1921), граница = современная',
         'give', 'SOV', M('ARM')),
        (1921, 'Граница Ирана с СССР и Турцией = современная; в world_1938 северо-запад Ирана подписан как Armenia',
         'give', 'PER', M('IRN')),
        (1923, 'Греция в границах 1923 г. (= современные, без Додеканеса); в world_1938 острова у Анатолии турецкие',
         'give', 'GRE', M('GRC').difference(DODECANESE)),
        (1923, 'Додеканес — у Италии (Лозаннский мир 1923)', 'give', 'ITA', DODECANESE),
        (1921, 'Аландские острова — у Финляндии (решение Лиги Наций 1921); в world_1938 шведские',
         'give', 'FIN', M('ALD')),
        (1922, 'Египет независим, Синай египетский (граница 1906 г. = современная)', 'give', 'EGY', M('EGY')),
        (1899, 'Кувейт — британский протекторат, граница = современная', 'give', 'KUW', M('KWT')),
        (1936, 'Нормандские острова — владение британской короны', 'give', 'ENG', M('JEY', 'GGY')),
        (1936, 'Мальта — британская колония', 'give', 'ENG', M('MLT')),
        (1936, 'Фарерские острова — владение Дании (британская оккупация только с 1940); в world_1938 британские',
         'give', 'DEN', M('FRO')),
        (1918, 'Исландия — отдельное королевство в унии с Данией (1918); в world_1938 подписана как Denmark',
         'give', 'ICE', M('ISL')),
        (1920, 'Вольный город Данциг (1920–1939); в world_1938 его нет, контур как в build_1939.py',
         'give', 'DAN', G39['DAN']),
        (1920, 'Восточная Пруссия в границах 1920–1939 гг. (контур из world_1930); в world_1938 её юг — '
               'Варминско-Мазурское воеводство — ошибочно польский', 'give', 'GER',
         M(names=('Warmian-Masurian Voivodeship',)).intersection(H(1930, 'East Prussia'))),
        (1938, 'Аншлюс (март 1938) откатываем: Австрия независима, граница = современная',
         'give', 'AUT', M('AUT')),
        (1938, 'Мюнхенское соглашение и Первый Венский арбитраж (осень 1938) откатываем: Чехословакия целая — '
               'с Судетами, югом Словакии и Подкарпатской Русью (= современные Чехия, Словакия, Закарпатье)',
         'give', 'CZE', M('CZE', 'SVK', names=('Zakarpattia',))),
        (1939, 'Мемельский край у Литвы (отошёл Германии в марте 1939), контур как в build_1939.py',
         'give', 'LIT', MEMEL.intersection(H(1930, 'Lithuania'))),
        (1939, 'Хатай в составе Сирии (французский мандат); Республика Хатай 1938, передан Турции в июне 1939',
         'give', 'SYR', HATAY),
        (1936, 'Эфиопия независима (Италия заняла Аддис-Абебу в мае 1936); лежит вне окна карты',
         'give', 'ETH', H(1930, 'Ethiopia')),
    ],
    1939: [  # основа: 1936 + переходы TRANSFERS_1939 по контурам build_1939.py
        (1939, 'Хатай передан Турции (июнь 1939)', 'give', 'TUR', HATAY),
    ],
}

# 1939: границы, не менявшиеся с 1936, берутся из слоя 1936 (иначе разные оцифровки одной и той же
# линии дают ложные ячейки). Из build_1939.py берутся только территории, сменившие владельца в 1938–1939:
# (год, событие, было в 1936, стало в 1939). Тонкие полоски вдоль старых границ потом убирает привязка.
TRANSFERS_1939 = [
    (1938, 'Аншлюс Австрии (март 1938)', 'AUT', 'GER'),
    (1938, 'Судеты (октябрь 1938), протекторат Богемии и Моравии (март 1939)', 'CZE', 'GER'),
    (1939, 'Словацкая республика (март 1939)', 'CZE', 'SLO'),
    (1938, 'Первый Венский арбитраж (ноябрь 1938), Карпатская Украина (март 1939)', 'CZE', 'HUN'),
    (1938, 'Заользье (Тешин) — Польше (октябрь 1938)', 'CZE', 'POL'),
    (1939, 'Мемельский край — Германии (март 1939)', 'LIT', 'GER'),
    (1939, 'Италия оккупирует Албанию (апрель 1939)', 'ALB', 'ITA'),
]

LAND = shapely.coverage_union_all(np.array([r['geom'] for r in recs], dtype=object))


def hb_layer(year):
    """Страны года из historical-basemaps: {тег: геометрия}, без наложений."""
    tagmap = {**HB_TAGS, **HB_TAGS_YEAR.get(year, {})}
    parts = {}
    for name, g in hb_features(year):
        if name is None:
            continue  # безымянные клочки заполнятся соседями
        tag = tagmap.get(name)
        if tag is None:
            tag = re.sub(r'[^A-Z]', '', name.upper())[:3] or 'UNK'
            print(f'  [{year}] нет тега для «{name}», беру {tag}')
        parts.setdefault(tag, []).append(g)
    return {t: unary_union(v) for t, v in sorted(parts.items())}


def disjoint(layer):
    taken, out = Polygon(), {}
    for t, g in layer.items():
        g = g.difference(taken)
        if not g.is_empty:
            out[t] = g
            taken = taken.union(g)
    return out


def apply_edits(layer, year):
    for ev, note, op, tag, area in EDITS.get(year, []):
        if area.is_empty or area.intersection(LAND).area < 0.01:
            print(f'  [{year}] правка {ev} «{note[:50]}…» — территория вне карты, пропущена')
            continue
        for t in list(layer):
            if t != tag:
                layer[t] = layer[t].difference(area)
        layer[tag] = area if op == 'set' else unary_union([layer.get(tag, Polygon()), area])
    return {t: g for t, g in layer.items() if not g.is_empty}


def fill_layer(layer):
    """Покрывает всю сушу: клочки суши без страны (неточные берега источника) — ближайшей стране."""
    layer = {t: shapely.make_valid(g).intersection(LAND) for t, g in layer.items()}
    layer = {t: unary_union(polys_of(g)) for t, g in layer.items()}
    layer = {t: g for t, g in layer.items() if not g.is_empty}
    gaps = LAND.difference(unary_union(list(layer.values())))
    if gaps.area < 1e-3:
        return layer
    pts, lab = [], []
    tags = list(layer)
    for i, t in enumerate(tags):
        b = shapely.segmentize(layer[t].simplify(0.2).boundary, 1.0)
        c = shapely.get_coordinates(b)
        pts.append(c)
        lab.append(np.full(len(c), i))
    pts, lab = np.vstack(pts), np.concatenate(lab)
    _, first = np.unique(np.round(pts, 2), axis=0, return_index=True)
    pts, lab = pts[first], lab[first]
    vor = shapely.voronoi_polygons(MultiPoint(pts), extend_to=VIEW.buffer(100), ordered=True)
    cells = np.array(vor.geoms, dtype=object)
    out = {}
    for i, t in enumerate(tags):
        own = cells[lab == i]
        extra = unary_union(list(own)).intersection(gaps) if len(own) else Polygon()
        out[t] = unary_union(polys_of(unary_union([layer[t], extra])))
    return out


print('Границы по годам…')
LAYERS = {}
l14 = disjoint(hb_layer(1914))
LAYERS[1914] = fill_layer(apply_edits(l14, 1914))
l36 = disjoint(hb_layer(1938))
HB38 = dict(l36)   # world_1938 до отката событий 1936–38: в нём есть Судеты и Первый Венский арбитраж
LAYERS[1936] = fill_layer(apply_edits(l36, 1936))
# 1939: слой 1936 + территории, сменившие владельца по build_1939.py (только переходы из TRANSFERS_1939)
b39 = fill_layer(disjoint(G39))
l39 = dict(LAYERS[1936])
for ev, note, a, b in TRANSFERS_1939:
    area = l39.get(a, Polygon()).intersection(b39.get(b, Polygon()))
    area = unary_union(polys_of(area))
    if area.area < 0.01:
        print(f'  [1939] переход {a}→{b} ({note}) — пусто')
        continue
    l39[a] = l39[a].difference(area)
    l39[b] = unary_union([l39.get(b, Polygon()), area])
# страны, исчезнувшие к 1939, не должны остаться клочками вдоль старых границ: остаток — соседям
for gone in sorted({a for _, _, a, _ in TRANSFERS_1939} - set(G39)):
    if gone in l39:
        print(f'  [1939] остаток {gone}: {l39[gone].area:.1f} ед.² отдан соседям')
        del l39[gone]
LAYERS[1939] = fill_layer(apply_edits({t: g for t, g in l39.items() if not g.is_empty}, 1939))
for y in HIST_YEARS:
    print(f'  {y}: стран на карте {len(LAYERS[y])}')


# ---------------------------------------------------------------- дополнительные исторические линии
# Обязательные границы провинций для событий 1938–1941, которых нет среди HIST_YEARS: по ним сценарий
# с такими границами можно собрать в редакторе. Сценариев на эти годы нет. Каждая линия — зона
# (территория, перешедшая к другому владельцу); провинция целиком внутри зоны или целиком вне её.
# Зона строится из уже существующих линий (слои лет, Natural Earth), а новые отрезки — по точкам (долгота,
# широта) там, где линии нет ни в одном источнике. Территорию владельца зона не повторяет: в зону входят
# только грани, которые в 1936 г. (после привязки к современным границам) принадлежат её владельцу. Точки — по описаниям договоров, точность ≈ 5–10 км.
#   (код, год, владелец 1936 года, название, источник, территория). Грань входит в зону, только если
#   в 1936 г. принадлежит этому владельцу (после привязки к современным границам).
def _lay(y, t):
    return LAYERS[y].get(t, Polygon())


def _open(g, w=0.4):
    """Убирает полоски уже 2·w (≈5 км) — шум между оцифровками разных источников."""
    return unary_union(polys_of(g.buffer(-w).buffer(w)))


_ZAK = M(names=('Zakarpattia',))
# Раздел Польши, линия 28.09.1939 (договор о дружбе и границе): Писса — Нарев — Буг — Сан; советская сторона
_PL_LINE = [(23.50, 54.30), (23.20, 54.05), (22.80, 54.00), (22.45, 54.00), (21.78, 53.55), (21.82, 53.40),
            (21.88, 53.22), (21.70, 53.08), (21.80, 52.95), (21.95, 52.78), (22.05, 52.66), (22.40, 52.60),
            (22.90, 52.42), (23.20, 52.25), (23.62, 52.10), (23.65, 51.60), (23.95, 51.25), (24.08, 50.85),
            (24.20, 50.55), (24.25, 50.40), (23.85, 50.33), (23.40, 50.22), (23.00, 50.10), (22.81, 49.95),
            (22.77, 49.80), (22.55, 49.78), (22.25, 49.80), (22.20, 49.57), (22.33, 49.47), (22.45, 49.35),
            (22.65, 49.10), (22.75, 48.95)]
_PL_SOV = LL(*_PL_LINE, (22.75, 47.0), (40.0, 47.0), (40.0, 57.0), (23.5, 57.0))
# Второй Венский арбитраж (30.08.1940): линия от Салонты южнее Клужа и Тыргу-Муреша к северу от Брашова
_TR_LINE = [(21.40, 46.62), (21.95, 46.70), (22.35, 46.78), (22.75, 46.70), (23.20, 46.65), (23.65, 46.70),
            (24.00, 46.55), (24.40, 46.40), (24.75, 46.33), (25.10, 46.18), (25.40, 45.95), (25.65, 45.75),
            (26.00, 45.70), (26.50, 45.65)]
_TR_N = LL(*_TR_LINE, (30.0, 45.65), (30.0, 49.0), (21.0, 49.0), (21.0, 46.62))
# Демаркационная линия Виши (22.06.1940): от Испании у Сен-Жан-Пье-де-Пора через Ангулем, Вьерзон, Мулен,
# Шалон-сюр-Сон до Швейцарии у Женевы; свободная зона — к юго-востоку (с Корсикой)
_VICHY_LINE = [(-1.25, 43.15), (-1.00, 43.50), (-0.55, 43.90), (-0.20, 44.45), (0.10, 44.90), (0.15, 45.40),
               (0.55, 45.90), (0.65, 46.30), (0.90, 46.65), (1.30, 46.95), (1.80, 47.20), (2.10, 47.25),
               (2.50, 47.00), (3.00, 46.80), (3.35, 46.55), (4.00, 46.60), (4.85, 46.75), (5.40, 46.85),
               (5.60, 46.60), (5.90, 46.35), (6.00, 46.20)]
_VICHY = LL(*_VICHY_LINE, (6.3, 46.5), (7.5, 46.5), (10.0, 43.0), (10.0, 41.0), (-2.0, 41.0))
_YU_ALB_MK = ('Struga', 'Vevčani', 'Debar', 'Centar Župa', 'Mavrovo and Rostuša', 'Gostivar', 'Vrapčište',
              'Tetovo', 'Tearce', 'Jegunovce', 'Bogovinje', 'Želino', 'Brvenica', 'Kičevo', 'Zajas', 'Oslomej',
              'Vraneštica', 'Plasnica', 'Drugovo', 'Debarca')
_KOS_GER = ('Leposavić', 'Zvečan', 'Zubin Potok', 'Kosovska Mitrovica', 'Vučitrn', 'Podujevo/Podujeva')
_SVN = M('SVN')
_SVN_HUN = _SVN.intersection(LL((15.98, 46.68), (16.10, 46.60), (16.25, 46.52), (16.42, 46.46), (16.65, 46.45),
                                (16.70, 46.95), (15.95, 46.95)))
_SVN_ITA = _SVN.intersection(LL((13.95, 46.15), (14.30, 46.13), (14.50, 46.13), (14.65, 46.10), (14.80, 46.03),
                                (15.05, 45.98), (15.30, 45.92), (15.45, 45.83), (15.35, 45.60), (15.00, 45.40),
                                (14.30, 45.40), (13.90, 45.70)))
HIST_LINES = [
    ('SUD', 1938, 'CZE', 'Судетская область и Петржалка — Германии (Мюнхенское соглашение, 30.09.1938; Петржалка — 24.11.1938)',
     'historical-basemaps world_1938 (граница Германии)', _open(HB38.get('GER', Polygon()))),
    ('VIE1', 1938, 'CZE', 'Юг Словакии и Подкарпатской Руси — Венгрии (Первый Венский арбитраж, 2.11.1938)',
     'build_1939.py (Словакия), historical-basemaps world_1938 (Подкарпатье)',
     unary_union([_lay(1939, 'HUN').difference(_ZAK), _open(HB38.get('HUN', Polygon()).intersection(_ZAK))])),
    ('TES', 1938, 'CZE', 'Заользье (Тешинская область) и участки Словакии — Польше (октябрь–ноябрь 1938)', 'build_1939.py',
     _lay(1939, 'POL').intersection(LL((17.5, 48.8), (20.5, 48.8), (20.5, 50.5), (17.5, 50.5)))),
    ('PLSOV', 1939, 'POL', 'Раздел Польши: советская зона (линия 28.09.1939)',
     'по тексту договора о дружбе и границе: Писса, Нарев, Буг, Сан (точки)', _PL_SOV),
    ('VIL', 1939, 'POL', 'Виленский край — Литве (договор 10.10.1939)', 'по описанию договора (точки), Natural Earth',
     M('LTU').difference(LL((25.60, 55.10), (27.0, 55.10), (27.0, 56.5), (25.60, 56.5)))
     .difference(LL((23.0, 53.5), (24.55, 53.5), (24.55, 54.08), (23.0, 54.08)))),
    ('KAR', 1940, 'FIN', 'Карельский перешеек, Выборг, Приладожье, Салла, Рыбачий — СССР (Московский мир, 12.03.1940)',
     'Natural Earth (современная граница России = линия 1940, без Петсамо)',
     M('RUS').difference(LL((26.5, 68.8), (31.7, 68.8), (31.7, 70.6), (26.5, 70.6)))),
    ('BES', 1940, 'ROM', 'Бессарабия — СССР (28.06.1940)', 'Natural Earth (Молдавия и Украина)',
     M('MDA', 'UKR').difference(M(names=('Chernivtsi',)))),
    ('BUK', 1940, 'ROM', 'Северная Буковина и Герца — СССР (28.06.1940)', 'Natural Earth (Черновицкая область)',
     M(names=('Chernivtsi',))),
    ('NTR', 1940, 'ROM', 'Северная Трансильвания — Венгрии (Второй Венский арбитраж, 30.08.1940)',
     'граница Венгрии 1914 (historical-basemaps), линия арбитража по точкам',
     _lay(1914, 'AUH').intersection(_TR_N)),
    ('SDOB', 1940, 'ROM', 'Южная Добруджа — Болгарии (Крайовский договор, 7.09.1940)', 'Natural Earth (граница Болгарии)',
     M('BGR')),
    ('VICHY', 1940, 'FRA', 'Свободная зона Виши (демаркационная линия, 22.06.1940)', 'по описанию линии (точки)',
     _VICHY),
    ('ITZ', 1940, 'FRA', 'Итальянская зона оккупации — Ментона (24.06.1940)', 'по описанию (точки)',
     (LL((7.36, 43.74), (7.53, 43.77), (7.56, 43.86), (7.50, 43.96), (7.40, 43.93), (7.33, 43.80)))),
    ('ALS', 1940, 'FRA', 'Эльзас-Лотарингия — аннексия Германией (1940), граница 1871–1918',
     'граница Германии 1914 (historical-basemaps)', _lay(1914, 'GER')),
    ('NDH', 1941, 'YUG', 'Независимое государство Хорватия (раздел Югославии, 1941)', 'Natural Earth (Хорватия, Босния, Срем)',
     M('HRV', 'BIH', names=('Srem',))),
    ('DALM', 1941, 'YUG', 'Губернаторство Далмация и Сушак, Крк, Раб — Италии (1941)', 'по описанию (точки)',
     M('HRV').intersection(unary_union([
         LL((14.60, 44.60), (15.25, 44.35), (15.55, 44.25), (15.95, 43.95), (16.15, 43.68), (16.35, 43.60),
            (16.55, 43.55), (16.55, 43.35), (16.20, 43.30), (15.50, 43.60), (14.70, 44.20), (14.40, 44.50)),
         LL((14.40, 45.38), (14.62, 45.34), (14.85, 45.15), (14.85, 44.68), (14.45, 44.70), (14.35, 45.00),
            (14.25, 45.20))]))),
    ('SLOG', 1941, 'YUG', 'Верхняя Крайна и Нижняя Штирия — Германии (1941)', 'по описанию (точки), Natural Earth',
     _SVN.difference(_SVN_HUN).difference(_SVN_ITA)),
    ('SLOI', 1941, 'YUG', 'Люблянская провинция — Италии (1941)', 'по описанию (точки)', _SVN_ITA),
    ('PREK', 1941, 'YUG', 'Прекмурье — Венгрии (1941)', 'по течению Муры (точки)', _SVN_HUN),
    ('MEDJ', 1941, 'YUG', 'Меджимурье — Венгрии (1941)', 'Natural Earth (Меджимурская жупания)',
     M(names=('Međimurje',))),
    ('BACK', 1941, 'YUG', 'Бачка — Венгрии (1941)', 'Natural Earth (округа Бачки)',
     M(names=('North Bačka', 'West Bačka', 'South Bačka'))),
    ('BARA', 1941, 'YUG', 'Баранья — Венгрии (1941)', 'к северу от Дравы (точки)',
     M(names=('Osijek-Baranja',)).intersection(
         LL((18.40, 45.75), (18.55, 45.70), (18.70, 45.58), (18.90, 45.57), (18.95, 45.95), (18.30, 45.95)))),
    ('MNE', 1941, 'YUG', 'Черногория — итальянское губернаторство (1941)', 'Natural Earth (Черногория)',
     M('MNE')),
    ('KOSA', 1941, 'YUG', 'Косово и запад Македонии — Албании (1941)', 'Natural Earth (общины Косова и Македонии)',
     (unary_union([M('KOS').difference(M(names=_KOS_GER)), M(names=_YU_ALB_MK)]))),
    ('MKBG', 1941, 'YUG', 'Вардарская Македония, Пирот, Пчиня — Болгарии (1941)', 'Natural Earth (общины, округа)',
     (unary_union([M('MKD').difference(M(names=_YU_ALB_MK)), M(names=('Pirot', 'Pčinja'))]))),
]

HIST_LINES = [(c, y, b, n, src, unary_union(polys_of(shapely.make_valid(g).intersection(LAND))))
              for c, y, b, n, src, g in HIST_LINES]
for c, y, b, n, src, g in HIST_LINES:
    if g.area < 0.5:
        sys.exit(f'Историческая линия {c} ({n}) пуста — проверьте построение')

# ---------------------------------------------------------------- разрезка провинций по границам всех лет
print('Режу провинции по историческим границам…')
GRID = 0.01
lines = [shapely.set_precision(r['geom'], GRID).boundary for r in recs]
for y in HIST_YEARS:
    lines += [shapely.set_precision(g, GRID).boundary for g in LAYERS[y].values()]
ZONES = {c: shapely.set_precision(g, GRID) for c, _, _, _, _, g in HIST_LINES}
ZONE_BASE = {c: b for c, _, b, _, _, _ in HIST_LINES}
lines += [g.boundary for g in ZONES.values()]
noded = unary_union(lines)
faces = np.array([f for f in shapely.get_parts(shapely.polygonize([noded])) if f.area > 1e-6], dtype=object)
rp = shapely.point_on_surface(faces)
prov_tree = STRtree([r['geom'] for r in recs])
fi, pi = prov_tree.query(rp, predicate='within')
face_prov = np.full(len(faces), -1)
face_prov[fi] = pi
keep = face_prov >= 0
faces, rp, face_prov = faces[keep], rp[keep], face_prov[keep]
face_area = shapely.area(faces)
face_own = {}
for y in HIST_YEARS:
    tags = list(LAYERS[y])
    tree = STRtree([LAYERS[y][t] for t in tags])
    own = np.full(len(faces), -1)
    a, b = tree.query(rp, predicate='within')
    own[a] = b
    miss = np.where(own < 0)[0]
    if len(miss):
        own[miss] = tree.query_nearest(rp[miss], all_matches=False)[1]
    face_own[y] = np.array(tags, dtype=object)[own]
print(f'  граней: {len(faces)} (суша покрыта на {face_area.sum() / LAND.area * 100:.2f}%)')

# Привязка к современным границам: если исторический владелец занимает в современной провинции
# крошечную долю (неточная граница в источнике), эта доля отходит основному владельцу провинции.
SNAP_SHARE = 0.10
SNAP_KEEP_TAG = 300    # страны меньше этого (ед.²) — Данциг, Люксембург, Андорра — не привязываются никогда


def region_of(x, y):
    lon, lat = unproj(np.array([x]), np.array([y]))
    for code, shapes in REGION_SHAPES.items():
        for sh in shapes:
            if Polygon(sh).contains(shapely.Point(float(lon[0]), float(lat[0]))):
                return code
    return 'europe'


def sizes(region, country, x, y):
    """(MIN_AREA, MAX_AREA) провинции: по таблице DENSITY для стран Европы, иначе по региону."""
    if region == 'europe':
        if country == 'ITA':
            lat = float(unproj(np.array([x]), np.array([y]))[1][0])
            if lat >= ITA_N_LAT:
                return DENSITY['ITA_N']
        if country in DENSITY:
            return DENSITY[country]
    return REGIONS[region][1:]


snapped = 0
tag_total = {y: {} for y in HIST_YEARS}
for y in HIST_YEARS:
    for t, a in zip(face_own[y], face_area):
        tag_total[y][t] = tag_total[y].get(t, 0) + a
by_prov = {}
for i, p in enumerate(face_prov):
    by_prov.setdefault(p, []).append(i)
for p, idx in by_prov.items():
    c = recs[p]['geom'].centroid
    mn = sizes(region_of(c.x, c.y), recs[p]['country'], c.x, c.y)[0]
    for y in HIST_YEARS:
        share = {}
        for i in idx:
            share[face_own[y][i]] = share.get(face_own[y][i], 0) + face_area[i]
        tot = sum(share.values())
        main = max(share, key=share.get)
        for t, a in share.items():
            if t != main and a < SNAP_SHARE * tot and a < mn / 4 and tag_total[y][t] >= SNAP_KEEP_TAG:
                for i in idx:
                    if face_own[y][i] == t:
                        face_own[y][i] = main
                snapped += 1
print(f'  мелких отклонений исторических границ привязано к современным: {snapped}')

# Щели между источниками: исторические границы (historical-basemaps) и современные (Natural Earth) оцифрованы
# по-разному, и после разреза вдоль общей линии остаются тонкие полоски чужого владельца (Ирак/Трансиордания
# в современной Саудовской Аравии, клочки у Ужгорода). Полоска — связный кусок современной провинции с одним
# владельцем года, который не главный владелец этой провинции, при средней ширине 2·S/P меньше SLIVER_KM.
# Она отходит соседу (другому владельцу) с самой длинной общей границей. Список — tools/out/border_slivers.txt.
SLIVER_KM = 8             # полоска уже этого (км) — щель между источниками
# Шире (до SLIVER_WIDE_KM) — только там, где граница 1914–1939 совпадает с современной и любая полоса — ошибка
# источника: (владелец по источнику, современная страна). Шире 8 км бывают и настоящие участки, сменившие
# владельца (Мемель, Пила, Дзялдово, Заользье, юг Словакии), поэтому общий порог узкий.
SLIVER_WIDE_KM = 15
SLIVER_WIDE = {('IRQ', 'SAU'),   # граница Ирака и Неджда — Укайрский протокол 1922 г.
               ('SYR', 'JOR')}   # граница Сирии и Трансиордании — соглашение 1931 г.
SLIVER_MIN_KM2 = 10       # меньше — шум оцифровки, его уже поглотила привязка выше
SLIVER_MAX_KM2 = 20000    # крупнее — это уже не щель
SLIVER_LOG = []
_fb = shapely.boundary(faces)
_ft = STRtree(faces)
_a, _b = _ft.query(faces, predicate='intersects')
_m = _a < _b
_a, _b = _a[_m], _b[_m]
_L = shapely.length(shapely.intersection(_fb[_a], _fb[_b]))
face_adj = [dict() for _ in faces]
for x, z, l in zip(_a, _b, _L):
    if l > 1e-6:
        face_adj[x][z] = l
        face_adj[z][x] = l
for y in HIST_YEARS:
    o = face_own[y]
    main_of = {}
    for p, idx in by_prov.items():
        share = {}
        for i in idx:
            share[o[i]] = share.get(o[i], 0) + face_area[i]
        main_of[p] = max(share, key=share.get)
    seen = np.zeros(len(faces), bool)
    comps = []
    for i0 in range(len(faces)):
        if seen[i0] or o[i0] == main_of[face_prov[i0]] or tag_total[y][o[i0]] < SNAP_KEEP_TAG:
            continue
        comp, st = [], [i0]
        seen[i0] = True
        while st:
            i = st.pop()
            comp.append(i)
            for j in face_adj[i]:
                if not seen[j] and face_prov[j] == face_prov[i0] and o[j] == o[i0]:
                    seen[j] = True
                    st.append(j)
        comps.append(comp)
    for comp in comps:
        t = o[comp[0]]
        g = unary_union(list(faces[comp]))
        a_km = g.area * KM_PER_UNIT ** 2
        w_km = 2 * g.area / g.length * KM_PER_UNIT if g.length else 0
        lim = SLIVER_WIDE_KM if (t, recs[face_prov[comp[0]]]['country']) in SLIVER_WIDE else SLIVER_KM
        if not (SLIVER_MIN_KM2 <= a_km <= SLIVER_MAX_KM2 and w_km < lim):
            continue
        cs = set(comp)
        nb = {}
        for i in comp:
            for j, l in face_adj[i].items():
                if j not in cs and o[j] != t:
                    nb[o[j]] = nb.get(o[j], 0) + l
        if not nb:
            continue
        to = max(nb, key=nb.get)
        for i in comp:
            o[i] = to
        c = g.representative_point()
        lon, lat = unproj(np.array([c.x]), np.array([c.y]))
        SLIVER_LOG.append((y, t, to, recs[face_prov[comp[0]]]['key'], a_km, w_km, float(lon[0]), float(lat[0])))
    print(f'  {y}: тонких полосок между источниками отдано соседям: {sum(1 for r in SLIVER_LOG if r[0] == y)}')
os.makedirs(OUT, exist_ok=True)
with open(os.path.join(OUT, 'border_slivers.txt'), 'w', encoding='utf-8') as fh:
    fh.write(f'Тонкие полоски между источниками: кусок современной провинции не у её главного владельца, средняя ширина '
             f'< {SLIVER_KM} км (для {sorted(SLIVER_WIDE)} — < {SLIVER_WIDE_KM} км), площадь {SLIVER_MIN_KM2}–{SLIVER_MAX_KM2} км². Отданы соседу с самой длинной общей границей.\n')
    fh.write('год\tбыло\tстало\tпровинция NE\tплощадь, км²\tср. ширина, км\tдолгота\tширота\n')
    for y, t, to, k, a, w, lo, la in SLIVER_LOG:
        fh.write(f'{y}\t{t}\t{to}\t{k}\t{a:.0f}\t{w:.1f}\t{lo:.2f}\t{la:.2f}\n')

# зоны дополнительных линий: у каждой грани — набор зон, в которые она входит (только грани владельца
# зоны в 1936 г.: полоска, отошедшая при привязке соседу, в зону не входит)
face_zone = [[] for _ in faces]
_zt = STRtree(faces)
for c, g in ZONES.items():
    for i in _zt.query(g, predicate='intersects'):
        if face_own[1936][i] == ZONE_BASE[c] and g.contains(rp[i]):
            face_zone[i].append(c)
face_zone = [tuple(z) for z in face_zone]
# Узкие полосы зон: связный кусок с одним владельцем 1936 г. и одним набором зон, средней ширины 2·S/P
# меньше ZONE_SLIVER_KM, получает набор зон соседа того же владельца с самой длинной общей границей.
# Так убираются щели между линией зоны и границей владельца, взятыми из разных источников (Судеты по
# world_1938 у границы Чехословакии по Natural Earth). Список — tools/out/zone_slivers.txt.
ZONE_SLIVER_KM = 4
ZONE_LOG = []
for _it in range(4):
    seen, changed = np.zeros(len(faces), bool), 0
    for s0 in range(len(faces)):
        if seen[s0]:
            continue
        key = (face_own[1936][s0], face_zone[s0])
        comp, todo = [s0], [s0]
        seen[s0] = True
        while todo:
            x = todo.pop()
            for n in face_adj[x]:
                if not seen[n] and (face_own[1936][n], face_zone[n]) == key:
                    seen[n] = True
                    comp.append(n)
                    todo.append(n)
        cs = set(comp)
        nb = {}
        for x in comp:
            for n, l in face_adj[x].items():
                if n not in cs and face_own[1936][n] == key[0]:
                    nb[face_zone[n]] = nb.get(face_zone[n], 0) + l
        if not nb:
            continue
        g = shapely.coverage_union_all(faces[comp])
        a_km, w_km = g.area * KM_PER_UNIT ** 2, 2 * g.area / max(g.length, 1e-9) * KM_PER_UNIT
        if w_km >= ZONE_SLIVER_KM:
            continue
        to = max(nb, key=nb.get)
        for x in comp:
            face_zone[x] = to
        changed += 1
        c = g.representative_point()
        lon, lat = unproj(np.array([c.x]), np.array([c.y]))
        ZONE_LOG.append((key[0], '+'.join(key[1]) or '—', '+'.join(to) or '—', a_km, w_km, float(lon[0]), float(lat[0])))
    if not changed:
        break
with open(os.path.join(OUT, 'zone_slivers.txt'), 'w', encoding='utf-8') as fh:
    fh.write(f'Узкие полосы зон (ширина < {ZONE_SLIVER_KM} км): владелец 1936, было, стало, км², ширина км, долгота, широта\n')
    for r in ZONE_LOG:
        fh.write('\t'.join(map(str, r[:3])) + f'\t{r[3]:.0f}\t{r[4]:.1f}\t{r[5]:.2f}\t{r[6]:.2f}\n')
print(f'  узких полос зон исправлено: {len(ZONE_LOG)}')

# ---------------------------------------------------------------- ячейки и граф соседства
cell_of_face = [tuple(face_own[y][i] for y in HIST_YEARS) for i in range(len(faces))]
unit_key = {}
U = []  # единицы: кусок современной провинции с одной ячейкой
face_unit = np.zeros(len(faces), int)
for i in range(len(faces)):
    k = (face_prov[i], cell_of_face[i], face_zone[i])
    if k not in unit_key:
        unit_key[k] = len(U)
        r = recs[face_prov[i]]
        U.append({'cell': cell_of_face[i], 'zone': face_zone[i], 'faces': [], 'area': 0.0, 'cx': 0.0, 'cy': 0.0,
                  'countries': {}, 'names': {}, 'keys': set()})
    u = U[unit_key[k]]
    face_unit[i] = unit_key[k]
    r = recs[face_prov[i]]
    a = face_area[i]
    c = faces[i].centroid
    u['faces'].append(i)
    u['area'] += a
    u['cx'] += c.x * a
    u['cy'] += c.y * a
    u['countries'][r['country']] = u['countries'].get(r['country'], 0) + a
    u['names'][(r['key'], r['name'])] = u['names'].get((r['key'], r['name']), 0) + a
    u['keys'].add(r['key'])

bnd = shapely.boundary(faces)
ftree = STRtree(faces)
a, b = ftree.query(faces, predicate='intersects')
m = a < b
a, b = a[m], b[m]
m = face_unit[a] != face_unit[b]
a, b = a[m], b[m]
L = shapely.length(shapely.intersection(bnd[a], bnd[b]))
adj = [dict() for _ in U]
for x, y, l in zip(face_unit[a], face_unit[b], L):
    if l > 1e-6:
        adj[x][y] = adj[x].get(y, 0) + l
        adj[y][x] = adj[y].get(x, 0) + l


def u_country(u):
    return max(u['countries'], key=u['countries'].get)


def u_region(u):
    return region_of(u['cx'] / u['area'], u['cy'] / u['area'])


def u_sizes(u):
    return sizes(u['region'], u_country(u), u['cx'] / u['area'], u['cy'] / u['area'])


def same_cell(a, b):
    """Одна ячейка: те же владельцы во все годы и те же зоны дополнительных линий."""
    return a['cell'] == b['cell'] and a.get('zone', ()) == b.get('zone', ())


# Кусок зоны крупнее этого не приклеивается через линию как осколок (Ментона), мельче — шум оцифровки
ZONE_KEEP = 3.0   # ед.² (≈120 км²)
for u in U:
    u['region'] = u_region(u)
    u['mn'], u['mx'] = u_sizes(u)
print(f'  кусков (провинция × ячейка): {len(U)}, разных ячеек: {len({u["cell"] for u in U})}')

# ---------------------------------------------------------------- слияние мелкого
alive = [True] * len(U)
slivers, small_kept = [], []


def merge(src, dst):
    s, d = U[src], U[dst]
    for k in ('area', 'cx', 'cy'):
        d[k] += s[k]
    for k in ('countries', 'names'):
        for kk, v in s[k].items():
            d[k][kk] = d[k].get(kk, 0) + v
    d['faces'] += s['faces']
    d['keys'] |= s['keys']
    d['region'] = u_region(d)
    d['mn'], d['mx'] = u_sizes(d)
    for n, l in adj[src].items():
        if n == dst:
            continue
        adj[dst][n] = adj[dst].get(n, 0) + l
        adj[n][dst] = adj[n].get(dst, 0) + l
        del adj[n][src]
    adj[dst].pop(src, None)
    adj[src] = {}
    alive[src] = False


carriers = {}  # (год, страна) → сколько живых кусков ею владеют; последний кусок страны не приклеивается
for u in U:
    for k in zip(HIST_YEARS, u['cell']):
        carriers[k] = carriers.get(k, 0) + 1
heap = [(u['area'], i) for i, u in enumerate(U)]
heapq.heapify(heap)
while heap:
    ar, i = heapq.heappop(heap)
    if not alive[i] or ar != U[i]['area']:
        continue
    u = U[i]
    mn, mx = u['mn'], u['mx']
    if ar >= mn:
        continue
    same = [n for n in adj[i] if same_cell(U[n], u)]
    glue = [n for n in adj[i] if set(U[n]['cell']) & set(u['cell'])
            and (U[n]['zone'] == u['zone'] or ar < ZONE_KEEP)]
    if same:
        cc = u_country(u)
        t = max(same, key=lambda n: (u_country(U[n]) == cc, U[n]['area'] + ar <= U[n]['mx'], adj[i][n]))
    elif ar < mn / 4 and all(carriers[k] > 1 for k in zip(HIST_YEARS, u['cell'])) and glue:
        # осколок: к соседу с самой длинной границей среди тех, с кем есть общий владелец хотя бы в один год
        # (кусок, чужой соседям во все годы, — это отдельная территория вроде Андорры, его не трогаем)
        t = max(glue, key=adj[i].get)
        c = shapely.Point(u['cx'] / ar, u['cy'] / ar)
        lon, lat = unproj(np.array([c.x]), np.array([c.y]))
        slivers.append({'area': ar, 'cell': u['cell'], 'into': U[t]['cell'], 'lon': float(lon[0]),
                        'lat': float(lat[0]), 'name': max(u['names'], key=u['names'].get)[1],
                        'into_name': max(U[t]['names'], key=U[t]['names'].get)[1]})
    else:
        small_kept.append(i)
        continue
    for k in zip(HIST_YEARS, u['cell']):
        carriers[k] -= 1
    merge(i, t)
    heapq.heappush(heap, (U[t]['area'], t))

units = [i for i in range(len(U)) if alive[i]]
print(f'  после слияния: {len(units)}, осколков приклеено: {len(slivers)}, '
      f'мелких без соседа своей ячейки оставлено: {sum(alive[i] for i in set(small_kept))}')


# ---------------------------------------------------------------- деление крупного
def kmeans(pts, k, rng, iters=40):
    cen = [pts[rng.integers(len(pts))]]
    for _ in range(1, k):  # k-means++
        d = np.min(((pts[:, None, :] - np.array(cen)[None]) ** 2).sum(-1), axis=1)
        cen.append(pts[rng.choice(len(pts), p=d / d.sum())])
    cen = np.array(cen)
    for _ in range(iters):
        lab = np.argmin(((pts[:, None, :] - cen[None]) ** 2).sum(-1), axis=1)
        new = np.array([pts[lab == j].mean(0) if np.any(lab == j) else cen[j] for j in range(k)])
        if np.allclose(new, cen, atol=1e-3):
            break
        cen = new
    return cen


def split_equal(geom, k, seed, min_part):
    """Делит геометрию на k частей примерно равной площади: k-means по точкам внутри + Вороной.
    Части меньше min_part (клочки у изрезанного берега) отдаются соседней части."""
    x0, y0, x1, y1 = geom.bounds
    step = math.sqrt(geom.area / (k * 150))
    xs, ys = np.meshgrid(np.arange(x0 + step / 2, x1, step), np.arange(y0 + step / 2, y1, step))
    xs, ys = xs.ravel(), ys.ravel()
    inside = shapely.contains_xy(geom, xs, ys)
    pts = np.column_stack([xs[inside], ys[inside]])
    if len(pts) < k * 5:
        return [geom]
    cen = kmeans(pts, k, np.random.default_rng(seed))
    vor = shapely.voronoi_polygons(MultiPoint(cen), extend_to=geom.envelope.buffer(10), ordered=True)
    pieces = [geom.intersection(c) for c in vor.geoms]
    # оторванные кусочки (не острова исходной провинции) — соседней части с самой длинной общей границей
    parts = [sorted(polys_of(p), key=lambda q: -q.area) for p in pieces]
    main = [ps[0] if ps else Polygon() for ps in parts]
    extra = [ps[1:] for ps in parts]
    res = [[m] for m in main]
    for j, qs in enumerate(extra):
        for q in qs:
            ln = [q.boundary.intersection(main[o]).length if o != j else -1 for o in range(len(main))]
            o = int(np.argmax(ln))
            if ln[o] <= 0:
                o = min(range(len(main)), key=lambda z: q.distance(main[z]))
            res[o].append(q)
    res = [unary_union(r) for r in res if r and not unary_union(r).is_empty]
    while len(res) > 1:
        j = min(range(len(res)), key=lambda z: res[z].area)
        if res[j].area >= min_part:
            break
        q = res.pop(j)
        ln = [q.boundary.intersection(o).length for o in res]
        o = int(np.argmax(ln)) if max(ln) > 0 else min(range(len(res)), key=lambda z: q.distance(res[z]))
        res[o] = unary_union([res[o], q])
    return res


def split_to_max(geom, mn, mx, seed):
    """Делит, пока все части не станут не больше MAX_AREA (k-means не даёт точно равных частей)."""
    todo, done = [geom], []
    while todo:
        g = todo.pop()
        if g.area <= mx * 1.05:
            done.append(g)
            continue
        parts = split_equal(g, max(2, math.ceil(g.area / mx)), seed + len(done) + len(todo), mn / 2)
        if len(parts) < 2:
            done.append(g)
            continue
        todo += parts
    return done


DIRS = ['восток', 'северо-восток', 'север', 'северо-запад', 'запад', 'юго-запад', 'юг', 'юго-восток']

final = []
n_split = 0
for i in units:
    u = U[i]
    geom = shapely.coverage_union_all(faces[u['faces']])
    geom = unary_union(polys_of(shapely.make_valid(geom)))
    name_key, name = max(u['names'], key=u['names'].get)
    base = {'cell': u['cell'], 'zone': u['zone'], 'country': u_country(u), 'key': name_key, 'name': name,
            'rname': name, 'region': u['region'], 'keys': sorted(u['keys']), 'mn': u['mn'], 'mx': u['mx']}
    mx = u['mx']
    if geom.area > mx:
        parts = split_to_max(geom, u['mn'], mx, seed=i)
        k = len(parts)
        n_split += 1
        c0 = geom.centroid
        for j, p in enumerate(parts):
            c = p.centroid
            dx, dy = c.x - c0.x, -(c.y - c0.y)
            if math.hypot(dx, dy) < 0.25 * math.sqrt(geom.area / k):
                suf = 'центр'
            else:
                suf = DIRS[int(((math.degrees(math.atan2(dy, dx)) + 22.5) % 360) // 45)]
            final.append({**base, 'geom': p, 'name': f'{name} — {suf}', 'key': f'{name_key}#{j + 1}'})
    else:
        final.append({**base, 'geom': geom})
# ---------------------------------------------------------------- острова
# Крупные острова из списка KEEP_ISLANDS — всегда отдельные провинции: если остров — не главный кусок
# провинции (Борнхольм у Зеландии, Эланд у Кальмара), он вырезается в свою.
# Остальные мелкие острова (провинция без сухопутных соседей и меньше MIN_AREA региона) приклеиваются
# к ближайшей провинции той же ячейки не дальше ISLAND_MAX_DIST; дальше — остаются отдельными (Фареры).
KEEP_ISLANDS = {  # код: (название, долгота, широта)
    'MLT': ('Мальта', 14.45, 35.90), 'COR': ('Корсика', 9.1, 42.15), 'SAR': ('Сардиния', 9.0, 40.0),
    'SIC': ('Сицилия', 14.1, 37.5), 'CRE': ('Крит', 24.9, 35.25), 'CYP': ('Кипр', 33.2, 35.05),
    'RHO': ('Родос', 28.0, 36.2), 'MAJ': ('Майорка', 2.95, 39.6), 'GOT': ('Готланд', 18.5, 57.45),
    'OLA': ('Эланд', 16.6, 56.7), 'BOR': ('Борнхольм', 14.9, 55.12), 'ICE': ('Исландия', -18.5, 64.9),
}
ISLAND_MAX_DIST = 60.0   # ед. карты (≈380 км)


def island_cluster(seed):
    """Все полигоны (провинция, номер части), связанные касанием с полигоном seed."""
    parts = [(i, j, p) for i, f in enumerate(final) for j, p in enumerate(polys_of(f['geom']))]
    tree = STRtree([p for _, _, p in parts])
    todo, seen = [seed], {seed}
    while todo:
        k = todo.pop()
        for n in tree.query(parts[k][2].buffer(0.01), predicate='intersects'):
            if n not in seen:
                seen.add(n)
                todo.append(n)
    return parts, seen


n_carved = n_glued = 0
keep_ids = set()   # id(f) провинций, лежащих на сохраняемых островах
for code, (iname, lo, la) in KEEP_ISLANDS.items():
    pt = shapely.Point(*proj(lo, la))
    parts = [(i, j, p) for i, f in enumerate(final) for j, p in enumerate(polys_of(f['geom']))]
    k0 = min(range(len(parts)), key=lambda k: parts[k][2].distance(pt))
    if parts[k0][2].distance(pt) > 3:
        print(f'  [острова] {iname}: не найден')
        continue
    parts, cl = island_cluster(k0)
    in_cl = {}
    for k in cl:
        in_cl.setdefault(parts[k][0], []).append(parts[k][2])
    # провинция «на острове», если её самый крупный кусок на нём (прочие её кусочки — соседние островки)
    whole = [i for i in in_cl if any(p.equals(max(polys_of(final[i]['geom']), key=lambda q: q.area))
                                     for p in in_cl[i])]
    for i, ps in list(in_cl.items()):
        if i in whole:
            continue
        # провинция с куском острова и землёй вне острова: остров — в свою провинцию
        f = final[i]
        isl = unary_union(ps)
        f['geom'] = unary_union([p for p in polys_of(f['geom']) if not any(p.equals(q) for q in ps)])
        same = [w for w in whole if same_cell(final[w], f)]
        if same:
            t = max(same, key=lambda w: final[w]['geom'].boundary.intersection(isl.buffer(0.05)).length)
            final[t]['geom'] = unary_union([final[t]['geom'], isl])
        else:
            final.append({**f, 'geom': isl, 'name': iname, 'key': f"{f['key']}@{code}"})
            whole.append(len(final) - 1)
        n_carved += 1
        print(f'  [острова] {iname} вырезан из «{f["name"]}»')
    # мелкие провинции внутри острова (Меллиха на Мальте) — к соседу на том же острове той же ячейки
    while True:
        small = [w for w in whole if final[w]['geom'].area < final[w]['mn']
                 and any(o != w and same_cell(final[o], final[w]) for o in whole)]
        if not small:
            break
        w = min(small, key=lambda w: final[w]['geom'].area)
        o = min((o for o in whole if o != w and same_cell(final[o], final[w])),
                key=lambda o: final[o]['geom'].distance(final[w]['geom']))
        final[o]['geom'] = unary_union([final[o]['geom'], final[w]['geom']])
        final[w]['geom'] = Polygon()
        whole.remove(w)
    if len(whole) == 1:
        final[whole[0]]['name'] = iname
    for w in whole:
        keep_ids.add(id(final[w]))
final = [f for f in final if not f['geom'].is_empty]

# мелкие острова — к ближайшей провинции той же ячейки (от меньших к большим)
while True:
    fg_ = np.array([f['geom'] for f in final], dtype=object)
    tree = STRtree(fg_)
    a_, b_ = tree.query(shapely.buffer(fg_, 0.01), predicate='intersects')
    has_nb = np.zeros(len(final), bool)
    has_nb[a_[a_ != b_]] = True
    cand = [i for i, f in enumerate(final) if not has_nb[i] and id(f) not in keep_ids
            and f['geom'].area < f['mn'] and not f.get('_lonely')]
    if not cand:
        break
    i = min(cand, key=lambda i: final[i]['geom'].area)
    f = final[i]
    same = [j for j, g in enumerate(final) if j != i and same_cell(g, f)]
    d = [final[j]['geom'].distance(f['geom']) for j in same]
    if not same or min(d) > ISLAND_MAX_DIST:
        f['_lonely'] = True
        print(f'  [острова] «{f["name"]}» ({f["geom"].area:.1f} ед.²) — своей ячейки поблизости нет, остаётся')
        continue
    t = final[same[int(np.argmin(d))]]
    t['geom'] = unary_union([t['geom'], f['geom']])
    t['keys'] = sorted(set(t['keys']) | set(f['keys']))
    if f['geom'].area > t['geom'].area - f['geom'].area and id(t) not in keep_ids:
        t['name'], t['key'], t['rname'] = f['name'], f['key'], f.get('rname')
    final.pop(i)
    n_glued += 1
print(f'  острова: вырезано из провинций {n_carved}, мелких приклеено {n_glued}, провинций {len(final)}')

# одинаковые названия частей — с номерами
cnt = {}
for f in final:
    cnt[f['name']] = cnt.get(f['name'], 0) + 1
seen = {}
for f in final:
    if cnt[f['name']] > 1:
        seen[f['name']] = seen.get(f['name'], 0) + 1
        f['name'] = f"{f['name']} {seen[f['name']]}"
print(f'  разделено крупных: {n_split}, итого провинций: {len(final)}')

# ---------------------------------------------------------------- нумерация, центры, соседи
# После деления на общей границе у соседа нет новых узлов (точек, где линия деления выходит на контур):
# вставляем их привязкой к вершинам соседей, чтобы покрытие оставалось точным.
fgeo = np.array([f['geom'] for f in final], dtype=object)
a, b = STRtree(fgeo).query(fgeo, predicate='intersects')
nbs = {}
for x, y in zip(a, b):
    if x != y:
        nbs.setdefault(x, []).append(y)
snapped_geoms = []
for j, f in enumerate(final):
    if j in nbs:
        ref = shapely.MultiPoint(np.vstack([shapely.get_coordinates(fgeo[o]) for o in nbs[j]]))
        g = shapely.snap(f['geom'], ref, 1e-6)
        snapped_geoms.append(g if g.is_valid else shapely.make_valid(g))
    else:
        snapped_geoms.append(f['geom'])
for f, g in zip(final, snapped_geoms):
    f['geom'] = unary_union(polys_of(g))
for f in final:
    c = max(polys_of(f['geom']), key=lambda p: p.area).centroid
    f['_sort'] = (round((c.y - VY) / 40), c.x)
final.sort(key=lambda f: f['_sort'])
for i, f in enumerate(final):
    f['id'] = i + 1
sys.path.insert(0, HERE)
import province_names
province_names.dedupe_keys(final)   # ключ провинции уникален: правки названий привязаны к нему, а не к id
for f in final:
    main = max(polys_of(f['geom']), key=lambda p: p.area)
    lab = polylabel(main, 0.3)
    f['lx'], f['ly'] = round(lab.x, 1), round(lab.y, 1)
    f['area'] = round(f['geom'].area, 2)
    for y, t in zip(HIST_YEARS, f['cell']):
        f[f'owner_{y}'] = t
fg = np.array([f['geom'] for f in final], dtype=object)
fb = shapely.boundary(fg)
a, b = STRtree(fg).query(fg, predicate='intersects')
m = a < b
a, b = a[m], b[m]
L = shapely.length(shapely.intersection(fb[a], fb[b]))
for f in final:
    f['nb'] = []
for x, y, l in zip(a, b, L):
    if l > 0.05:
        final[x]['nb'].append(final[y]['id'])
        final[y]['nb'].append(final[x]['id'])
ok = shapely.coverage_is_valid(fg)
print('  покрытие без щелей и наложений:', 'да' if ok else 'НЕТ')

# ---------------------------------------------------------------- статистика
st = ['Статистика провинций (площадь в ед.² карты; 1 ед.² ≈ 40,6 км²)', '']
st.append(f'{"регион":42s} {"MIN":>5s} {"MAX":>5s} {"число":>6s} {"мин":>8s} {"медиана":>8s} {"макс":>8s}')
for code, (title, mn, mx) in REGIONS.items():
    ar = np.array([f['area'] for f in final if f['region'] == code])
    if len(ar):
        st.append(f'{title:42s} {mn:5d} {mx:5d} {len(ar):6d} {ar.min():8.1f} {np.median(ar):8.1f} {ar.max():8.1f}')
ar = np.array([f['area'] for f in final])
st.append(f'{"ВСЕГО":42s} {"":5s} {"":5s} {len(ar):6d} {ar.min():8.1f} {np.median(ar):8.1f} {ar.max():8.1f}')
st.append('')
st.append(f'Осколков приклеено к чужой ячейке: {len(slivers)} (список — tools/out/slivers.txt)')
smalls = [f for f in final if f['area'] < f['mn']]
st.append(f'Провинций меньше MIN_AREA своего региона (нет соседа той же ячейки): {len(smalls)}')
for f in sorted(smalls, key=lambda f: f['area']):
    st.append(f'  {f["id"]:5d} {f["name"][:40]:40s} {f["area"]:7.1f}  ' + '/'.join(f['cell']))
st.append('')
for y in HIST_YEARS:
    owners = {}
    for f in final:
        owners[f[f'owner_{y}']] = owners.get(f[f'owner_{y}'], 0) + 1
    st.append(f'{y}: ' + ', '.join(f'{TAGS.get(t, (t,))[0]} {n}' for t, n in sorted(owners.items(), key=lambda kv: -kv[1])))
print('\n'.join(st))
os.makedirs(OUT, exist_ok=True)
open(os.path.join(OUT, 'stats.txt'), 'w', encoding='utf-8').write('\n'.join(st) + '\n')
with open(os.path.join(OUT, 'slivers.txt'), 'w', encoding='utf-8') as fh:
    fh.write('# Осколки: куски меньше MIN_AREA/4 без соседа своей ячейки, приклеены к соседу с самой длинной границей.\n')
    fh.write('# Здесь историческая граница источника расходится с современной. Ячейка = владельцы ' +
             '/'.join(map(str, HIST_YEARS)) + '.\n')
    fh.write('# площадь  долгота  широта  ячейка → ячейка соседа  (провинция → куда приклеено)\n')
    for s in sorted(slivers, key=lambda s: -s['area']):
        fh.write(f"{s['area']:8.2f} {s['lon']:8.2f} {s['lat']:7.2f}  {'/'.join(s['cell'])} → {'/'.join(s['into'])}"
                 f"  ({s['name']} → {s['into_name']})\n")

# дополнительные исторические линии: проверка, что провинции не пересекают линию, и отчёт
with open(os.path.join(OUT, 'hist_lines.txt'), 'w', encoding='utf-8') as fh:
    fh.write('Дополнительные исторические линии (обязательные границы провинций). Площадь — км²; '
             'провинций — сколько провинций целиком внутри зоны; пересекают — провинции, у которых внутри зоны '
             'и внутри, и снаружи зоны есть кусок не меньше ZONE_KEEP и средней шириной от 2·ZONE_SLIVER_KM (должно быть 0).\n')
    fh.write('код\tгод\tплощадь\tпровинций\tпересекают\tсобытие\tисточник\n')
    bad_total = 0
    for c, y, b, n, src, g in HIST_LINES:
        inside = [x for x in final if c in x['zone']]
        cand = [x for x in final if x['geom'].intersects(g)]
        # кусок зоны меньше ZONE_KEEP мог приклеиться через линию как шум оцифровки — это не пересечение
        bad = []
        for x in cand:
            if x['owner_1936'] != b:
                continue
            minor = min(x['geom'].intersection(g), x['geom'].difference(g), key=lambda q: q.area)
            # узкая полоса (её отдали соседу намеренно, см. zone_slivers.txt) — не пересечение
            wide = [p for p in polys_of(minor) if p.area >= ZONE_KEEP
                    and 2 * p.area / p.length * KM_PER_UNIT >= 2 * ZONE_SLIVER_KM]
            if wide:
                bad.append(x)
        bad_total += len(bad)
        fh.write(f'{c}\t{y}\t{sum(x["area"] for x in inside) * KM_PER_UNIT ** 2:.0f}\t{len(inside)}\t{len(bad)}\t{n}\t{src}\n')
        for x in bad:
            fh.write(f'\t\t\t\t\t  пересекает: {x["id"]} {x["name"]}\n')
print(f'  дополнительных исторических линий: {len(HIST_LINES)}, провинций поперёк линий: {bad_total} '
      f'(отчёт — hist_lines.txt)')

# ---------------------------------------------------------------- geojson
feats = []
for f in final:
    g = f['geom']
    feats.append({'type': 'Feature',
                  'properties': {'id': f['id'], 'key': f['key'], 'name': f['name'], 'country': f['country'],
                                 'region': f['region'], 'area': f['area'], 'lx': f['lx'], 'ly': f['ly'],
                                 **{f'owner_{y}': f[f'owner_{y}'] for y in HIST_YEARS},
                                 'nb': sorted(f['nb']), 'admin1': f['keys'], 'zones': list(f['zone'])},
                  'geometry': mapping(g)})
with open(os.path.join(OUT, 'provinces_balanced.geojson'), 'w', encoding='utf-8') as fh:
    json.dump({'type': 'FeatureCollection',
               'projection': {'note': 'координаты в единицах карты игры, y вниз; см. proj() в build_1939.py',
                              'view': [VX, VY, VW, VH]},
               'years': HIST_YEARS,
               'countries': {t: {'name': n, 'color': c} for t, (n, c) in TAGS.items()},
               'features': feats}, fh, ensure_ascii=False, separators=(',', ':'))

# ---------------------------------------------------------------- шаг 4–5: экспорт в игру
# game/map_data.js (прежний формат MAP_DATA + edges и scenarios) и game/provinces.png.
# Пишется только при обычной сборке (без --out) или в папку --game.
GAME = ARGS.game or (None if ARGS.out else os.path.join(ROOT, 'game'))
IDS = 3                      # пикселей служебной карты на единицу карты
SCEN_DATES = {1936: ('Европа 1936', '1 января 1936'), 1939: ('Европа 1939', '1 сентября 1939')}
# База государств игры — game/data/countries.json (правится руками, см. README). Сценарии ссылаются на страны
# по tag; база целиком кладётся и в map_data.js (MAP_DATA.countries), чтобы игра работала и без веб-сервера.
COUNTRIES_JSON = os.path.join(ROOT, 'game', 'data', 'countries.json')


def load_countries():
    base = json.load(open(COUNTRIES_JSON, encoding='utf-8'))
    tags = [c['tag'] for c in base]
    dup = {t for t in tags if tags.count(t) > 1}
    if dup:
        sys.exit(f'В {COUNTRIES_JSON} повторяются теги: {", ".join(sorted(dup))}')
    return base


# Типы зависимости — game/data/subject_types.json ([{id, name}], дополняется руками); копия в MAP_DATA.subjectTypes.
SUBJECT_TYPES_JSON = os.path.join(ROOT, 'game', 'data', 'subject_types.json')
# Зависимые государства сценариев: tag → (tag сюзерена, id типа зависимости). Только страны, которые есть на карте.
_SUBJ_COMMON = {
    'IRE': ('ENG', 'dominion'),      # Ирландия — доминион Британского содружества (формально до 1949)
    'SYR': ('FRA', 'mandate'),       # Сирия и Ливан — мандат Франции (Лига Наций)
    'PAL': ('ENG', 'mandate'),       # Палестина — мандат Великобритании
    'TRJ': ('ENG', 'mandate'),       # Трансиордания — мандат Великобритании
    'KUW': ('ENG', 'protectorate'),  # Кувейт — британский протекторат (1899–1961)
    'ALG': ('FRA', 'governorate'),   # Французский Алжир — генерал-губернаторство
    'TUN': ('FRA', 'protectorate'),  # бейлик Тунис — протекторат Франции
    'MOR': ('FRA', 'protectorate'),  # султанат Марокко — протекторат Франции
    'SMO': ('SPA', 'protectorate'),  # Испанское Марокко — протекторат Испании
    'LBA': ('ITA', 'colony'),        # Итальянская Ливия
    'DOD': ('ITA', 'possession'),    # Итальянские острова Эгейского моря (Додеканес)
    'CYP': ('ENG', 'colony'),        # Кипр — колония короны (с 1925)
    'MAL': ('ENG', 'colony'),        # Мальта — колония
    'GRN': ('DEN', 'possession'),    # Гренландия — владение Дании
    'FAR': ('DEN', 'possession'),    # Фарерские острова — владение Дании
}
SUBJECTS = {
    1936: dict(_SUBJ_COMMON),
    1939: {**_SUBJ_COMMON,
           'SLO': ('GER', 'puppet'),        # Словацкое государство — марионетка Германии с марта 1939
           'BMP': ('GER', 'protectorate'),  # Протекторат Богемии и Моравии (с 16 марта 1939)
           'ALB': ('ITA', 'union')},        # Албания — в личной унии с Италией (с апреля 1939)
}
# Владения как отдельные страны сценария: (владелец по границам, современная страна ISO3) → tag зависимой страны.
# Границы и население считаются по владельцу (owner_<год>); в сценарий провинция попадает уже к зависимой стране.
_COLONIES_COMMON = {
    ('FRA', 'DZA'): 'ALG', ('FRA', 'TUN'): 'TUN', ('FRA', 'MAR'): 'MOR', ('SPA', 'MAR'): 'SMO',
    ('ITA', 'LBY'): 'LBA', ('ITA', 'GRC'): 'DOD', ('ENG', 'CYP'): 'CYP', ('ENG', 'MLT'): 'MAL',
    ('IRQ', 'JOR'): 'TRJ',   # в исходных границах Трансиордания отнесена к Ираку
    ('DEN', 'GRL'): 'GRN', ('DEN', 'FRO'): 'FAR',
}
COLONIES = {
    1936: dict(_COLONIES_COMMON),
    1939: {**_COLONIES_COMMON, ('GER', 'CZE'): 'BMP', ('ITA', 'ALB'): 'ALB'},
}


def load_subject_types():
    types = json.load(open(SUBJECT_TYPES_JSON, encoding='utf-8'))
    ids = [t['id'] for t in types]
    if len(set(ids)) != len(ids):
        sys.exit(f'В {SUBJECT_TYPES_JSON} повторяются id')
    return types


def ring_pts(r):
    """Кольцо → целые координаты ×10 (точность 0,1 ед.) без повторов подряд и без замыкающей точки."""
    out = []
    for x, y in r.coords:
        q = (int(round(x * 10)), int(round(y * 10)))
        if not out or out[-1] != q:
            out.append(q)
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out


def path_of(rings):
    return ''.join('M' + 'L'.join(f'{x / 10:.1f},{y / 10:.1f}' for x, y in r) + 'Z' for r in rings if len(r) >= 3)


def chains(segs):
    """Набор отрезков (p, q) → ломаные: соединяет отрезки с общими концами."""
    adj = {}
    for p, q in segs:
        adj.setdefault(p, []).append(q)
        adj.setdefault(q, []).append(p)
    used, out = set(), []

    def walk(start):
        line, cur = [start], start
        while True:
            nxt = next((n for n in adj[cur] if (min(cur, n), max(cur, n)) not in used), None)
            if nxt is None:
                return line
            used.add((min(cur, nxt), max(cur, nxt)))
            line.append(nxt)
            cur = nxt
    # сначала от концов (узлы степени ≠ 2), потом замкнутые контуры
    for p in sorted(adj, key=lambda p: len(adj[p]) == 2):
        while any((min(p, n), max(p, n)) not in used for n in adj[p]):
            out.append(walk(p))
    return out


def line_path(pts):
    return 'M' + 'L'.join(f'{x / 10:.1f},{y / 10:.1f}' for x, y in pts)


def export_game(game):
    print('Экспорт в игру…')
    ids = [f['id'] for f in final]
    rings = {f['id']: [ring_pts(r) for p in polys_of(f['geom']) for r in [p.exterior, *p.interiors]] for f in final}
    # общие дуги топологии: каждый отрезок контура принадлежит одной (берег) или двум провинциям
    seg_owner = {}
    for i, rs in rings.items():
        for r in rs:
            for k in range(len(r)):
                p, q = r[k], r[(k + 1) % len(r)]
                seg_owner.setdefault((min(p, q), max(p, q)), []).append(i)
    vx0, vy0, vx1, vy1 = VX * 10, VY * 10, (VX + VW) * 10, (VY + VH) * 10
    on_frame = lambda p, q: (p[0] == q[0] and p[0] in (vx0, vx1)) or (p[1] == q[1] and p[1] in (vy0, vy1))
    pair_segs, bad = {}, 0
    for s, own in seg_owner.items():
        u = sorted(set(own))
        if len(u) == 1 and len(own) == 1:
            if on_frame(*s):
                continue          # край окна карты — не берег
            key = (u[0], 0)
        elif len(u) == 2 and len(own) == 2:
            key = (u[0], u[1])
        else:
            bad += 1
            continue
        pair_segs.setdefault(key, []).append(s)
    edges, nb = [], {i: set() for i in ids}
    for (a, b), segs in sorted(pair_segs.items(), key=lambda kv: (kv[0][0], kv[0][1] or 10 ** 9)):
        ln = sum(math.dist(p, q) for p, q in segs) / 10
        if b and ln > 0.05:
            nb[a].add(b)
            nb[b].add(a)
        edges.append({'a': a, 'b': b, 'd': ''.join(line_path(c) for c in chains(segs))})
    coast = sum(math.dist(p, q) for (a, b), ss in pair_segs.items() if b == 0 for p, q in ss) / 10
    shore = LAND.boundary.difference(VIEW.exterior.buffer(0.05)).length
    print(f'  границ между соседями: {sum(1 for e in edges if e["b"])}, береговых: {sum(1 for e in edges if not e["b"])}; '
          f'длина берега {coast:.0f} ед. (по контуру суши {shore:.0f}); отрезков с ошибкой топологии: {bad}')

    # цвета служебной карты: стабильные для номера провинции
    rng = np.random.default_rng(2026)
    used, rgb = {(0, 0, 0)}, {}
    for i in sorted(ids):
        while True:
            c = tuple(int(v) for v in rng.integers(30, 256, 3))
            if c not in used:
                used.add(c)
                rgb[i] = c
                break
    img = Image.new('RGB', (VW * IDS, VH * IDS), (0, 0, 0))
    dr = ImageDraw.Draw(img)
    tx = lambda r: [((x / 10 - VX) * IDS, (y / 10 - VY) * IDS) for x, y in r]
    for f in sorted(final, key=lambda f: -f['area']):   # крупные сначала: анклавы рисуются поверх дыр
        for p in polys_of(f['geom']):
            ext, *holes = [ring_pts(r) for r in [p.exterior, *p.interiors]]
            if len(ext) >= 3:
                dr.polygon(tx(ext), fill=rgb[f['id']])
            for h in holes:
                if len(h) >= 3:
                    dr.polygon(tx(h), fill=(0, 0, 0))
    os.makedirs(game, exist_ok=True)
    img.save(os.path.join(game, 'provinces.png'), optimize=True)
    px = np.asarray(img).reshape(-1, 3).astype(np.int64)
    seen = set(np.unique(px[:, 0] << 16 | px[:, 1] << 8 | px[:, 2]).tolist())
    lost = [i for i in ids if (rgb[i][0] << 16 | rgb[i][1] << 8 | rgb[i][2]) not in seen]
    if lost:
        print(f'  ВНИМАНИЕ: на служебной карте нет пикселей у провинций {lost}')

    provinces = [{'id': f['id'], 'key': f['key'], 'name': f['name'], 'rgb': list(rgb[f['id']]),
                  'd': path_of(rings[f['id']]), 'lx': f['lx'], 'ly': f['ly'], 'area': f['area'],
                  'nb': sorted(nb[f['id']])} for f in final]

    # сценарии 1936 и 1939: страны — ссылки на базу по tag, порядок — как в базе
    base = load_countries()
    subj_types = load_subject_types()
    type_ids = {t['id'] for t in subj_types}
    order = [c['tag'] for c in base]
    scenarios = []
    for y in (1936, 1939):
        owners = {str(f['id']): COLONIES[y].get((f[f'owner_{y}'], f['country']), f[f'owner_{y}']) for f in final}
        present = set(owners.values())
        missing = sorted(present - set(order))
        cs = [{'tag': t} for t in order if t in present]
        cs += [{'tag': t, 'name': t, 'color': '#888888', 'flag': {'type': 'plain', 'colors': ['#888888']}, 'custom': True} for t in missing]
        for c in cs:
            if c['tag'] in SUBJECTS[y]:
                lord, typ = SUBJECTS[y][c['tag']]
                assert lord in present and typ in type_ids, (y, c['tag'], lord, typ)
                c['overlord'], c['subjectType'] = lord, typ
        name, date = SCEN_DATES[y]
        scenarios.append({'name': name, 'date': date, 'year': y, 'countries': cs, 'owners': owners})
        print(f'  сценарий {y}: государств {len(cs)}' + (f', нет в базе стран: {", ".join(missing)}' if missing else ''))

    grat = []
    for lo in range(-30, 70, 10):
        grat.append('M' + 'L'.join('%.0f,%.0f' % proj(lo, la) for la in range(25, 76)))
    for la in range(30, 80, 10):
        grat.append('M' + 'L'.join('%.0f,%.0f' % proj(lo, la) for lo in range(-35, 71)))
    rest = LAND.difference(unary_union([f['geom'] for f in final]))
    bg = path_of([ring_pts(r) for p in polys_of(rest) if p.area > 0.4 for r in [p.exterior, *p.interiors]])

    # версия карты (tools/map_versions.py): при изменении геометрии — новая версия и таблица соответствия
    sys.path.insert(0, HERE)
    from map_versions import register
    mv = register(game, {f['id']: f['geom'] for f in final},
                  f'build_provinces.py: {len(final)} провинций, границы 1914/1936/1939')
    for s in scenarios:
        s['mapVersion'] = mv
    # названия: game/data/province_names.json + ручные правки province_names_overrides.json (tools/province_names.py)
    from map_versions import load_migrations
    # главные города провинций, исторические названия и столицы (tools/cities.py)
    import cities as cities_mod
    years = [s['year'] for s in scenarios]
    caps = {c['capital'] for c in base if c.get('capital')}
    city = cities_mod.assign(final, cities_mod.load_places(SOURCES, proj), years,
                             os.path.join(game, 'data', 'city_names_historical.json'), caps, OUT,
                             cities_mod.load_areas(os.path.join(game, 'data', 'historical_areas.json'), proj),
                             cities_mod.load_regions(os.path.join(game, 'data', 'regions_1936.json')),
                             cities_mod.load_towns(os.path.join(game, 'data', 'towns_extra.json'), proj))
    pnames = province_names.build(final, years, game, mv, load_migrations(game), OUT, city)
    # население, развитость, инфраструктура (tools/province_stats.py): в сценарий, provinces{id: {...}}
    import province_stats as pstats
    units = pstats.load_population(os.path.join(game, 'data', 'population_1936.json'))
    pov = pstats.load_overrides(os.path.join(game, 'data', 'province_stats_overrides.json'))
    stats, report, zone_of = pstats.compute(final, city, years, proj, units, pov)
    pstats.write_report(os.path.join(OUT, 'province_stats.txt'), final, stats, report, zone_of, units)
    for s in scenarios:
        s['provinces'] = {str(i): v for i, v in sorted(stats[s['year']].items())}
        print(f'  [население] {s["year"]}: {sum(v["population"] for v in stats[s["year"]].values()):,} чел.'.replace(',', ' '))
    global PSTATS
    PSTATS = stats
    cap_keys = cities_mod.find_capitals(base, pnames)
    print(f'  [столицы] найдено: {len(cap_keys)} из {len(base)}')
    for p in provinces:
        p['name'] = pnames[p['key']]['name']
    data = {'mapVersion': mv, 'view': [VX, VY, VW, VH], 'idScale': IDS, 'provinces': provinces,
            'edges': edges, 'background': bg, 'graticule': ''.join(grat),
            'countries': base, 'subjectTypes': subj_types, 'provinceNames': pnames, 'scenario': scenarios[0], 'scenarios': scenarios}
    with open(os.path.join(game, 'map_data.js'), 'w', encoding='utf-8') as fh:
        fh.write('// Сгенерировано tools/build_provinces.py. Провинции: Natural Earth admin-1; исторические границы: '
                 'historical-basemaps (GPL-3.0) с правками.\n')
        fh.write('window.MAP_DATA = ' + json.dumps(data, ensure_ascii=False, separators=(',', ':')) + ';\n')
    # рельеф по той же суше, что и провинции (tools/terrain.py): берега совпадают
    import terrain
    terrain.make(LAND, (VX, VY, VW, VH), proj, unproj, os.path.join(game, 'terrain.jpg'))
    for fn in ['map_data.js', 'provinces.png', 'terrain.jpg']:
        print(f'  {game}/{fn}: {os.path.getsize(os.path.join(game, fn)) // 1024} КБ')
    return edges, rgb


PSTATS = None
GAME_EDGES = export_game(GAME)[0] if GAME else None

if ARGS.no_images:
    print(f'Сохранено: {OUT}/provinces_balanced.geojson, stats.txt, slivers.txt (картинки пропущены)')
    sys.exit(0)

# ---------------------------------------------------------------- картинки
FONT_PATH = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'


def font(sz):
    try:
        return ImageFont.truetype(FONT_PATH, sz)
    except OSError:
        try:
            return ImageFont.load_default(size=sz)
        except TypeError:
            return ImageFont.load_default()


def hexrgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def tag_color(t):
    if t in TAGS:
        return hexrgb(TAGS[t][1])
    h = abs(hash(t)) % 0xFFFFFF
    return (100 + h % 140, 100 + (h >> 8) % 140, 100 + (h >> 16) % 140)


SEA = (28, 52, 72)


def render(S, bbox=None, fill=None, labels=None, thick=None, title=None):
    """bbox — (x0, y0, x1, y1) в ед. карты; fill(f) → цвет; labels(f) → текст; thick — ключ толстых границ."""
    x0, y0, x1, y1 = bbox or (VX, VY, VX + VW, VY + VH)
    img = Image.new('RGB', (int((x1 - x0) * S), int((y1 - y0) * S)), SEA)
    dr = ImageDraw.Draw(img)
    vb = box(x0 - 1, y0 - 1, x1 + 1, y1 + 1)
    tx = lambda x, y: ((x - x0) * S, (y - y0) * S)
    vis = [f for f in final if f['geom'].intersects(vb)]
    for f in vis:
        for poly in polys_of(f['geom']):
            dr.polygon([tx(*p) for p in poly.exterior.coords], fill=fill(f))
            for h in poly.interiors:
                dr.polygon([tx(*p) for p in h.coords], fill=SEA)
    lw = max(1, int(S / 4))
    for f in vis:
        for poly in polys_of(f['geom']):
            for ring in [poly.exterior, *poly.interiors]:
                dr.line([tx(*p) for p in ring.coords], fill=(40, 40, 40), width=lw)
    if thick:
        groups = {}
        for f in vis:
            groups.setdefault(f[thick], []).append(f['geom'])
        for t, gs in groups.items():
            g = unary_union(gs)
            for poly in polys_of(g):
                for ring in [poly.exterior, *poly.interiors]:
                    dr.line([tx(*p) for p in ring.coords], fill=(0, 0, 0), width=max(3, int(S * 0.9)))
    if labels:
        fnt = font(max(9, int(S * 3.2)))
        for f in vis:
            x, y = tx(f['lx'], f['ly'])
            dr.text((x, y), labels(f), fill=(0, 0, 0), font=fnt, anchor='mm', stroke_width=2, stroke_fill=(255, 255, 255))
    if thick:  # подписи стран
        fnt = font(max(12, int(S * 5)))
        groups = {}
        for f in vis:
            groups.setdefault(f[thick], []).append(f)
        for t, fs in groups.items():
            g = unary_union([f['geom'] for f in fs]).intersection(vb)
            if g.area * S * S < 4000:
                continue
            main = max(polys_of(g), key=lambda p: p.area)
            p = polylabel(main, 1.0)
            dr.text(tx(p.x, p.y), TAGS.get(t, (t,))[0], fill=(0, 0, 0), font=fnt, anchor='mm',
                    stroke_width=3, stroke_fill=(255, 255, 255))
    if title:
        fnt = font(max(16, int(img.width / 45)))
        dr.text((12, 10), title, fill=(255, 255, 255), font=fnt, stroke_width=3, stroke_fill=(0, 0, 0))
    return img


rng = np.random.default_rng(7)
for f in final:
    f['_col'] = tuple(int(v) for v in rng.integers(110, 245, 3))
img = render(3, fill=lambda f: f['_col'], labels=lambda f: str(f['id']), thick='owner_1936',
             title=f'Провинции: {len(final)} (толстые линии — границы 1936)')
img.save(os.path.join(OUT, 'debug_balanced.png'), optimize=True)
for y in HIST_YEARS:
    img = render(3, fill=lambda f, y=y: tag_color(f[f'owner_{y}']), thick=f'owner_{y}', title=f'Владельцы {y}')
    img.save(os.path.join(OUT, f'debug_owners_{y}.png'), optimize=True)

ZOOMS = {'balkans': ('Балканы', (13, 36), (30, 47)), 'baltics': ('Прибалтика', (19, 53.5), (30.5, 60.2)),
         'poland': ('Польша', (13.5, 48.3), (29, 56))}
for code, (title, (lo0, la0), (lo1, la1)) in ZOOMS.items():
    bb = to_map(box(lo0, la0, lo1, la1)).bounds if False else None
    xy = [proj(lo, la) for lo in np.linspace(lo0, lo1, 9) for la in np.linspace(la0, la1, 9)]
    xs, ys = [p[0] for p in xy], [p[1] for p in xy]
    bb = (min(xs), min(ys), max(xs), max(ys))
    S = 900 / (bb[2] - bb[0])
    panels = [render(S, bb, fill=lambda f: f['_col'], labels=lambda f: str(f['id']), thick='owner_1936',
                     title=f'{title}: провинции')]
    for y in HIST_YEARS:
        panels.append(render(S, bb, fill=lambda f, y=y: tag_color(f[f'owner_{y}']), thick=f'owner_{y}',
                             title=f'{title}: владельцы {y}'))
    w, h = panels[0].size
    sheet = Image.new('RGB', (w * 2 + 6, h * 2 + 6), (255, 255, 255))
    for j, p in enumerate(panels):
        sheet.paste(p, ((j % 2) * (w + 6), (j // 2) * (h + 6)))
    sheet.save(os.path.join(OUT, f'debug_zoom_{code}.png'), optimize=True)
# главные города провинций (tools/cities.py): точка и название 1939 года, Германия — Польша
_pn = os.path.join(GAME, 'data', 'province_names.json') if GAME else None
if _pn and os.path.exists(_pn):
    PN = json.load(open(_pn, encoding='utf-8'))
    xy = [proj(lo, la) for lo in np.linspace(5, 27, 9) for la in np.linspace(46.5, 56, 9)]
    bb = (min(p[0] for p in xy), min(p[1] for p in xy), max(p[0] for p in xy), max(p[1] for p in xy))
    S = 1400 / (bb[2] - bb[0])
    img = render(S, bb, fill=lambda f: tag_color(f['owner_1939']), thick='owner_1939',
                 title='Главные города провинций, названия 1939 (красные — исторические)')
    dr = ImageDraw.Draw(img)
    fnt = font(13)
    for f in final:
        e = PN.get(f['key'])
        if not e or 'cx' not in e:
            continue
        x, y = (e['cx'] - bb[0]) * S, (e['cy'] - bb[1]) * S
        if not (0 <= x < img.size[0] and 0 <= y < img.size[1]):
            continue
        n = e['names'].get('1939', e['name'])
        hist = n != e['name']
        dr.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(200, 0, 0) if hist else (0, 0, 0))
        dr.text((x + 5, y), n, fill=(170, 0, 0) if hist else (0, 0, 0), font=fnt, anchor='lm', stroke_width=2,
                stroke_fill=(255, 255, 255))
    img.save(os.path.join(OUT, 'debug_cities.png'), optimize=True)
# население и развитость провинций 1936 (tools/province_stats.py) — цвета как в режимах карты игры
if PSTATS:
    import province_stats as pstats
    st = PSTATS[1936]
    img = render(3, fill=lambda f: hexrgb(pstats.pop_color(st[f['id']]['population'], f['area'])), thick='owner_1936',
                 title='Плотность населения 1936, чел./км² (ступени: ' + ', '.join(map(str, pstats.POP_STEPS)) + ')')
    img.save(os.path.join(OUT, 'debug_population.png'), optimize=True)
    img = render(3, fill=lambda f: hexrgb(pstats.DEV_RAMP[st[f['id']]['development'] - 1]),
                 labels=lambda f: str(st[f['id']]['development']), thick='owner_1936', title='Развитость 1936 (1–10)')
    img.save(os.path.join(OUT, 'debug_development.png'), optimize=True)
    img = render(3, fill=lambda f: hexrgb(pstats.DEV_RAMP[st[f['id']]['infrastructure'] - 1]),
                 labels=lambda f: str(st[f['id']]['infrastructure']), thick='owner_1936', title='Инфраструктура 1936 (1–10)')
    img.save(os.path.join(OUT, 'debug_infrastructure.png'), optimize=True)
# дополнительные исторические линии 1938–1941: провинции зон в цвете зоны, остальные бледные по владельцу 1936
xy = [proj(lo, la) for lo in np.linspace(-5, 31, 13) for la in np.linspace(41, 62, 13)]
bb = (min(p[0] for p in xy), min(p[1] for p in xy), max(p[0] for p in xy), max(p[1] for p in xy))
S = 1800 / (bb[2] - bb[0])
import colorsys
ZCOL = {}
for k, (c, y, *_rest) in enumerate(HIST_LINES):
    h = (k * 0.61803) % 1
    ZCOL[c] = tuple(int(255 * v) for v in colorsys.hsv_to_rgb(h, 0.75, 0.95))
pale = lambda t: tuple(int(v * 0.35 + 255 * 0.65) for v in tag_color(t))
img = render(S, bb, fill=lambda f: ZCOL[f['zone'][-1]] if f['zone'] else pale(f['owner_1936']), thick='owner_1936',
             title='Дополнительные исторические линии 1938–1941 (зоны — в цвете, границы — владельцы 1936)')
dr = ImageDraw.Draw(img)
fnt = font(15)
for c, y, b, n, src, g in HIST_LINES:
    ps = [x['geom'] for x in final if c in x['zone']]
    if not ps:
        continue
    p = unary_union(ps).representative_point()
    dr.text(((p.x - bb[0]) * S, (p.y - bb[1]) * S), c, fill=(0, 0, 0), font=font(16), anchor='mm', stroke_width=3,
            stroke_fill=(255, 255, 255))
leg = Image.new('RGB', (img.size[0], img.size[1] + 18 * len(HIST_LINES) + 16), (255, 255, 255))
leg.paste(img, (0, 0))
img, yy = leg, img.size[1] + 8
dr = ImageDraw.Draw(img)
for k, (c, y, b, n, src, g) in enumerate(HIST_LINES):
    dr.rectangle((8, yy + 18 * k + 3, 20, yy + 18 * k + 15), fill=ZCOL[c])
    dr.text((26, yy + 18 * k), f'{c} {y}: {n}. Источник: {src}', fill=(0, 0, 0), font=font(12))
img.save(os.path.join(OUT, 'debug_hist_lines.png'), optimize=True)
# границы для игры (edges): серые — внутри одного владельца 1936, чёрные — между владельцами, синие — берег
if GAME_EDGES:
    S = 3
    img = Image.new('RGB', (VW * S, VH * S), (235, 232, 222))
    dr = ImageDraw.Draw(img)
    own = {f['id']: f['owner_1936'] for f in final}
    for thin in (True, False):
        for e in GAME_EDGES:
            same = e['b'] and own[e['a']] == own[e['b']]
            if same != thin:
                continue
            col, w = ((170, 170, 160), 1) if same else ((40, 90, 160), 2) if not e['b'] else ((20, 20, 20), 3)
            for part in e['d'].split('M')[1:]:
                pts = [((float(x) - VX) * S, (float(y) - VY) * S) for x, y in (q.split(',') for q in part.split('L'))]
                dr.line(pts, fill=col, width=w)
    dr.text((10, 10), f'Границы для игры (edges), владельцы 1936: {len(GAME_EDGES)} участков', fill=(0, 0, 0), font=font(28))
    img.save(os.path.join(OUT, 'debug_edges.png'), optimize=True)
print('Сохранено: tools/out/provinces_balanced.geojson, stats.txt, slivers.txt, debug_balanced.png, '
      'debug_owners_*.png, debug_zoom_*.png, debug_hist_lines.png' + (', debug_edges.png' if GAME_EDGES else ''))
