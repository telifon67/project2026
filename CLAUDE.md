Проект: браузерная глобальная стратегия в духе Age of History 2. Репозиторий: telifon67/project2026.

Структура:
- game/ — игра (index.html, map_data.js, provinces.png, terrain.jpg), чистый JS + Canvas 2D, без сборки.
- game/data/countries.json — база всех государств игры (правится руками), game/data/flags/<tag>.png — картинки флагов. game/data/subject_types.json — типы зависимости [{id, name}] (дополняется руками).
- tools/ — Python-генераторы данных карты (build_1939.py), зависимости в tools/requirements.txt.
- data_dl/ — исходные геоданные (world_1930.geojson, historical-basemaps).

Архитектура (не ломать):
- География отдельно от сценария. MAP_DATA = {view, idScale, provinces[{id,key,name,rgb,d,lx,ly,area,nb}], edges, background, graticule, countries, subjectTypes, scenario, scenarios}.
- База государств: game/data/countries.json = [{tag, name, short, color, flag}]; MAP_DATA.countries — её копия, которую генератор кладёт в map_data.js (для запуска без сервера).
- Сценарий = {name, date, mapVersion, countries[{tag, name?, short?, color?, flag?, custom?, overlord?, subjectType?}], owners{provinceId: tag}}. Страна сценария — ссылка на базу по tag; name/short/color/flag в сценарии переопределяют базу. Страны, созданные игроком, хранятся только в сценарии (custom: true, все поля). Границы стран не хранятся, а выводятся из owners. Зависимая страна: overlord — tag сюзерена из этого же сценария, subjectType — id из subject_types.json; зависимость может быть многоуровневой, циклы отбрасываются при загрузке.
- provinces.png — служебная карта ID (уникальный цвет на провинцию) для кликов.
- map_data.js и provinces.png только генерируются скриптами из tools/, руками не редактируются.

Как добавить государство в базу:
1. Добавить строку в массив game/data/countries.json: {"tag": "XXX", "name": "Полное название", "short": "Короткое", "color": "#rrggbb", "flag": {...}}. tag — уникальные 3 латинские заглавные буквы.
2. Флаг — шаблон {"type": "h"|"v"|"plain"|"nordic"|"plus"|"swiss"|"star"|"crescent"|"uk"|"czech", "colors": [...]} или картинка {"type": "img", "src": "data/flags/XXX.png"} (файл кладётся в game/data/flags/, 3:2).
3. Через сервер игра читает countries.json сразу; для запуска без сервера пересобрать map_data.js (python tools/build_provinces.py).
4. Свою страну из редактора можно перенести кнопкой «Экспорт в базу» в форме страны — она даёт готовую строку.

Правила работы:
- Перед изменениями коротко опиши план.
- Меняй только то, о чём просили; не переписывай рабочий код без причины.
- После изменений генератора делай отладочную картинку в tools/out/ и показывай её.
- Каждый законченный шаг — отдельный коммит с понятным сообщением на русском.
- Интерфейс и названия в игре на русском.
