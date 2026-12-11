Проект: браузерная глобальная стратегия в духе Age of History 2. Репозиторий: telifon67/project2026.

Структура:
- game/ — игра (index.html, map_data.js, provinces.png, terrain.jpg), чистый JS + Canvas 2D, без сборки.
- tools/ — Python-генераторы данных карты (build_1939.py), зависимости в tools/requirements.txt.
- data_dl/ — исходные геоданные (world_1930.geojson, historical-basemaps).

Архитектура (не ломать):
- География отдельно от сценария. MAP_DATA = {view, idScale, provinces[{id,key,name,rgb,d,lx,ly,area,nb}], background, graticule, scenario}.
- Сценарий = {name, date, countries[{id,name,color,flag}], owners{provinceId: countryId}}. Границы стран не хранятся, а выводятся из owners.
- provinces.png — служебная карта ID (уникальный цвет на провинцию) для кликов.
- map_data.js и provinces.png только генерируются скриптами из tools/, руками не редактируются.

Правила работы:
- Перед изменениями коротко опиши план.
- Меняй только то, о чём просили; не переписывай рабочий код без причины.
- После изменений генератора делай отладочную картинку в tools/out/ и показывай её.
- Каждый законченный шаг — отдельный коммит с понятным сообщением на русском.
- Интерфейс и названия в игре на русском.
