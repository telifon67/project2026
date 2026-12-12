"""Стартовые данные провинций: население, развитость, инфраструктура (шаг 15).

Население — game/data/population_1936.json (исторические оценки): группа = владелец 1936 года (TAG) или его
владение в современной стране (TAG/ISO3); число на 1939 — та же территория. Население страны в игре — всегда
сумма её провинций, таблица нужна только здесь. Базовое (1936) население группы делится по провинциям: доля W_URBAN — пропорционально городам Natural Earth
(populated places) внутри провинции, доля W_RURAL — пропорционально площади с поправкой
на тип региона (сельское население). Округление — методом наибольших остатков, поэтому
сумма по группе совпадает с таблицей точно. На 1939 у каждой провинции — базовое население × рост группы
1936→1939 (тоже наибольшими остатками), кому бы провинция ни принадлежала в 1939.

Развитость и инфраструктура (1–10) — правдоподобные оценки по таблицам правил ниже:
база по стране + бонус индустриальных районов + бонус крупных городов + поправка региона.
Все числа — в константах этого файла, их можно править.

Ручные правки — game/data/province_stats_overrides.json по стабильному ключу провинции;
генератор их только читает.
"""
import json, math, os

# ── распределение населения ───────────────────────────────────────────────────
W_URBAN = 0.6          # доля населения страны, которая делится по городам
W_RURAL = 0.4          # доля, которая делится по площади (сельское население)
URBAN_EXP = 0.85       # вес города = pop ** URBAN_EXP (современные агломерации разрослись сильнее малых городов)
RURAL_DENSITY = {      # относительная плотность сельского населения по типу региона
    'europe': 1.0, 'mena': 0.6, 'desert': 0.05, 'sparse': 0.08,
}
ROUND_STEP = 1000      # население провинций кратно 1000, если число страны кратно 1000

# ── развитость: база по современной стране провинции (ISO3 Natural Earth) ──────
DEV_BASE = {
    'GBR': 6, 'DEU': 6, 'BEL': 6, 'NLD': 6, 'CHE': 6, 'LUX': 6,
    'FRA': 5, 'CZE': 5, 'AUT': 5, 'DNK': 5, 'SWE': 5,
    'ITA': 4, 'NOR': 4, 'FIN': 4, 'IRL': 4, 'SVN': 4, 'ISL': 4,
    'POL': 3, 'HUN': 3, 'ESP': 3, 'PRT': 3, 'EST': 3, 'LVA': 3, 'LTU': 3,
    'RUS': 3, 'UKR': 3, 'BLR': 3, 'SVK': 3, 'HRV': 3, 'MLT': 3, 'GRL': 2, 'FRO': 3, 'AND': 3,
    'ROU': 2, 'BGR': 2, 'SRB': 2, 'BIH': 2, 'MNE': 2, 'MKD': 2, 'GRC': 2, 'TUR': 2, 'CYP': 2,
    'KAZ': 2, 'GEO': 2, 'ARM': 2, 'AZE': 2, 'MDA': 2, 'ISR': 2, 'LBN': 2, 'KOS': 2,
    'ALB': 1, 'SYR': 1, 'IRQ': 1, 'JOR': 1, 'IRN': 1, 'SAU': 1, 'KWT': 1, 'EGY': 1,
    'DZA': 2, 'TUN': 2, 'MAR': 1, 'LBY': 1,
}
DEV_DEFAULT = 2

# индустриальные районы: (название, долгота, широта, радиус км, бонус в центре; к краю спадает до 0)
INDUSTRIAL = [
    ('Рур', 7.2, 51.45, 110, 4),
    ('Верхняя Силезия', 18.9, 50.3, 110, 3),
    ('Саксония', 12.9, 50.9, 120, 3),
    ('Берлин', 13.4, 52.5, 80, 2),
    ('Богемия', 14.4, 50.1, 150, 2),
    ('Донбасс', 38.0, 48.0, 180, 3),
    ('Москва', 37.6, 55.75, 180, 3),
    ('Ленинград', 30.3, 59.95, 120, 3),
    ('Урал', 60.6, 56.8, 350, 2),
    ('Баку', 49.85, 40.4, 80, 2),
    ('Мидлендс', -1.9, 52.5, 110, 3),
    ('Ланкашир и Йоркшир', -1.9, 53.7, 110, 3),
    ('Клайд', -4.25, 55.86, 80, 2),
    ('Лондон', -0.12, 51.5, 80, 2),
    ('Север Франции', 3.1, 50.5, 110, 3),
    ('Лотарингия', 6.2, 49.2, 90, 2),
    ('Париж', 2.35, 48.86, 80, 2),
    ('Валлония', 4.4, 50.45, 80, 2),
    ('Северная Италия', 8.9, 45.4, 170, 3),
    ('Каталония', 2.1, 41.4, 90, 2),
    ('Страна Басков', -2.9, 43.25, 70, 2),
    ('Днепр', 35.1, 48.0, 140, 2),
    ('Харьков', 36.25, 50.0, 90, 2),
]
# крупные города: (население агломерации Natural Earth от, бонус)
CITY_BONUS = [(3_000_000, 2), (1_000_000, 1), (400_000, 0.5)]
REGION_DEV = {'europe': 0, 'mena': 0, 'desert': -1, 'sparse': -1}

# инфраструктура = INFRA_DEV · развитость + INFRA_DENS · (1 + INFRA_LOG · log10(плотность чел./км²)) + поправка страны
INFRA_DEV, INFRA_DENS, INFRA_LOG = 0.55, 0.45, 2.0
INFRA_ADJ = {'GBR': 1, 'DEU': 1, 'BEL': 1, 'NLD': 1, 'CHE': 0.5, 'FRA': 0.5, 'DNK': 0.5,
             'RUS': -0.5, 'KAZ': -1, 'TUR': -0.5, 'ALB': -0.5}

KM2_PER_UNIT = 40.6    # площадь единицы карты² в км² (равновеликая проекция)


def clamp(v, a=1, b=10):
    return max(a, min(b, v))


def load_population(path):
    d = json.load(open(path, encoding='utf-8'))
    return d['units']


def load_overrides(path):
    if not os.path.exists(path):
        return {}
    d = json.load(open(path, encoding='utf-8'))
    return {k: v for k, v in d.items() if not k.startswith('_')}


def ov_value(ov, field, year):
    v = (ov or {}).get(field)
    if isinstance(v, dict):
        v = v.get(str(year))
    return v


def unit_of(f, year, units):
    own = f[f'owner_{year}']
    k = f'{own}/{f["country"]}'
    return k if k in units else own


def largest_remainder(total, weights, step):
    """Целые доли total (кратные step) пропорционально weights, сумма = total ровно."""
    n = len(weights)
    s = sum(weights)
    if n == 0:
        return []
    if s <= 0:
        weights, s = [1] * n, n
    q = total // step
    raw = [q * w / s for w in weights]
    base = [int(math.floor(r)) for r in raw]
    rest = q - sum(base)
    for i in sorted(range(n), key=lambda i: -(raw[i] - base[i]))[:rest]:
        base[i] += 1
    out = [b * step for b in base]
    out[max(range(n), key=lambda i: weights[i])] += total - q * step
    return out


def compute(final, city, years, proj, units, overrides, log=print):
    """city — результат cities.assign(): {id: {cx, cy, inside: [{pop, …}], …}}."""
    """Возвращает {год: {id: {population, development, infrastructure}}} и строки отчёта."""
    km = math.sqrt(KM2_PER_UNIT)
    zones = [(n, *proj(lo, la), r / km, b) for n, lo, la, r, b in INDUSTRIAL]
    inside = {f['id']: (city.get(f['id']) or {}).get('inside', []) for f in final}
    urban = {f['id']: sum(c['pop'] ** URBAN_EXP for c in inside[f['id']] if c['pop'] > 0) for f in final}
    biggest = {f['id']: max([c['pop'] for c in inside[f['id']]] or [0]) for f in final}
    rural = {f['id']: f['area'] * RURAL_DENSITY.get(f['region'], 1.0) for f in final}
    by_key = {f['key']: f for f in final}
    unknown = sorted(set(overrides) - set(by_key))
    if unknown:
        log(f'  ВНИМАНИЕ: правки данных провинций для неизвестных ключей: {", ".join(unknown)}')

    # развитость — от географии, одинакова в оба года
    dev, zone_of = {}, {}
    for f in final:
        c = city.get(f['id']) or {}
        x, y = c.get('cx', f['lx']), c.get('cy', f['ly'])
        zb, zn = 0, None
        for n, zx, zy, r, b in zones:
            d = math.hypot(x - zx, y - zy)
            if d < r and b * (1 - d / r) > zb:
                zb, zn = b * (1 - d / r), n
        cb = next((b for lim, b in CITY_BONUS if biggest[f['id']] >= lim), 0)
        v = DEV_BASE.get(f['country'], DEV_DEFAULT) + zb + cb + REGION_DEV.get(f['region'], 0)
        dev[f['id']], zone_of[f['id']] = int(clamp(round(v))), zn

    res, report = {}, []
    base_year = years[0]
    # группы — по владельцам базового года (1936): у провинции одно базовое население; в другие годы
    # оно умножается на рост своей группы (число группы в таблице на год ÷ число на базовый год)
    groups = {}
    for f in final:
        groups.setdefault(unit_of(f, base_year, units), []).append(f)
    for y in years:
        missing = sorted(u for u in groups if str(y) not in units.get(u, {}))
        if missing:
            raise SystemExit(f'Нет населения на {y} в population_1936.json для: {", ".join(missing)}')
    pop_base = None
    for y in years:
        pop = {}
        for u, fs in sorted(groups.items()):
            total = units[u][str(y)]
            # число в правке — базовое население (1939 = оно × рост); {"1939": …} фиксирует и 1939
            fixed = {f['id']: ov_value(overrides.get(f['key']), 'population', y) if pop_base is None or isinstance((overrides.get(f['key']) or {}).get('population'), dict) else None for f in fs}
            fixed = {i: int(v) for i, v in fixed.items() if v is not None}
            free = [f for f in fs if f['id'] not in fixed]
            rest = total - sum(fixed.values())
            if rest < 0 or (not free and rest):
                log(f'  ВНИМАНИЕ: {y} {u}: правки населения ({sum(fixed.values())}) не сходятся с таблицей ({total})')
                rest = max(rest, 0)
            if pop_base is None:
                su, sr = sum(urban[f['id']] for f in free), sum(rural[f['id']] for f in free)
                wu, wr = (W_URBAN, W_RURAL) if su > 0 else (0, 1)
                w = [wu * (urban[f['id']] / su if su else 0) + wr * (rural[f['id']] / sr if sr else 1 / len(free)) for f in free]
            else:
                w = [pop_base[f['id']] for f in free]   # рост пропорционален базовому населению
            step = ROUND_STEP if rest % ROUND_STEP == 0 else 1
            for f, v in zip(free, largest_remainder(rest, w, step)):
                pop[f['id']] = v
            pop.update(fixed)
            report.append((y, u, total, len(fs), sum(pop[f['id']] for f in fs)))
        if pop_base is None:
            pop_base = dict(pop)
        out = {}
        for f in final:
            i, ov = f['id'], overrides.get(f['key'])
            dens = pop[i] / (f['area'] * KM2_PER_UNIT) if f['area'] else 0
            inf = INFRA_DEV * dev[i] + INFRA_DENS * (1 + INFRA_LOG * math.log10(max(dens, 1))) + INFRA_ADJ.get(f['country'], 0)
            d = ov_value(ov, 'development', y)
            ii = ov_value(ov, 'infrastructure', y)
            out[i] = {'population': pop[i],
                      'development': int(clamp(round(d if d is not None else dev[i]))),
                      'infrastructure': int(clamp(round(ii if ii is not None else inf)))}
        res[y] = out
    return res, report, zone_of


def write_report(path, final, res, report, zone_of, units):
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('Население по странам (таблица → сумма по провинциям)\n')
        for y, u, total, n, s in report:
            fh.write(f'{y} {u:8} {units[u]["name"][:40]:40} {total:>12,} {s:>12,} провинций {n}{"" if s == total else "  НЕ СХОДИТСЯ"}\n'.replace(',', ' '))
        fh.write('\nПровинции 1936: ключ, название, население, развитость, инфраструктура, район\n')
        for f in sorted(final, key=lambda f: -res[1936][f['id']]['population']):
            r = res[1936][f['id']]
            fh.write(f'{f["key"]:16} {f["name"][:28]:28} {r["population"]:>11,} {r["development"]:>3} {r["infrastructure"]:>3}  {zone_of[f["id"]] or ""}\n'.replace(',', ' '))


# цвета режимов карты — те же, что в игре (game/index.html: POP_RAMP, DEV_RAMP)
POP_STEPS = [1, 10, 25, 50, 100, 200, 400]          # чел./км², границы ступеней
POP_RAMP = ['#fff7d9', '#fde3a3', '#fbc677', '#f59e50', '#e5713a', '#c4462e', '#922620', '#561010']
DEV_RAMP = ['#440154', '#482878', '#3e4989', '#31688e', '#26828e', '#1f9e89', '#35b779', '#6ece58', '#b5de2b', '#fde725']


def pop_color(pop, area):
    dens = pop / (area * KM2_PER_UNIT) if area else 0
    return POP_RAMP[sum(1 for s in POP_STEPS if dens >= s)]
