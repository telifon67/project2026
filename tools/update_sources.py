"""Обновить исходные данные генератора в tools/sources/ (нужен интернет; сам генератор работает без него).

  python tools/update_sources.py          # скачать заново и пересобрать файлы tools/sources/*.geojson.gz

Скачивает в tools/data/ (кэш, не в git):
  - Natural Earth 10m admin-1 (провинции), populated places (населённые пункты) и lakes (озёра);
  - historical-basemaps world_1914 и world_1938.
и пишет в tools/sources/ сжатые GeoJSON только с объектами в окне карты (CLIP_LL из build_provinces.py)
и только с нужными полями. Геометрия объектов не обрезается и не округляется: генератор получает
ровно те же координаты, что из исходных файлов, и собирает ту же карту.
world_1930 (historical-basemaps) лежит в data_dl/world_1930.geojson — его читает и build_1939.py.
Источники и лицензии — tools/sources/README.md.
"""
import gzip, json, os, urllib.request
import geopandas as gpd
import shapely
from shapely.geometry import box, mapping, shape

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
SOURCES = os.path.join(HERE, 'sources')
CLIP_LL = box(-45, 25, 100, 85)   # то же окно, что CLIP_LL в build_provinces.py

NE_URL = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/10m_cultural/'
NE_EXT = ['shp', 'shx', 'dbf', 'prj', 'cpg']
NE_PHYS_URL = 'https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/10m_physical/'
NE_SETS = {
    # имя набора NE: (файл в tools/sources, поля[, адрес папки])
    'ne_10m_admin_1_states_provinces': ('ne_admin1.geojson.gz', ['adm1_code', 'name', 'name_ru', 'name_en', 'adm0_a3', 'admin']),
    'ne_10m_populated_places': ('ne_populated_places.geojson.gz',
                                ['NAME', 'NAME_RU', 'NAME_EN', 'ADM0_A3', 'ADM1NAME', 'FEATURECLA', 'POP_MAX']),
    'ne_10m_lakes': ('ne_lakes.geojson.gz', ['name', 'name_ru', 'name_en', 'featurecla', 'scalerank'], NE_PHYS_URL),
}
HB_URL = 'https://raw.githubusercontent.com/aourednik/historical-basemaps/master/geojson/'
HB_YEARS = [1914, 1938]


def fetch(url, fn):
    if os.path.exists(fn) and os.path.getsize(fn) > 0:
        return fn
    os.makedirs(os.path.dirname(fn), exist_ok=True)
    print('  скачиваю', url)
    urllib.request.urlretrieve(url, fn + '.part')
    os.replace(fn + '.part', fn)
    return fn


def write_gz(name, features, note):
    fc = {'type': 'FeatureCollection', 'note': note, 'features': features}
    path = os.path.join(SOURCES, name)
    # mtime=0 — одинаковый вход даёт побайтно одинаковый файл
    with open(path, 'wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=0, compresslevel=9) as fh:
        fh.write(json.dumps(fc, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    print(f'  {name}: объектов {len(features)}, {os.path.getsize(path) / 1e6:.1f} МБ')


def clean(v):
    return None if v is None or (isinstance(v, float) and v != v) else v


def main():
    os.makedirs(SOURCES, exist_ok=True)
    for ne, (out, cols, *url) in NE_SETS.items():
        for ext in NE_EXT:
            fetch((url[0] if url else NE_URL) + f'{ne}.{ext}', os.path.join(DATA, f'{ne}.{ext}'))
        # тот же отбор, что делал генератор: объекты, чей охват пересекает окно
        gdf = gpd.read_file(os.path.join(DATA, f'{ne}.shp'), columns=cols, bbox=CLIP_LL.bounds)
        feats = [{'type': 'Feature', 'properties': {c: clean(getattr(r, c)) for c in cols}, 'geometry': mapping(r.geometry)}
                 for r in gdf.itertuples()]
        write_gz(out, feats, f'Natural Earth {ne}, объекты в окне {CLIP_LL.bounds}')
    for y in HB_YEARS:
        fn = fetch(HB_URL + f'world_{y}.geojson', os.path.join(DATA, 'hb', f'world_{y}.geojson'))
        src = json.load(open(fn, encoding='utf-8'))['features']
        keep = [f for f in src if f['geometry'] and shapely.make_valid(shape(f['geometry'])).intersects(CLIP_LL)]
        write_gz(f'hb_world_{y}.geojson.gz', keep, f'historical-basemaps world_{y}, объекты в окне {CLIP_LL.bounds}')


if __name__ == '__main__':
    main()
