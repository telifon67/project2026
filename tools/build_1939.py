"""Собирает карту Европы 1939 года (лето, до 1 сентября) для игры.

Из world_1930.geojson (historical-basemaps, GPL-3.0) с ручными правками делает:
  game/provinces.png  — служебная карта: каждая провинция залита своим уникальным цветом (без сглаживания)
  game/terrain.jpg    — видимая нейтральная карта: тёмно-зелёная, оттенок зависит от рельефа и широты
  game/map_data.js    — описание провинций (цвет, контур, соседи) и сценарий «Европа 1939» по умолчанию
Запуск из корня проекта: python tools/build_1939.py
"""
import json, math, os, sys
import numpy as np
import shapely
from shapely.geometry import shape, Polygon, box
from shapely.ops import unary_union
from shapely.algorithms.polylabel import polylabel
from PIL import Image, ImageDraw, ImageFilter

SRC = 'data_dl/world_1930.geojson'
OUT = 'game'

# ---------------------------------------------------------------- исходные границы
MERGE = {
    'Germany': 'GER', 'East Prussia': 'GER', 'Austria': 'GER',
    'France': 'FRA', 'United Kingdom of Great Britain and Ireland': 'ENG',
    'Spain': 'SPA', 'Portugal': 'POR', 'Italy': 'ITA', 'Dodecanese Islands': 'ITA', 'Albania': 'ITA',
    'Switzerland': 'SWI', 'Czechoslovakia': 'CZE', 'Poland': 'POL',
    'Danzig': 'DAN', 'Lithuania': 'LIT', 'Latvia': 'LAT', 'Estonia': 'EST',
    'Finland': 'FIN', 'Sweden': 'SWE', 'Norway': 'NOR', 'Denmark': 'DEN',
    'Iceland': 'ICE', 'Netherlands': 'HOL', 'Belgium': 'BEL', 'Luxembourg': 'LUX',
    'Hungary': 'HUN', 'Romania': 'ROM', 'Yugoslavia': 'YUG', 'Bulgaria': 'BUL',
    'Greece': 'GRE', 'Republic of Turkey': 'TUR', 'Turkey': 'TUR',
    'White Russia': 'SOV', 'Armenia': 'SOV', 'Georgia': 'SOV', 'Azerbaijan': 'SOV',
}
CLIP_LL = box(-45, 25, 100, 85)

geoms, background, orphans = {}, [], []
for f in json.load(open(SRC, encoding='utf-8'))['features']:
    g = f['geometry']
    if not g:
        continue
    s = shape(g).buffer(0).intersection(CLIP_LL)
    if s.is_empty:
        continue
    name = f['properties']['NAME']
    cid = MERGE.get(name)
    if cid:
        geoms.setdefault(cid, []).append(s)
    elif name is None:
        orphans.append(s)
    else:
        background.append(s)
geoms = {k: unary_union(v) for k, v in geoms.items()}
for o in orphans:
    best = min(geoms, key=lambda k: geoms[k].distance(o))
    geoms[best] = unary_union([geoms[best], o])

def move(src, dst, area):
    part = geoms[src].intersection(area)
    geoms[src] = geoms[src].difference(area)
    geoms[dst] = unary_union([geoms[dst], part])

# Колонии вне Европы — в неиграбельный фон
for cid, keep in {'ENG': box(-15, 49, 5, 62),
                  'DEN': unary_union([box(5, 53, 16, 58), box(-8, 61, -6, 63)])}.items():
    background.append(geoms[cid].difference(keep))
    geoms[cid] = geoms[cid].intersection(keep)

# Ирландия отдельно от Великобритании
NI = Polygon([(-6.2, 54.05), (-6.6, 54.05), (-6.95, 54.3), (-7.25, 54.17), (-7.6, 54.15),
              (-8.15, 54.43), (-8.1, 54.48), (-7.95, 54.6), (-7.45, 54.83), (-7.25, 55.05),
              (-7.25, 55.5), (-5.3, 55.5), (-5.3, 54.3)])
geoms['IRE'] = geoms['ENG'].intersection(box(-11, 51.2, -5.45, 55.6)).difference(NI)
geoms['ENG'] = geoms['ENG'].difference(geoms['IRE'])

# Саар — Германии (1935)
move('FRA', 'GER', Polygon([(6.36, 49.47), (6.55, 49.12), (7.05, 49.11), (7.4, 49.2), (7.4, 49.45),
                            (7.15, 49.65), (6.6, 49.65), (6.36, 49.55)]))

# Европейская Турция (в исходнике отсутствует)
THRACE = Polygon([(26.04, 40.73), (26.6, 40.62), (26.78, 40.62), (26.55, 40.45), (26.3, 40.25),
                  (26.18, 40.05), (26.4, 40.2), (26.68, 40.42), (26.95, 40.58), (27.5, 40.98),
                  (28.0, 41.05), (28.6, 40.97), (29.0, 41.0), (29.05, 41.1), (29.12, 41.22),
                  (28.6, 41.35), (28.0, 41.65), (28.0, 42.1), (27.0, 42.2), (26.3, 42.0),
                  (26.1, 41.7), (26.2, 41.2), (25.9, 40.8)])
geoms['TUR'] = unary_union([geoms['TUR'], THRACE.difference(geoms['GRE']).difference(geoms['BUL'])])

# --- 1938–1939 ---
# Мемель — Германии (март 1939)
move('LIT', 'GER', Polygon([(20.9, 55.3), (21.0, 56.0), (21.6, 56.0), (22.0, 55.6), (22.15, 55.07), (21.3, 55.2)]))
# Заользье (Тешин) — Польше (октябрь 1938)
move('CZE', 'POL', Polygon([(18.35, 49.62), (18.85, 49.52), (18.85, 49.95), (18.35, 49.95)]))
# Юг Словакии (Первый Венский арбитраж) и Карпатская Украина — Венгрии
move('CZE', 'HUN', Polygon([(17.2, 47.7), (17.25, 48.05), (17.9, 48.22), (18.6, 48.35), (19.7, 48.45),
                            (20.5, 48.72), (21.25, 48.85), (22.0, 48.9), (22.3, 49.2), (23.0, 49.2),
                            (25.5, 48.5), (25.5, 47.5)]))
# Чехия и Моравия — Германии (Судеты 1938, протекторат 1939); остаток — Словакия
MORAVIA_EDGE = Polygon([(12.0, 48.3), (16.95, 48.6), (17.2, 48.85), (17.55, 49.05), (17.85, 49.05),
                        (18.15, 49.27), (18.5, 49.5), (18.85, 49.52), (18.9, 51.5), (12.0, 51.5)])
geoms['SLO'] = geoms['CZE'].difference(MORAVIA_EDGE)
move('CZE', 'GER', MORAVIA_EDGE)
del geoms['CZE']

for a in ['FIN', 'TUR', 'GER', 'POL', 'ROM', 'HUN']:
    for b in geoms:
        if b != a:
            geoms[b] = geoms[b].difference(geoms[a])

# ---------------------------------------------------------------- проекция
LON0, LAT0, R = math.radians(15), math.radians(52), 1000.0
def proj(lon, lat):
    l, p = math.radians(lon), math.radians(lat)
    k = math.sqrt(2 / (1 + math.sin(LAT0) * math.sin(p) + math.cos(LAT0) * math.cos(p) * math.cos(l - LON0)))
    return (k * math.cos(p) * math.sin(l - LON0) * R,
            -k * (math.cos(LAT0) * math.sin(p) - math.sin(LAT0) * math.cos(p) * math.cos(l - LON0)) * R)

def unproj(x, y):  # векторно, x и y — массивы в единицах карты
    x, y = x / R, -y / R
    rho = np.sqrt(x * x + y * y) + 1e-12
    c = 2 * np.arcsin(np.clip(rho / 2, -1, 1))
    lat = np.arcsin(np.cos(c) * math.sin(LAT0) + y * np.sin(c) * math.cos(LAT0) / rho)
    lon = LON0 + np.arctan2(x * np.sin(c), rho * math.cos(LAT0) * np.cos(c) - y * math.sin(LAT0) * np.sin(c))
    return np.degrees(lon), np.degrees(lat)

def P(g):
    return shapely.make_valid(shapely.transform(g, lambda a: np.array([proj(x, y) for x, y in a]))).buffer(0)

VX, VY, VW, VH = -370, -390, 860, 720
VIEW = box(VX, VY, VX + VW, VY + VH)

def polys_of(g):
    if g.geom_type == 'Polygon':
        return [g]
    return [p for p in getattr(g, 'geoms', []) if p.geom_type == 'Polygon']

def to_path(g):
    parts = []
    for poly in polys_of(g):
        if poly.area < 0.4:
            continue
        for ring in [poly.exterior, *poly.interiors]:
            c = list(ring.coords)[:-1]
            if len(c) >= 3:
                parts.append('M' + 'L'.join(f'{x:.1f},{y:.1f}' for x, y in c) + 'Z')
    return ''.join(parts)

# ---------------------------------------------------------------- провинции
NAMES = {
    'GER': 'Германия', 'FRA': 'Франция', 'ENG': 'Великобритания', 'IRE': 'Ирландия', 'SPA': 'Испания',
    'POR': 'Португалия', 'ITA': 'Италия', 'SWI': 'Швейцария', 'SLO': 'Словакия', 'POL': 'Польша',
    'DAN': 'Данциг', 'LIT': 'Литва', 'LAT': 'Латвия', 'EST': 'Эстония', 'FIN': 'Финляндия',
    'SWE': 'Швеция', 'NOR': 'Норвегия', 'DEN': 'Дания', 'ICE': 'Исландия', 'HOL': 'Нидерланды',
    'BEL': 'Бельгия', 'LUX': 'Люксембург', 'HUN': 'Венгрия', 'ROM': 'Румыния', 'YUG': 'Югославия',
    'BUL': 'Болгария', 'GRE': 'Греция', 'TUR': 'Турция', 'SOV': 'СССР',
}
proj_geoms = {}
for cid, g in geoms.items():
    pg = unary_union(polys_of(P(g).intersection(VIEW))).buffer(0.35).buffer(-0.35)
    # убираем щели от склеенных границ
    clean = [Polygon(q.exterior, [h for h in q.interiors if Polygon(h).area > 4]) for q in polys_of(pg)]
    proj_geoms[cid] = unary_union(clean)
bg_geom = P(unary_union(background)).intersection(VIEW)

order = sorted(proj_geoms, key=lambda c: -proj_geoms[c].area)
rng = np.random.default_rng(1939)
used = {(0, 0, 0)}
provinces = []
for i, cid in enumerate(order):
    while True:  # уникальный цвет провинции на служебной карте
        col = tuple(int(v) for v in rng.integers(30, 256, 3))
        if col not in used:
            used.add(col); break
    g = proj_geoms[cid]
    main = max(polys_of(g), key=lambda p: p.area)
    lab = polylabel(main, 1.0)
    provinces.append({'id': i + 1, 'key': cid, 'name': NAMES[cid], 'rgb': list(col),
                      'd': to_path(g.simplify(0.5, preserve_topology=True)),
                      'lx': round(lab.x, 1), 'ly': round(lab.y, 1), 'area': round(g.area)})
by_key = {p['key']: p for p in provinces}
for p in provinces:
    a = proj_geoms[p['key']]
    p['nb'] = sorted(by_key[k]['id'] for k in proj_geoms if k != p['key'] and a.distance(proj_geoms[k]) < 0.4)

# ---------------------------------------------------------------- служебная карта ID (без сглаживания)
IDS = 3  # пикселей на единицу карты
def raster(geom_list, scale, mode='RGB', bgc=(0, 0, 0)):
    W, H = VW * scale, VH * scale
    img = Image.new(mode, (W, H), bgc)
    dr = ImageDraw.Draw(img)
    for g, colr in geom_list:
        for poly in polys_of(g):
            ext = [((x - VX) * scale, (y - VY) * scale) for x, y in poly.exterior.coords]
            dr.polygon(ext, fill=colr)
            for hole in poly.interiors:
                dr.polygon([((x - VX) * scale, (y - VY) * scale) for x, y in hole.coords], fill=bgc)
    return img

id_img = raster([(proj_geoms[p['key']], tuple(p['rgb'])) for p in provinces], IDS)
id_img.save(f'{OUT}/provinces.png', optimize=True)

# ---------------------------------------------------------------- рельеф (видимая карта)
TS = 2
TW, TH = VW * TS, VH * TS
land = np.array(raster([(g, 255) for g in [*proj_geoms.values(), bg_geom]], TS, 'L', 0), dtype=np.float32) / 255
gx, gy = np.meshgrid(VX + (np.arange(TW) + .5) / TS, VY + (np.arange(TH) + .5) / TS)
lon, lat = unproj(gx, gy)

RIDGES = [  # (точки lon/lat, высота 0..1, ширина в единицах карты)
    ([(5.8, 44.2), (7, 45), (7.5, 45.9), (9, 46.4), (10.5, 46.6), (12, 46.9), (13.5, 47.2), (15.5, 47.5)], 1.0, 10),
    ([(-1.8, 43.1), (0, 42.75), (1.5, 42.5), (3, 42.45)], .8, 7),
    ([(17.3, 48.6), (19, 49.2), (21, 49.3), (23, 48.9), (24.5, 47.9), (25.5, 47), (26, 45.8), (25, 45.5), (23, 45.4), (22.2, 44.9)], .5, 10),
    ([(6.5, 58.8), (7.5, 60.5), (9, 62), (12, 63.5), (14, 65.5), (16.5, 67.8), (19, 69), (21, 69.6)], .7, 16),
    ([(14.5, 45.6), (16, 44.5), (17.5, 43.6), (19, 42.8), (20.2, 42), (20.8, 40.8), (21.3, 39.5), (22, 38.6)], .6, 11),
    ([(22.4, 43.6), (24, 42.8), (26, 42.7)], .45, 6),
    ([(23.5, 41.8), (25, 41.6)], .5, 6),
    ([(8.5, 44.4), (10.5, 44.1), (12.5, 43.3), (13.6, 42.3), (15, 41), (16, 40), (16.2, 39)], .55, 7),
    ([(37.5, 44.5), (40, 43.5), (42.5, 42.8), (45, 42.2), (47.5, 41.4), (49.5, 40.6)], 1.0, 10),
    ([(59, 51.5), (58.8, 54), (59.3, 57), (59.5, 60), (60, 63), (61, 66)], .4, 10),
    ([(-7.5, 40.3), (-4, 40.4), (-2.5, 41)], .4, 8),
    ([(-5, 36.8), (-3, 37.1), (-1.5, 37.8)], .5, 6),
    ([(-7, 43), (-4.5, 43.1)], .45, 6),
    ([(2.6, 45), (3.2, 45.6)], .35, 12),
    ([(29.5, 37), (32, 36.8), (35, 37.4), (38, 38), (41, 38.6)], .6, 9),
    ([(32, 41.3), (36, 41), (40, 40.6), (42, 41.1)], .5, 8),
    ([(30, 39), (34, 39.2), (38, 39.5)], .3, 30),
    ([(-5.5, 57), (-4, 57.4)], .35, 8),
    ([(12.5, 50.4), (15, 50.7), (16.5, 50.2)], .3, 6),
    ([(-19.5, 64.6), (-17, 64.9)], .35, 25),
    ([(8.2, 48), (9.5, 49.5), (10.5, 50.6)], .2, 8),
    ([(34, 44.7), (35, 44.8)], .25, 5),
    ([(9.1, 41.9), (9.1, 42.6)], .4, 5),
    ([(9.2, 39.5), (9.5, 40.5)], .3, 6),
    ([(14.5, 37.8), (15, 37.8)], .4, 5),
]
elev = np.zeros((TH, TW), np.float32)
for pts, h, w in RIDGES:
    pp = [proj(*q) for q in pts]
    if len(pp) == 1:
        pp = pp * 2
    dmin = np.full((TH, TW), 1e9, np.float32)
    for (ax, ay), (bx, by) in zip(pp, pp[1:]):
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy or 1e-9
        t = np.clip(((gx - ax) * dx + (gy - ay) * dy) / L, 0, 1)
        d = np.hypot(gx - (ax + t * dx), gy - (ay + t * dy))
        dmin = np.minimum(dmin, d)
    elev = np.maximum(elev, h * np.exp(-(dmin / (w * 1.35)) ** 2))

def fbm(octaves, seed, base=6):
    r = np.random.default_rng(seed)
    out = np.zeros((TH, TW), np.float32)
    amp, tot = 1.0, 0
    for o in range(octaves):
        n = base * 2 ** o
        small = Image.fromarray((r.random((n, int(n * TW / TH))) * 255).astype(np.uint8))
        out += amp * (np.asarray(small.resize((TW, TH), Image.BICUBIC), np.float32) / 255 - .5)
        tot += amp; amp *= .55
    return out / tot

n1, n2 = fbm(7, 1), fbm(5, 2)
ridged = (1 - np.abs(fbm(6, 3, 14)) * 2.4).clip(0, 1) ** 2
elev = np.clip(elev * (.2 + 1.05 * ridged) * (1 + .8 * n1) + .07 * (n1 + .5) + .05 * ridged, 0, 1.1)

def lerp(a, b, t):
    return a + (b - a) * t[..., None]
C = lambda h: np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], np.float32)
low, hill, mtn, high, snow = C('#24401f'), C('#3d5629'), C('#5f5e3f'), C('#8a8470'), C('#cfcfc8')
taiga, tundra, dry = C('#22382f'), C('#59614f'), C('#555a2c')
e = elev
col = lerp(low, hill, np.clip(e / .3, 0, 1))
col = lerp(col, mtn, np.clip((e - .3) / .3, 0, 1))
col = lerp(col, high, np.clip((e - .6) / .25, 0, 1))
col = lerp(col, snow, np.clip((e - .95) / .25, 0, 1) * .45)
col = lerp(col, taiga, np.clip((lat - 58) / 6, 0, 1) * (1 - np.clip(e / .5, 0, 1)) * .85)
col = lerp(col, tundra, np.clip((lat - 67) / 3, 0, 1) * .8)
col = lerp(col, dry, np.clip((41 - lat) / 4, 0, 1) * .55)
col *= (1 + .10 * n2)[..., None]
# Отмывка рельефа: свет с северо-запада
ey, ex = np.gradient(elev * 30)
shade = np.clip(1 + (-ex - ey) * .3, .65, 1.3)
col *= shade[..., None]

# Море: темнее вдали от берега
blur = np.asarray(Image.fromarray((land * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(14)), np.float32) / 255
sea = lerp(C('#0c2433'), C('#1a3f52'), np.clip(blur * 1.8, 0, 1))
sea *= (1 + .05 * n2)[..., None]
lm = np.asarray(Image.fromarray((land * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(.6)), np.float32)[..., None] / 255
out = sea * (1 - lm) + col * lm
Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).save(f'{OUT}/terrain.jpg', quality=84, optimize=True)

# ---------------------------------------------------------------- сценарий «Европа 1939»
SCEN_COUNTRIES = [
    # id, название, цвет, флаг (тип, цвета)
    ('GER', 'Германский рейх', '#7d8471', ['plain', '#7d8471']),
    ('FRA', 'Франция', '#4a7fd0', ['v', '#002395', '#ffffff', '#ed2939']),
    ('ENG', 'Великобритания', '#c9444f', ['uk', '#012169', '#ffffff', '#c8102e']),
    ('IRE', 'Ирландия', '#5fb565', ['v', '#169b62', '#ffffff', '#ff883e']),
    ('SPA', 'Испания', '#e0b93a', ['h', '#aa151b', '#f1bf00', '#f1bf00', '#aa151b']),
    ('POR', 'Португалия', '#2f8f66', ['v', '#006600', '#ff0000', '#ff0000']),
    ('ITA', 'Италия', '#3fa36f', ['v', '#009246', '#ffffff', '#ce2b37']),
    ('SWI', 'Швейцария', '#d96b6b', ['swiss', '#d52b1e', '#ffffff']),
    ('SLO', 'Словакия', '#6d9fd8', ['h', '#ffffff', '#0b4ea2', '#ee1c25']),
    ('POL', 'Польша', '#e07c9b', ['h', '#ffffff', '#dc143c']),
    ('DAN', 'Вольный город Данциг', '#b9a6dc', ['plain', '#d52b1e']),
    ('LIT', 'Литва', '#cf9a35', ['h', '#fdb913', '#006a44', '#c1272d']),
    ('LAT', 'Латвия', '#a8573f', ['h', '#9e3039', '#9e3039', '#ffffff', '#9e3039', '#9e3039']),
    ('EST', 'Эстония', '#4579ad', ['h', '#0072ce', '#000000', '#ffffff']),
    ('FIN', 'Финляндия', '#dfe6ee', ['nordic', '#ffffff', '#002f6c']),
    ('SWE', 'Швеция', '#5a91d6', ['nordic', '#006aa7', '#fecc00']),
    ('NOR', 'Норвегия', '#b85a4f', ['nordic', '#ba0c2f', '#ffffff', '#00205b']),
    ('DEN', 'Дания', '#d07f60', ['nordic', '#c8102e', '#ffffff']),
    ('ICE', 'Исландия', '#86b0d8', ['nordic', '#02529c', '#ffffff', '#dc1e35']),
    ('HOL', 'Нидерланды', '#e8953f', ['h', '#ae1c28', '#ffffff', '#21468b']),
    ('BEL', 'Бельгия', '#d9b556', ['v', '#000000', '#fdda24', '#ef3340']),
    ('LUX', 'Люксембург', '#93c0e2', ['h', '#ed2939', '#ffffff', '#00a1de']),
    ('HUN', 'Венгрия', '#9cb86e', ['h', '#ce2939', '#ffffff', '#477050']),
    ('ROM', 'Румыния', '#dcc85e', ['v', '#002b7f', '#fcd116', '#ce1126']),
    ('YUG', 'Югославия', '#7385c2', ['h', '#003893', '#ffffff', '#de0000']),
    ('BUL', 'Болгария', '#80b380', ['h', '#ffffff', '#00966e', '#d62612']),
    ('GRE', 'Греция', '#74b8e0', ['plus', '#0d5eaf', '#ffffff']),
    ('TUR', 'Турция', '#c07d60', ['crescent', '#e30a17', '#ffffff']),
    ('SOV', 'СССР', '#ad4040', ['star', '#cc0000', '#ffd700']),
]
scenario = {
    'name': 'Европа 1939', 'date': 'Август 1939',
    'countries': [{'id': c, 'name': n, 'color': col, 'flag': {'type': f[0], 'colors': f[1:]}}
                  for c, n, col, f in SCEN_COUNTRIES],
    'owners': {str(by_key[c]['id']): c for c, *_ in SCEN_COUNTRIES},
}

grat = []
for lo in range(-30, 70, 10):
    grat.append('M' + 'L'.join('%.0f,%.0f' % proj(lo, la) for la in range(25, 76)))
for la in range(30, 80, 10):
    grat.append('M' + 'L'.join('%.0f,%.0f' % proj(lo, la) for lo in range(-35, 71)))

# версия карты: при изменении геометрии — новая версия и таблица соответствия (см. tools/map_versions.py)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from map_versions import register, path_to_geom
MAP_VERSION = register(OUT, {p['id']: path_to_geom(p['d']) for p in provinces},
                       'build_1939.py: Европа 1939, 1 страна = 1 провинция')
scenario['mapVersion'] = MAP_VERSION

data = {
    'mapVersion': MAP_VERSION,
    'view': [VX, VY, VW, VH], 'idScale': IDS,
    'provinces': provinces,
    'background': to_path(bg_geom.simplify(0.8, preserve_topology=True)),
    'graticule': ''.join(grat),
    'scenario': scenario,
}
with open(f'{OUT}/map_data.js', 'w', encoding='utf-8') as fh:
    fh.write('// Сгенерировано tools/build_1939.py. Границы: historical-basemaps (GPL-3.0), с правками под 1939 год.\n')
    fh.write('window.MAP_DATA = ' + json.dumps(data, ensure_ascii=False, separators=(',', ':')) + ';\n')

for fn in ['provinces.png', 'terrain.jpg', 'map_data.js']:
    print(fn, os.path.getsize(f'{OUT}/{fn}') // 1024, 'KB')
print(len(provinces), 'provinces:', ', '.join(f"{p['name']}({len(p['nb'])})" for p in provinces))
