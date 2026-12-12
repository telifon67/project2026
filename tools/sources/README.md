# Исходные данные генератора карты

Здесь лежат исходные геоданные, из которых `tools/build_provinces.py` собирает карту. Генератор читает только эти файлы (и `data_dl/world_1930.geojson`), поэтому карта пересобирается без интернета.

Все файлы — сжатый GeoJSON (gzip). В них только объекты, чей охват пересекает окно карты `CLIP_LL` (−45…100° в. д., 25…85° с. ш.), и только нужные поля. Геометрия не обрезается и не округляется: генератор получает те же координаты, что из исходных файлов, и собирает ту же карту.

| Файл | Что это | Источник | Лицензия |
|---|---|---|---|
| `ne_admin1.geojson.gz` | Natural Earth 10m Admin 1 – States, Provinces (поля `adm1_code, name, name_ru, name_en, adm0_a3, admin`) | [naturalearthdata.com](https://www.naturalearthdata.com/), копия [nvkelso/natural-earth-vector](https://github.com/nvkelso/natural-earth-vector) `10m_cultural/ne_10m_admin_1_states_provinces` | Public domain |
| `ne_populated_places.geojson.gz` | Natural Earth 10m Populated Places (поля `NAME, NAME_RU, NAME_EN, ADM0_A3, ADM1NAME, FEATURECLA, POP_MAX`); генератор пока не использует, хранится для названий городов | там же, `10m_cultural/ne_10m_populated_places` | Public domain |
| `ne_lakes.geojson.gz` | Natural Earth 10m Lakes (поля `name, name_ru, name_en, featurecla, scalerank`): озёра от `LAKE_MIN_KM2` вырезаются из суши | там же, `10m_physical/ne_10m_lakes` | Public domain |
| `hb_world_1914.geojson.gz` | границы государств на 1914 год | [aourednik/historical-basemaps](https://github.com/aourednik/historical-basemaps) `geojson/world_1914.geojson` | GPL-3.0 |
| `hb_world_1938.geojson.gz` | границы государств на 1938 год | там же, `geojson/world_1938.geojson` | GPL-3.0 |
| `../../data_dl/world_1930.geojson` | границы на 1930 год (его читает и `build_1939.py`) | там же, `geojson/world_1930.geojson` | GPL-3.0 |

## Как обновить

Нужен интернет. Команда скачивает исходники в `tools/data/` (кэш, не в git) и заново пишет файлы этой папки:

```
python tools/update_sources.py
```

Чтобы скачать заново, удалите `tools/data/`. После обновления пересоберите карту (`python tools/build_provinces.py`). Если геометрия изменится, генератор сам заведёт новую версию карты и таблицу перевода сценариев.
