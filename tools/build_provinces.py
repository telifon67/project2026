"""Шаг 1: сырые провинции из Natural Earth admin-1 (10m) для карты Европы.

Что делает:
  1) скачивает ne_10m_admin_1_states_provinces в tools/data/, если его там нет;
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
     из списков EDITS_*), режет по ним провинции и записывает каждой owner_1914/1936/1939;
  7) ячейка = набор владельцев по всем годам; мелкие провинции сливаются только внутри ячейки,
     осколки без соседа своей ячейки приклеиваются к соседу (список — tools/out/slivers.txt);
  8) крупные провинции делятся на части примерно равной площади (k-means + Вороной);
  9) пишет tools/out/provinces_balanced.geojson, stats.txt и картинки debug_balanced.png,
     debug_owners_<год>.png, debug_zoom_<регион>.png.

Запуск из корня проекта: python tools/build_provinces.py
Параметры (для опытов и tools/test_migration.py):
  --min-scale K, --max-scale K  — умножить MIN_AREA / MAX_AREA всех регионов на K;
  --out DIR                     — куда писать результаты вместо tools/out;
  --no-images                   — не рисовать картинки шага 2–3 (быстрее).
"""
import argparse, ast, json, math, os, sys, urllib.request
import numpy as np
import shapely
import geopandas as gpd
from shapely.geometry import box, mapping
from shapely.ops import unary_union
from shapely.algorithms.polylabel import polylabel
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
OUT = os.path.join(HERE, 'out')
NE_NAME = 'ne_10m_admin_1_states_provinces'
NE_URL = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/10m_cultural/'
NE_EXT = ['shp', 'shx', 'dbf', 'prj', 'cpg']

CLIP_LL = box(-45, 25, 100, 85)   # грубый фильтр в градусах (как в build_1939.py), до проекции
SIMPLIFY = 0.25                   # допуск упрощения, ед. карты (≈1,6 км)
MIN_AREA = 8.0                    # порог площади осколка/провинции, ед.² (≈325 км²)
MIN_COUNTRY = 1.0                 # страна меньше этого (Монако, Ватикан…) приклеивается к соседу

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
_ap = argparse.ArgumentParser(description='Провинции карты: Natural Earth admin-1 + исторические границы')
_ap.add_argument('--min-scale', type=float, default=1.0, help='множитель MIN_AREA всех регионов')
_ap.add_argument('--max-scale', type=float, default=1.0, help='множитель MAX_AREA всех регионов')
_ap.add_argument('--out', default=None, help='папка результатов (по умолчанию tools/out)')
_ap.add_argument('--no-images', action='store_true', help='не рисовать картинки шага 2–3')
ARGS = _ap.parse_args()
if ARGS.out:
    OUT = os.path.abspath(ARGS.out)
if ARGS.min_scale != 1 or ARGS.max_scale != 1:
    REGIONS = {k: (t, round(mn * ARGS.min_scale), round(mx * ARGS.max_scale)) for k, (t, mn, mx) in REGIONS.items()}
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
def ensure_data():
    os.makedirs(DATA, exist_ok=True)
    for ext in NE_EXT:
        fn = os.path.join(DATA, f'{NE_NAME}.{ext}')
        if os.path.exists(fn) and os.path.getsize(fn) > 0:
            continue
        print('Скачиваю', os.path.basename(fn))
        urllib.request.urlretrieve(NE_URL + os.path.basename(fn), fn + '.part')
        os.replace(fn + '.part', fn)
    return os.path.join(DATA, f'{NE_NAME}.shp')


shp = ensure_data()
cols = ['adm1_code', 'name', 'name_ru', 'name_en', 'adm0_a3', 'admin']
gdf = gpd.read_file(shp, columns=cols, bbox=CLIP_LL.bounds)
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
HB_URL = 'https://raw.githubusercontent.com/aourednik/historical-basemaps/master/geojson/'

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
        fn = os.path.join(ROOT, 'data_dl', 'world_1930.geojson')
    else:
        fn = os.path.join(DATA, 'hb', f'world_{year}.geojson')
        if not os.path.exists(fn):
            os.makedirs(os.path.dirname(fn), exist_ok=True)
            print('Скачиваю', os.path.basename(fn))
            urllib.request.urlretrieve(HB_URL + os.path.basename(fn), fn + '.part')
            os.replace(fn + '.part', fn)
    out = []
    for f in json.load(open(fn, encoding='utf-8'))['features']:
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
        (1918, 'Исландия — отдельное королевство в унии с Данией (1918); в world_1938 подписана как Denmark',
         'give', 'ICE', M('ISL')),
        (1920, 'Вольный город Данциг (1920–1939); в world_1938 его нет, контур как в build_1939.py',
         'give', 'DAN', G39['DAN']),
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

# ---------------------------------------------------------------- разрезка провинций по границам всех лет
print('Режу провинции по историческим границам…')
GRID = 0.01
lines = [shapely.set_precision(r['geom'], GRID).boundary for r in recs]
for y in HIST_YEARS:
    lines += [shapely.set_precision(g, GRID).boundary for g in LAYERS[y].values()]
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
    mn = REGIONS[region_of(c.x, c.y)][1]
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

# ---------------------------------------------------------------- ячейки и граф соседства
cell_of_face = [tuple(face_own[y][i] for y in HIST_YEARS) for i in range(len(faces))]
unit_key = {}
U = []  # единицы: кусок современной провинции с одной ячейкой
face_unit = np.zeros(len(faces), int)
for i in range(len(faces)):
    k = (face_prov[i], cell_of_face[i])
    if k not in unit_key:
        unit_key[k] = len(U)
        r = recs[face_prov[i]]
        U.append({'cell': cell_of_face[i], 'faces': [], 'area': 0.0, 'cx': 0.0, 'cy': 0.0,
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


for u in U:
    u['region'] = u_region(u)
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
    mn, mx = REGIONS[u['region']][1:]
    if ar >= mn:
        continue
    same = [n for n in adj[i] if U[n]['cell'] == u['cell']]
    if same:
        cc = u_country(u)
        t = max(same, key=lambda n: (u_country(U[n]) == cc,
                                     U[n]['area'] + ar <= REGIONS[U[n]['region']][2], adj[i][n]))
    elif ar < mn / 4 and all(carriers[k] > 1 for k in zip(HIST_YEARS, u['cell'])) and any(set(U[n]['cell']) & set(u['cell']) for n in adj[i]):
        # осколок: к соседу с самой длинной границей среди тех, с кем есть общий владелец хотя бы в один год
        # (кусок, чужой соседям во все годы, — это отдельная территория вроде Андорры, его не трогаем)
        t = max((n for n in adj[i] if set(U[n]['cell']) & set(u['cell'])), key=adj[i].get)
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
    base = {'cell': u['cell'], 'country': u_country(u), 'key': name_key, 'name': name,
            'region': u['region'], 'keys': sorted(u['keys'])}
    mx = REGIONS[u['region']][2]
    if geom.area > mx:
        parts = split_to_max(geom, REGIONS[u['region']][1], mx, seed=i)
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
smalls = [f for f in final if f['area'] < REGIONS[f['region']][1]]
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

# ---------------------------------------------------------------- geojson
feats = []
for f in final:
    g = f['geom']
    feats.append({'type': 'Feature',
                  'properties': {'id': f['id'], 'key': f['key'], 'name': f['name'], 'country': f['country'],
                                 'region': f['region'], 'area': f['area'], 'lx': f['lx'], 'ly': f['ly'],
                                 **{f'owner_{y}': f[f'owner_{y}'] for y in HIST_YEARS},
                                 'nb': sorted(f['nb']), 'admin1': f['keys']},
                  'geometry': mapping(g)})
with open(os.path.join(OUT, 'provinces_balanced.geojson'), 'w', encoding='utf-8') as fh:
    json.dump({'type': 'FeatureCollection',
               'projection': {'note': 'координаты в единицах карты игры, y вниз; см. proj() в build_1939.py',
                              'view': [VX, VY, VW, VH]},
               'years': HIST_YEARS,
               'countries': {t: {'name': n, 'color': c} for t, (n, c) in TAGS.items()},
               'features': feats}, fh, ensure_ascii=False, separators=(',', ':'))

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
print('Сохранено: tools/out/provinces_balanced.geojson, stats.txt, slivers.txt, debug_balanced.png, '
      'debug_owners_*.png, debug_zoom_*.png')
