Проект: браузерная глобальная стратегия в духе Age of History 2. Репозиторий: telifon67/project2026.

Структура:
- game/ — игра (index.html, time.js, map_data.js, provinces.png, terrain.jpg), чистый JS + Canvas 2D, без сборки. Шрифты — game/fonts/, библиотеки (earcut) — game/lib/.
- game/data/countries.json — база всех государств игры (правится руками), game/data/flags/<tag>.png — картинки флагов. game/data/subject_types.json — типы зависимости [{id, name}] (дополняется руками).
- tools/ — Python-генераторы данных карты (build_provinces.py, build_1939.py), зависимости в tools/requirements.txt. Исходные данные генератора — tools/sources/ (в git), обновление — tools/update_sources.py.
- data_dl/ — исходные геоданные (world_1930.geojson, historical-basemaps).

Архитектура (не ломать):
- География отдельно от сценария. MAP_DATA = {view, idScale, provinces[{id,key,name,rgb,d,lx,ly,area,nb}], edges, background, graticule, countries, subjectTypes, provinceNames, scenario, scenarios}.
- База государств: game/data/countries.json = [{tag, name, short, capital, color, flag}] (capital — название города, не номер провинции); MAP_DATA.countries — её копия, которую генератор кладёт в map_data.js (для запуска без сервера).
- Сценарий = {name, date, mapVersion, countries[{tag, name?, short?, capital?, color?, flag?, custom?, overlord?, subjectType?}], owners{provinceId: tag}}. Страна сценария — ссылка на базу по tag; name/short/color/flag в сценарии переопределяют базу. Страны, созданные игроком, хранятся только в сценарии (custom: true, все поля). Границы стран не хранятся, а выводятся из owners. Зависимая страна: overlord — tag сюзерена из этого же сценария, subjectType — id из subject_types.json; зависимость может быть многоуровневой, циклы отбрасываются при загрузке.
- provinces.png — служебная карта ID (уникальный цвет на провинцию) для кликов.
- map_data.js и provinces.png только генерируются скриптами из tools/, руками не редактируются.

Офлайн и данные:
- Игра работает полностью офлайн: никаких запросов в интернет и внешних API. Шрифты (Russo One, PT Sans, OFL) лежат в game/fonts/ и подключены через fonts/fonts.css (@font-face), библиотеки — в game/lib/. Новые шрифты, библиотеки и картинки — только локальными файлами, без CDN. Проверка: DevTools → Network → Offline, игра выглядит и работает так же.
- Игра читает только свои файлы: map_data.js, provinces.png, terrain.jpg, data/*.json (через сервер; без сервера — копии в map_data.js).
- Генератор тоже работает без интернета: исходные данные в tools/sources/ (сжатый GeoJSON: Natural Earth admin-1 и populated places, historical-basemaps 1914 и 1938, только объекты в окне карты, геометрия не изменена) и data_dl/world_1930.geojson. Источники и лицензии — tools/sources/README.md. Скачивание — только отдельной командой python tools/update_sources.py (кэш в tools/data/, не в git).
- Названия провинций: game/data/province_names.json = {ключ: {name, region, names: {"1936": ..., "1939": ...}}} — пишет генератор (tools/province_names.py). Ручные правки — game/data/province_names_overrides.json в том же формате (любые поля); генератор его только читает и никогда не перезаписывает, правки важнее сгенерированного. Итог кладётся в MAP_DATA.provinceNames и provinces[].name; игра берёт название по году сценария (scen.year).
- Города (tools/cities.py, Natural Earth populated places): у провинции name = главный город (крупнейший внутри; нет крупных — ближайший малый; нет никаких — название региона со стороной света, список в tools/out/no_city.txt), region — регион, cx/cy — точка главного города (стоянка армий, значок), cities — до 3 крупных городов [{name, pop, x, y, names?}].
- Исторические названия городов — game/data/city_names_historical.json: [{city: NAME_EN из NE, ru, names: {"1936": ...}} или byOwner: {tag: ...}] (по владельцу в данный год). Генератор только читает; применённые и неиспользованные правила — tools/out/historical_names.txt.
- Столица: генератор находит провинцию по названию capital (если не нашёл — ошибка сборки). В игре, если провинция столицы не принадлежит стране, столица — крупнейший город страны. В редакторе — поле «Столица» в форме страны (пишет capital в сценарий).
- Ключ провинции (provinces[].key) — стабильный, не id: код admin-1 Natural Earth + «#N» (часть поделённой единицы), «@код» (остров), «~N» (совпадение). Ключи каждой версии карты — game/map_history/keys_v<N>.json. При новой версии карты правки со старыми ключами переносятся по таблице миграции (ключ → id → id → ключ), перенесённые — в tools/out/province_names_overrides.migrated.json (заменить ими файл правок вручную), потерянные генератор печатает списком. Тест: python tools/test_province_names.py.

Время и тики (game/time.js, тесты — node tools/test_time.js):
- Время — целое число игровых часов от 1 января 1900 00:00; дата вычисляется по григорианскому календарю. Партия (state) отдельно от сценария: копия стран и владельцев, время, скорость, зерно RNG (state.rng), очередь приказов. Стартует на паузе с даты сценария 00:00 после выбора страны; в редакторе время не идёт.
- Тик = TICK_HOURS = 6 игровых часов. Скорость 1 — тик за BASE_TICK_MS = 1000 мс, скорости 1–5 — множители SPEEDS = [1, 2, 4, 8, 16] (скорость 5: день ≈ 0,25 с, месяц ≈ 7,5 с). Отладочная скорость DEBUG_SPEED — тики по бюджету кадра без ограничения, только по скрытой клавише Shift+5 (деления фиолетовые), в обычном интерфейсе её нет. Все константы — в начале time.js.
- События шины (порядок в тике фиксирован): onTick (каждые 6 ч) — движение и бои; onDay (00:00) — экономика и производство; onDayOfMonth(n) — тяжёлые месячные расчёты, разнесённые по дням; onWeek (понедельник) — дипломатия и отношения; onMonth (1-е число) — население и бюджет; onYear (1 января).
- Скорость не влияет на результат: скорость меняет только реальную длительность тика. Не тянет — скорость проседает (индикатор жёлтый), тики не пропускаются.
- Никаких механик, завязанных на реальное время (setTimeout, Date.now, performance.now, частота кадров) — только игровые часы и тики. Случайность — только GT.rngNext(state)/rngInt, Math.random в игровой логике запрещён.
- Приказы игрока: GT.issueCommand(state, type, data) — сразу в state.pending (видно в интерфейсе), применяются обработчиком GT.registerCommand(type, fn) в начале следующего тика; на паузе копятся.
- Отрисовка отдельно от симуляции: всё, что движется или меняется между тиками, рисуется с интерполяцией по clock.getTickAlpha() (0…1).
- Автопауза: autoPause(reason, message) в index.html; причины и переключатели — AP_REASONS, настройки в localStorage (eu1939.autopause).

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
