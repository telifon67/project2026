/* Игровое время в духе Hearts of Iron IV: реальное время с паузой и скоростями.
 *
 * Время — целое число игровых часов от начала эпохи EPOCH (1 января 1900, 00:00, понедельник).
 * Дата и время суток вычисляются из него по григорианскому календарю.
 * Симуляция идёт фиксированными тиками по TICK_HOURS часов; скорость меняет только реальную длительность тика,
 * результат партии от скорости не зависит. Никаких механик, завязанных на реальное время, — только игровые часы.
 *
 * Работает и в браузере (window.GameTime), и в node (require('./game/time.js')) — для тестов tools/test_time.js.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.GameTime = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // ---------------------------------------------------------------- константы (подбирать здесь)
  const TICK_HOURS = 6;              // тик = 6 игровых часов, 4 тика в сутки
  const BASE_TICK_MS = 1000;         // скорость 1: один тик за 1000 мс (день = 4 с, месяц ≈ 2 мин, год ≈ 24 мин)
  const SPEEDS = [1, 2, 4, 8, 16];   // множители скоростей 1–5 (скорость 5: день ≈ 0,25 с, месяц ≈ 7,5 с)
  const MAX_SPEED = SPEEDS.length;   // старшая обычная скорость
  const DEBUG_SPEED = MAX_SPEED + 1; // отладочная: тики по бюджету кадра без ограничения (Shift+5), в интерфейсе её нет
  const DEBUG_BUDGET_MS = 10;        // отладочная скорость: сколько мс кадра можно тратить на тики
  const DEBUG_SAFETY_TICKS = 5000;   // и предохранитель от зависания, если часы не идут (например, в тестах)
  const FRAME_BUDGET_MS = 12;        // скорости 1–4: предел времени на тики за кадр, дальше — проседание скорости
  const MAX_CATCHUP_TICKS = 8;       // после неактивной вкладки догоняем не больше стольких тиков
  const SPEED_WINDOW_MS = 2000;      // окно измерения фактической скорости
  const LAG_RATIO = 0.9;             // фактическая скорость ниже 90% заданной — индикатор «проседает»
  const STATE_VERSION = 1;

  // ---------------------------------------------------------------- календарь
  const MONTHS_GEN = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
  const MONTHS_NOM = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь'];
  const WEEKDAYS = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];

  const isLeap = y => (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
  const daysInMonth = (y, m) => [31, isLeap(y) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1];

  // дни от 1970-01-01 по григорианскому календарю (алгоритм Г. Хиннанта days_from_civil), m = 1…12
  function daysFromCivil(y, m, d) {
    y -= m <= 2 ? 1 : 0;
    const era = Math.floor(y / 400), yoe = y - era * 400;
    const doy = Math.floor((153 * (m + (m > 2 ? -3 : 9)) + 2) / 5) + d - 1;
    const doe = yoe * 365 + Math.floor(yoe / 4) - Math.floor(yoe / 100) + doy;
    return era * 146097 + doe - 719468;
  }
  function civilFromDays(z) {
    z += 719468;
    const era = Math.floor(z / 146097), doe = z - era * 146097;
    const yoe = Math.floor((doe - Math.floor(doe / 1460) + Math.floor(doe / 36524) - Math.floor(doe / 146096)) / 365);
    const doy = doe - (365 * yoe + Math.floor(yoe / 4) - Math.floor(yoe / 100));
    const mp = Math.floor((5 * doy + 2) / 153);
    const d = doy - Math.floor((153 * mp + 2) / 5) + 1, m = mp + (mp < 10 ? 3 : -9);
    return {y: yoe + era * 400 + (m <= 2 ? 1 : 0), m, d};
  }
  const EPOCH_DAYS = daysFromCivil(1900, 1, 1);   // начало эпохи: 1 января 1900, понедельник

  // игровые часы от начала эпохи ↔ дата
  const toHours = (y, m, d, h = 0) => (daysFromCivil(y, m, d) - EPOCH_DAYS) * 24 + h;
  function dateOf(hours) {
    const day = Math.floor(hours / 24), h = hours - day * 24;
    const c = civilFromDays(day + EPOCH_DAYS);
    return {y: c.y, m: c.m, d: c.d, h, dow: ((day % 7) + 7) % 7};   // dow: 0 — понедельник
  }
  const pad = n => String(n).padStart(2, '0');
  // «06:00, 1 января 1936»
  function formatDate(hours) {
    const t = dateOf(hours);
    return `${pad(t.h)}:00, ${t.d} ${MONTHS_GEN[t.m - 1]} ${t.y}`;
  }
  const formatDay = hours => { const t = dateOf(hours); return `${t.d} ${MONTHS_GEN[t.m - 1]} ${t.y}`; };
  // дата сценария: «1 января 1936», «1936-01-01» или просто год; время — 00:00
  function parseDate(s, fallbackYear) {
    s = String(s || '').trim().toLowerCase();
    let m = s.match(/^(\d{1,2})\s+([а-яё]+)\s+(\d{3,4})/);
    if (m) { const mi = MONTHS_GEN.indexOf(m[2]) >= 0 ? MONTHS_GEN.indexOf(m[2]) : MONTHS_NOM.indexOf(m[2]);
      if (mi >= 0) return toHours(+m[3], mi + 1, Math.min(+m[1], daysInMonth(+m[3], mi + 1)) || 1); }
    m = s.match(/^(\d{3,4})-(\d{1,2})-(\d{1,2})/);
    if (m) return toHours(+m[1], +m[2], +m[3]);
    m = s.match(/(\d{4})/);
    const y = m ? +m[1] : (fallbackYear || 1936);
    return toHours(y, 1, 1);
  }

  // ---------------------------------------------------------------- генератор случайных чисел с зерном
  // mulberry32: всё состояние — одно 32-битное число (state.rng), его можно сохранить и восстановить.
  // В игровой логике только он, Math.random не используется.
  function rngNext(state) {
    let t = (state.rng = (state.rng + 0x6D2B79F5) | 0);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }
  const rngInt = (state, n) => Math.floor(rngNext(state) * n);   // 0 … n-1

  // ---------------------------------------------------------------- состояние игры
  // Отдельно от сценария: копия стран и владельцев + время + скорость + зерно.
  function createState(scen, opts = {}) {
    const start = opts.startHours !== undefined ? opts.startHours : parseDate(scen && scen.date, scen && scen.year);
    const seed = (opts.seed !== undefined ? opts.seed : 1936) >>> 0;
    return {
      version: STATE_VERSION,
      time: start, startTime: start, ticks: 0,
      speed: opts.speed || 1, paused: true,
      rngSeed: seed, rng: seed | 0,
      me: opts.me || null,
      countries: JSON.parse(JSON.stringify((scen && scen.countries) || [])),
      owners: {...((scen && scen.owners) || {})},
      provinces: JSON.parse(JSON.stringify((scen && scen.provinces) || {})),   // население, развитость, инфраструктура
      pending: [],      // приказы, отданные после начала текущего тика; применяются в начале следующего
      nextCmd: 1,
    };
  }
  const serializeState = state => JSON.stringify(state);
  function loadState(s) {
    const st = typeof s === 'string' ? JSON.parse(s) : JSON.parse(JSON.stringify(s));
    if (!st || st.version !== STATE_VERSION || !Number.isInteger(st.time)) throw new Error('Неподходящее сохранение');
    st.pending = st.pending || [];
    return st;
  }

  // ---------------------------------------------------------------- шина событий
  // События: tick (каждые 6 ч), day (00:00), dayOfMonth (00:00, с номером дня), week (понедельник 00:00),
  // month (1-е число 00:00), year (1 января 00:00). Внутри одного тика порядок всегда такой:
  // tick → day → dayOfMonth → week → month → year. Внутри события — по order, при равном — по порядку подписки.
  const EVENTS = ['tick', 'day', 'dayOfMonth', 'week', 'month', 'year'];
  function createBus() {
    const subs = Object.fromEntries(EVENTS.map(e => [e, []]));
    let seq = 0;
    function on(ev, fn, opts = {}) {
      if (!subs[ev]) throw new Error('Нет такого события: ' + ev);
      const s = {fn, order: opts.order || 0, seq: seq++, day: opts.day};
      subs[ev].push(s); subs[ev].sort((a, b) => a.order - b.order || a.seq - b.seq);
      return () => { const i = subs[ev].indexOf(s); if (i >= 0) subs[ev].splice(i, 1); };
    }
    function emit(ev, state, info) {
      for (const s of subs[ev].slice()) if (s.day === undefined || s.day === info.d) s.fn(state, info);
    }
    return {
      on,
      onTick: (fn, o) => on('tick', fn, o), onDay: (fn, o) => on('day', fn, o), onWeek: (fn, o) => on('week', fn, o),
      onMonth: (fn, o) => on('month', fn, o), onYear: (fn, o) => on('year', fn, o),
      // onDayOfMonth(n, fn): каждый месяц в день n (1…28) в 00:00 — чтобы разносить тяжёлые месячные расчёты по дням
      onDayOfMonth: (n, fn, o = {}) => { if (!(n >= 1 && n <= 28)) throw new Error('День месяца — от 1 до 28'); return on('dayOfMonth', fn, {...o, day: n}); },
      emit,
    };
  }

  // ---------------------------------------------------------------- приказы
  // Команда игрока сразу видна в интерфейсе (state.pending), а к симуляции применяется в начале следующего тика.
  const COMMANDS = {};
  const registerCommand = (type, fn) => { COMMANDS[type] = fn; };
  function issueCommand(state, type, data) {
    const cmd = {id: state.nextCmd++, type, data: data === undefined ? null : JSON.parse(JSON.stringify(data)), at: state.time};
    state.pending.push(cmd); return cmd;
  }

  // ---------------------------------------------------------------- один тик симуляции (без реального времени)
  function step(state, bus) {
    const cmds = state.pending; state.pending = [];
    for (const c of cmds) { const fn = COMMANDS[c.type]; if (fn) fn(state, c.data, c); }
    state.time += TICK_HOURS; state.ticks++;
    const t = dateOf(state.time), info = {...t, hours: state.time};
    bus.emit('tick', state, info);
    if (t.h === 0) {
      bus.emit('day', state, info);
      bus.emit('dayOfMonth', state, info);
      if (t.dow === 0) bus.emit('week', state, info);
      if (t.d === 1) bus.emit('month', state, info);
      if (t.d === 1 && t.m === 1) bus.emit('year', state, info);
    }
  }

  // ---------------------------------------------------------------- часы: реальное время → тики
  // Фиксированный шаг: накапливаем реальное время (acc) и выполняем целые тики. Отрисовка — отдельно,
  // между тиками она берёт getTickAlpha() для интерполяции.
  const tickMs = speed => BASE_TICK_MS / SPEEDS[speed - 1];
  function createClock(state, bus, opts = {}) {
    const perfNow = opts.now || (() => (typeof performance !== 'undefined' ? performance.now() : Date.now()));
    let acc = 0, last = null, alpha = 0;
    const hist = [];   // [реальное время, тиков] за окно SPEED_WINDOW_MS
    let since = null;  // начало непрерывной работы на текущей скорости
    const clock = {
      get state() { return state; },
      setState(s) { state = s; acc = 0; last = null; alpha = 0; hist.length = 0; since = null; },
      // 1…MAX_SPEED — обычные скорости; DEBUG_SPEED — только явным вызовом (скрытая клавиша)
      setSpeed(s) { s = s === DEBUG_SPEED ? s : Math.max(1, Math.min(MAX_SPEED, s | 0)); if (s !== state.speed) { state.speed = s; acc = Math.min(acc, s <= MAX_SPEED ? tickMs(s) : 0); hist.length = 0; since = null; } },
      faster() { clock.setSpeed(Math.min(MAX_SPEED, Math.min(state.speed, MAX_SPEED) + 1)); }, slower() { clock.setSpeed(Math.min(state.speed, MAX_SPEED + 1) - 1); },
      pause() { state.paused = true; last = null; hist.length = 0; since = null; },
      resume() { state.paused = false; last = null; hist.length = 0; since = null; },
      toggle() { if (state.paused) clock.resume(); else clock.pause(); },
      // вызывать раз в кадр; возвращает число выполненных тиков
      frame(now) {
        if (now === undefined) now = perfNow();
        if (state.paused) { last = null; return 0; }
        if (last === null) { last = now; if (since === null) since = now; return 0; }
        const dt = Math.max(0, now - last); last = now;
        const t0 = perfNow(); let n = 0;
        if (state.speed > MAX_SPEED) {
          // отладочная: столько тиков, сколько влезает в бюджет кадра (минимум один)
          do { step(state, bus); n++; if (state.paused) break; } while (perfNow() - t0 < DEBUG_BUDGET_MS && n < DEBUG_SAFETY_TICKS);
          alpha = 1;
        } else {
          const tm = tickMs(state.speed);
          acc = Math.min(acc + dt, tm * MAX_CATCHUP_TICKS);          // после неактивной вкладки — не больше MAX_CATCHUP_TICKS
          while (acc >= tm) {
            step(state, bus); n++; acc -= tm;
            if (state.paused) { acc = 0; break; }                    // автопауза посреди кадра
            if (!opts.noBudget && perfNow() - t0 > FRAME_BUDGET_MS) { acc = Math.min(acc, tm * .999); break; }   // не укладываемся — проседаем, не пропускаем
          }
          alpha = state.paused ? 0 : acc / tm;
        }
        hist.push([now, n]); while (hist.length && now - hist[0][0] > SPEED_WINDOW_MS) hist.shift();
        return n;
      },
      // доля прошедшего тика 0…1 — для интерполяции того, что движется между тиками
      getTickAlpha() { return alpha; },
      // фактическая скорость: тиков в секунду и во сколько раз быстрее скорости 1; lagging — ниже заданной
      actual(now) {
        if (now === undefined) now = perfNow();
        if (state.paused || !hist.length) return {tps: 0, mult: 0, lagging: false};
        const span = Math.max(1, now - Math.max(hist[0][0], since || hist[0][0]));
        const ticks = hist.reduce((a, h) => a + h[1], 0), tps = ticks * 1000 / span, mult = tps * BASE_TICK_MS / 1000;
        const target = state.speed <= MAX_SPEED ? SPEEDS[state.speed - 1] : null;
        const lagging = target !== null && span > 800 && mult < target * LAG_RATIO;
        return {tps, mult, lagging};
      },
    };
    return clock;
  }

  return {
    TICK_HOURS, BASE_TICK_MS, SPEEDS, MAX_SPEED, DEBUG_SPEED, DEBUG_BUDGET_MS, FRAME_BUDGET_MS, MAX_CATCHUP_TICKS, LAG_RATIO, EPOCH_DAYS,
    MONTHS_GEN, MONTHS_NOM, WEEKDAYS,
    isLeap, daysInMonth, toHours, dateOf, formatDate, formatDay, parseDate,
    rngNext, rngInt, createState, serializeState, loadState,
    createBus, registerCommand, issueCommand, step, tickMs, createClock,
  };
});
