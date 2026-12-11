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

Запуск из корня проекта: python tools/build_provinces.py
"""
import ast, json, math, os, sys, urllib.request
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


# ---------------------------------------------------------------- проекция и окно из build_1939.py
def load_projection():
    """Берёт из build_1939.py только присваивания констант проекции/окна и функцию proj."""
    src = open(os.path.join(HERE, 'build_1939.py'), encoding='utf-8').read()
    want = {'LON0', 'LAT0', 'R', 'VX', 'VY', 'VW', 'VH', 'proj'}
    nodes = []
    for n in ast.parse(src).body:
        if isinstance(n, ast.FunctionDef) and n.name in want:
            nodes.append(n)
        elif isinstance(n, ast.Assign):
            names = {e.id for t in n.targets for e in ast.walk(t) if isinstance(e, ast.Name)}
            if names & want:
                nodes.append(n)
    ns = {'math': math}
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
