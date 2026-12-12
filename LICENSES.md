# Лицензии внешних материалов

Здесь перечислено всё внешнее, что попадает в `game/` (данные карты, шрифты, библиотеки, картинки), с источником, лицензией и требованиями. Тот же список показан в игре на экране «Авторы и источники» (кнопка «Авторы» в шапке).

## ⚠ Материалы под copyleft-лицензиями (GPL / CC-BY-SA)

| Что | Лицензия | Где в игре |
|---|---|---|
| historical-basemaps (границы государств 1914, 1930, 1938) | **GPL-3.0** | исторические границы и владельцы провинций в `game/map_data.js` (сценарии 1936 и 1939, контуры 1938–39), `game/provinces.png` |

Материалов под CC-BY-SA в игре нет.

Что это значит: `map_data.js` и `provinces.png` — производные от данных под GPL-3.0. При распространении игры (или этих файлов) нужно:
- сохранить указание авторства и ссылку на источник;
- распространять производные данные под GPL-3.0 (или совместимой лицензией) и приложить текст лицензии или ссылку на него;
- дать доступ к «исходному коду» производных данных — это генераторы `tools/` и исходники в `tools/sources/`, `data_dl/` (они лежат в репозитории).

Код самой игры (`game/index.html`, `migrate.js`) с данными только «читается», но если игра распространяется одним комплектом с этими файлами, безопаснее считать весь комплект подпадающим под GPL-3.0. Если это нежелательно, исторические границы нужно заменить источником с разрешительной лицензией.

## Данные карты

| Материал | Источник | Лицензия | Требования |
|---|---|---|---|
| Natural Earth 10m Admin 1 – States, Provinces (контуры и названия провинций) | [naturalearthdata.com](https://www.naturalearthdata.com/), копия [nvkelso/natural-earth-vector](https://github.com/nvkelso/natural-earth-vector) | Public domain | нет; авторы просят по возможности указывать «Made with Natural Earth» |
| Natural Earth 10m Populated Places (города, население, точки городов, столицы) | там же | Public domain | нет; «Made with Natural Earth» по желанию |
| Natural Earth 10m Lakes (озёра, вырезанные из суши) | там же | Public domain | нет; «Made with Natural Earth» по желанию |
| historical-basemaps `world_1914`, `world_1930`, `world_1938` (Andre Ourednik и участники) | [github.com/aourednik/historical-basemaps](https://github.com/aourednik/historical-basemaps) | **GPL-3.0** | атрибуция, copyleft (см. выше) |

Исторические названия городов (`game/data/city_names_historical.json`), исторические области (`game/data/historical_areas.json`), административное деление 1936 г. (`game/data/regions_1936.json`), названия стран, столицы и цвета (`game/data/countries.json`) составлены вручную для проекта.

## Картинки

| Файл | Происхождение | Лицензия |
|---|---|---|
| `game/terrain.jpg` | Генерируется `tools/terrain.py` (из `tools/build_provinces.py`): рельеф — вручную заданные хребты плюс процедурный шум, без внешних снимков и цифровых моделей рельефа. Маска суши и береговая линия — суша провинций (Natural Earth admin-1 без озёр Natural Earth lakes). | собственный; данные Natural Earth — public domain |
| `game/provinces.png` | Генерируется `tools/build_provinces.py` из данных выше | производная от GPL-3.0 |
| Флаги | Рисуются в игре из шаблонов `countries.json` (полосы, кресты, звезда, полумесяц); картинок флагов в `game/data/flags/` нет | собственные |

## Шрифты (`game/fonts/`)

| Шрифт | Автор | Лицензия | Требования |
|---|---|---|---|
| Russo One | Jovanny Lemonad, 2011–2012 (зарезервированное имя «Russo») | SIL Open Font License 1.1 | приложить текст лицензии (`game/fonts/OFL-RussoOne.txt`); не продавать шрифт отдельно; изменённую версию не называть «Russo» |
| PT Sans | ParaType Ltd., 2010 (зарезервированные имена «PT Sans», «ParaType») | SIL Open Font License 1.1 | приложить текст лицензии (`game/fonts/OFL-PTSans.txt`); те же условия |

OFL не распространяется на игру, в которой шрифт используется: copyleft OFL касается только самого шрифта.

## Библиотеки (`game/lib/`)

| Библиотека | Источник | Лицензия | Требования |
|---|---|---|---|
| earcut 2.2.4 (триангуляция полигонов) | [github.com/mapbox/earcut](https://github.com/mapbox/earcut), © 2016 Mapbox | ISC | сохранить строку с авторским правом и лицензией (она в начале `earcut.min.js`) |

## Генераторы (не попадают в игру)

Python-библиотеки из `tools/requirements.txt` (shapely, numpy, Pillow и др.) используются только для сборки данных и в `game/` не входят.
