"""Видимая карта рельефа game/terrain.jpg по маске суши генератора провинций.

Раньше рельеф рисовал build_1939.py по маске суши world_1930 (historical-basemaps): её берега смещены
относительно Natural Earth (Кипр — на ~13 км к западу, Крым, Пелопоннес), и береговые линии провинций
не совпадали с рельефом. Теперь маска — та же суша, из которой нарезаны провинции (LAND в build_provinces.py,
уже без озёр), поэтому берега провинций и рельефа совпадают по всей карте.

Цвета, хребты и шум — как в build_1939.py (тот же процедурный рельеф), меняется только маска суши
и точность её растеризации (TS пикселей на единицу карты, сглаживание суперсэмплингом SS×SS).
"""
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

TS = 3      # пикселей terrain.jpg на единицу карты (1 ед. ≈ 6,4 км → пиксель ≈ 2,1 км)
SS = 4      # суперсэмплинг маски суши (сглаженный край без сдвига)
QUALITY = 86

RIDGES = [  # (точки lon/lat, высота 0..1, ширина в единицах карты) — как в build_1939.py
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


def _polys(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    return [q for p in getattr(g, 'geoms', []) for q in _polys(p)]


def land_mask(land, view, ts=TS, ss=SS):
    """Доля суши в каждом пикселе (0…1). Пиксель (i, j) покрывает [VX + i/ts, VX + (i+1)/ts) — как drawImage в игре."""
    VX, VY, VW, VH = view
    s = ts * ss
    img = Image.new('L', (VW * s, VH * s), 0)
    dr = ImageDraw.Draw(img)
    # в PIL центр пикселя — целые координаты, поэтому сдвиг на полпикселя
    t = lambda cs: [((x - VX) * s - .5, (y - VY) * s - .5) for x, y in cs]
    for p in sorted(_polys(land), key=lambda p: -p.area):   # крупные первыми: острова в озёрах — поверх дыр
        dr.polygon(t(p.exterior.coords), fill=255)
        for h in p.interiors:
            dr.polygon(t(h.coords), fill=0)
    small = img.resize((VW * ts, VH * ts), Image.BOX)
    return np.asarray(small, np.float32) / 255


def make(land, view, proj, unproj, path, ts=TS):
    VX, VY, VW, VH = view
    TW, TH = VW * ts, VH * ts
    land = land_mask(land, view, ts)
    gx, gy = np.meshgrid(VX + (np.arange(TW) + .5) / ts, VY + (np.arange(TH) + .5) / ts)
    lon, lat = unproj(gx, gy)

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
            tot += amp
            amp *= .55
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
    ey, ex = np.gradient(elev * 30 * 2 / ts)   # отмывка с северо-запада; градиент приведён к шагу TS=2
    shade = np.clip(1 + (-ex - ey) * .3, .65, 1.3)
    col *= shade[..., None]

    l8 = Image.fromarray((land * 255).astype(np.uint8))
    blur = np.asarray(l8.filter(ImageFilter.GaussianBlur(14 * ts / 2)), np.float32) / 255
    sea = lerp(C('#0c2433'), C('#1a3f52'), np.clip(blur * 1.8, 0, 1))
    sea *= (1 + .05 * n2)[..., None]
    lm = land[..., None]   # край уже сглажен суперсэмплингом
    out = sea * (1 - lm) + col * lm
    Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).save(path, quality=QUALITY, optimize=True)
    return land
