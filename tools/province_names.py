"""Названия провинций: game/data/province_names.json (пишет генератор) и province_names_overrides.json (правки руками).

Формат обоих файлов: {ключ провинции: {"name": "...", "region": "...", "names": {"1936": "...", "1939": "..."},
  "cx": x, "cy": y, "cities": [{"name", "pop", "x", "y", "names"?}]}}.
  name   — главный город провинции (tools/cities.py), без городов — название по региону;
  region — административная единица, из которой выросла провинция;
  names  — названия по годам сценариев (исторические — из game/data/city_names_historical.json);
  cx, cy — точка главного города (стоянка армий, значок города), ед. карты; cities — до 3 крупных городов
  (и столица страны, если она в провинции).
Ключ — стабильный: код admin-1 Natural Earth (+ «#N» для частей поделённой единицы, «@код» для островов,
«~N» при совпадении), а не номер id, поэтому правки переживают пересборку карты.

province_names_overrides.json генератор только читает и никогда не перезаписывает. В нём можно указать
любые поля, остальные берутся из сгенерированных; правки имеют приоритет.
Если при перестройке карты ключа из правок больше нет, правка переносится по таблице миграции
(старый ключ → старый id → новый id → новый ключ); что перенести не удалось — выводится списком.
Перенесённые правки генератор кладёт в tools/out/province_names_overrides.migrated.json — им можно
заменить файл правок вручную.
"""
import json, os

NAMES_JSON = 'province_names.json'
OVERRIDES_JSON = 'province_names_overrides.json'
KEYS_FILE = 'keys_v{}.json'   # game/map_history/: {id: ключ} для каждой версии карты


def dedupe_keys(final):
    """Одинаковые ключи (одна единица admin-1 в нескольких провинциях) — «~2», «~3»… по порядку id."""
    seen = {}
    for f in sorted(final, key=lambda f: f['id']):
        n = seen.get(f['key'], 0) + 1
        seen[f['key']] = n
        if n > 1:
            f['key'] = f"{f['key']}~{n}"


def generated(final, years, cities=None):
    out = {}
    for f in sorted(final, key=lambda f: f['id']):
        c = (cities or {}).get(f['id'])
        e = {'name': c['name'] if c else f['name'], 'region': (c or {}).get('region') or f.get('rname') or f['name']}
        e['names'] = dict(c['names']) if c else {str(y): f['name'] for y in years}
        if c:
            e.update(cx=c['cx'], cy=c['cy'], cities=c['cities'])
        out[f['key']] = e
    return out


def merge(gen, ov):
    """Сгенерированные названия + правки. Своё name без годов действует на все годы; names — по годам."""
    out = {}
    for k, g in gen.items():
        o = ov.get(k) or {}
        names = {y: o['name'] for y in g['names']} if 'name' in o else dict(g['names'])
        names.update({str(y): n for y, n in (o.get('names') or {}).items()})
        out[k] = {**g, **{x: v for x, v in o.items() if x not in ('name', 'region', 'names')},
                  'name': o.get('name', g['name']), 'region': o.get('region', g['region']), 'names': names}
    return out


def carry(ov, keys_now, version, game_dir, migrations):
    """Правки со старыми ключами → на ключи текущей версии. Возвращает (правки, перенесённые, потерянные)."""
    cur = set(keys_now.values())
    out = {k: v for k, v in ov.items() if k in cur}
    moved, lost = [], []
    missing = [k for k in ov if k not in cur]
    if not missing:
        return out, moved, lost
    # ищем ключ в прошлых версиях, от новой к старой, и ведём id по цепочке таблиц до текущей версии
    steps = {s['from']: s for s in (migrations or {}).get('steps', [])}
    for k in missing:
        new_key = None
        for v in range(version - 1, 0, -1):
            p = os.path.join(game_dir, 'map_history', KEYS_FILE.format(v))
            if not os.path.exists(p):
                continue
            old = {key: int(i) for i, key in json.load(open(p, encoding='utf-8')).items()}
            if k not in old:
                continue
            pid = old[k]
            for w in range(v, version):
                st = steps.get(w)
                nxt = st and st['fwd'].get(str(pid))
                if not nxt:
                    pid = None
                    break
                pid = nxt[0]
            if pid is not None and pid in keys_now:
                new_key = keys_now[pid]
            break
        if new_key and new_key not in out:
            out[new_key] = ov[k]
            moved.append((k, new_key))
        else:
            lost.append(k)
    return out, moved, lost


def build(final, years, game_dir, version, migrations, out_dir, cities=None):
    """Пишет game/data/province_names.json, ключи версии; возвращает {ключ: итоговое название по годам}."""
    data_dir = os.path.join(game_dir, 'data')
    keys_now = {f['id']: f['key'] for f in final}
    hist = os.path.join(game_dir, 'map_history')
    os.makedirs(hist, exist_ok=True)
    with open(os.path.join(hist, KEYS_FILE.format(version)), 'w', encoding='utf-8') as fh:
        json.dump({str(i): k for i, k in sorted(keys_now.items())}, fh, ensure_ascii=False, indent=0)
    gen = generated(final, years, cities)
    with open(os.path.join(data_dir, NAMES_JSON), 'w', encoding='utf-8') as fh:
        fh.write('{\n' + ',\n'.join(f'{json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}'
                                    for k, v in gen.items()) + '\n}\n')
    p = os.path.join(data_dir, OVERRIDES_JSON)
    ov0 = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}
    ov, moved, lost = carry(ov0, keys_now, version, game_dir, migrations)
    if moved:
        os.makedirs(out_dir, exist_ok=True)
        mp = os.path.join(out_dir, 'province_names_overrides.migrated.json')
        with open(mp, 'w', encoding='utf-8') as fh:
            json.dump(ov, fh, ensure_ascii=False, indent=1)
        print(f'  [названия] правок перенесено по таблице миграции: {len(moved)} (новый файл правок: {mp})')
        for a, b in moved:
            print(f'      {a} → {b}')
    if lost:
        print(f'  [названия] правки, которые не удалось перенести ({len(lost)}):')
        for k in lost:
            print(f'      {k}: {json.dumps(ov0[k], ensure_ascii=False)}')
    print(f'  [названия] {NAMES_JSON}: провинций {len(gen)}, правок применено {len([k for k in ov if k in gen])}')
    return merge(gen, ov)
