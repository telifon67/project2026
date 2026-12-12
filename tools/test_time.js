// Тесты игрового времени: node tools/test_time.js
'use strict';
const assert = require('assert');
const path = require('path');
const T = require(path.join(__dirname, '..', 'game', 'time.js'));

let ok = 0;
const test = (name, fn) => { fn(); ok++; console.log('ok:', name); };

test('календарь: переходы дат, високосный 1936, смена года', () => {
  const h = T.toHours(1936, 1, 1);
  assert.strictEqual(T.formatDate(h), '00:00, 1 января 1936');
  assert.strictEqual(T.formatDate(h + 6), '06:00, 1 января 1936');
  assert.strictEqual(T.formatDate(T.toHours(1936, 1, 31, 18) + 6), '00:00, 1 февраля 1936');
  assert.strictEqual(T.formatDate(T.toHours(1936, 2, 28, 18) + 6), '00:00, 29 февраля 1936');   // 1936 — високосный
  assert.strictEqual(T.formatDate(T.toHours(1936, 2, 29, 18) + 6), '00:00, 1 марта 1936');
  assert.strictEqual(T.formatDate(T.toHours(1937, 2, 28, 18) + 6), '00:00, 1 марта 1937');      // 1937 — нет
  assert.strictEqual(T.formatDate(T.toHours(1936, 4, 30, 18) + 6), '00:00, 1 мая 1936');
  assert.strictEqual(T.formatDate(T.toHours(1936, 12, 31, 18) + 6), '00:00, 1 января 1937');
  assert.ok(T.isLeap(1936) && !T.isLeap(1900) && T.isLeap(2000) && !T.isLeap(1939));
  assert.strictEqual(T.toHours(1937, 1, 1) - T.toHours(1936, 1, 1), 366 * 24);
  // дни недели: 1 января 1900 и 1 сентября 1939 — понедельник и пятница, 1 января 1936 — среда
  assert.strictEqual(T.dateOf(T.toHours(1900, 1, 1)).dow, 0);
  assert.strictEqual(T.dateOf(T.toHours(1936, 1, 1)).dow, 2);
  assert.strictEqual(T.dateOf(T.toHours(1939, 9, 1)).dow, 4);
  // дата сценария
  assert.strictEqual(T.parseDate('1 января 1936'), T.toHours(1936, 1, 1));
  assert.strictEqual(T.parseDate('1 сентября 1939'), T.toHours(1939, 9, 1));
  assert.strictEqual(T.parseDate('1939-09-01'), T.toHours(1939, 9, 1));
  assert.strictEqual(T.parseDate('', 1936), T.toHours(1936, 1, 1));
  // обратное преобразование на большом отрезке
  for (let d = T.toHours(1899, 1, 1); d < T.toHours(1951, 1, 1); d += 24 * 13) { const t = T.dateOf(d); assert.strictEqual(T.toHours(t.y, t.m, t.d, t.h), d); }
});

function countEvents(fromH, toH) {
  const st = T.createState({countries: [], owners: {}}, {startHours: fromH}), bus = T.createBus(), n = {tick: 0, day: 0, week: 0, month: 0, year: 0, dom15: 0};
  bus.onTick(() => n.tick++); bus.onDay(() => n.day++); bus.onWeek(() => n.week++); bus.onMonth(() => n.month++); bus.onYear(() => n.year++);
  bus.onDayOfMonth(15, () => n.dom15++);
  while (st.time < toH) T.step(st, bus);
  return n;
}
test('события за 1936 год (с 00:00 1 января до 00:00 1 января 1937)', () => {
  const n = countEvents(T.toHours(1936, 1, 1), T.toHours(1937, 1, 1));
  // первое событие — 06:00 1 января; последнее — 00:00 1 января 1937 (оно включено, 1 января 1936 00:00 — старт, не тик)
  assert.deepStrictEqual(n, {tick: 366 * 4, day: 366, week: 52, month: 12, year: 1, dom15: 12});
});

test('порядок событий в тике и порядок подписчиков', () => {
  const st = T.createState({}, {startHours: T.toHours(1936, 12, 31, 18)}), bus = T.createBus(), log = [];
  bus.onYear(() => log.push('year')); bus.onMonth(() => log.push('month'));
  bus.onDay(() => log.push('day-b')); bus.onDay(() => log.push('day-a'), {order: -1});
  bus.onTick(() => log.push('tick')); bus.onDayOfMonth(1, () => log.push('dom1'));
  T.step(st, bus);   // → 00:00 1 января 1937, пятница
  assert.deepStrictEqual(log, ['tick', 'day-a', 'day-b', 'dom1', 'month', 'year']);
});

// «партия»: подписчики меняют состояние с помощью RNG; часы гоняются поддельным реальным временем
function play(speed, realMs, frameMs, seed = 42) {
  const st = T.createState({countries: [{tag: 'A'}, {tag: 'B'}], owners: {1: 'A', 2: 'B', 3: 'A'}}, {startHours: T.toHours(1936, 1, 1), seed});
  const bus = T.createBus();
  bus.onTick(s => { s.score = (s.score || 0) + T.rngInt(s, 100); });
  bus.onDay(s => { if (T.rngNext(s) < .1) s.owners[3] = s.owners[3] === 'A' ? 'B' : 'A'; });
  bus.onMonth(s => { s.months = (s.months || 0) + 1; });
  T.registerCommand('test.add', (s, d) => { s.score += d; });
  // часы: реальное время двигаем кадрами; в отладочной скорости каждый тик «стоит» 0,05 мс, чтобы бюджет кадра кончался
  let now = 0; const clock = T.createClock(st, bus, {now: () => (speed === T.DEBUG_SPEED ? (now += .05) : now), noBudget: true});
  clock.setSpeed(speed); clock.resume();
  let issued = false;
  clock.frame(now);
  for (; now < realMs; ) { now += frameMs; clock.frame(now); if (!issued && st.ticks >= 10) { T.issueCommand(st, 'test.add', 1000); issued = true; } }
  return {st, clock};
}
test('скорость не влияет на результат: один и тот же период на скоростях 1–5', () => {
  const TICKS = 200, res = [];
  for (const sp of [1, 2, 3, 4, 5]) {
    const ms = TICKS * T.tickMs(sp);
    const {st} = play(sp, ms, 16);
    assert.ok(st.ticks >= TICKS - 1 && st.ticks <= TICKS, `скорость ${sp}: ${st.ticks} тиков`);
    res.push(st);
  }
  // догоняем до одинакового числа тиков без реального времени и сравниваем состояния
  const bus = T.createBus();
  bus.onTick(s => { s.score = (s.score || 0) + T.rngInt(s, 100); });
  bus.onDay(s => { if (T.rngNext(s) < .1) s.owners[3] = s.owners[3] === 'A' ? 'B' : 'A'; });
  bus.onMonth(s => { s.months = (s.months || 0) + 1; });
  for (const s of res) { s.speed = 0; s.paused = true; while (s.ticks < TICKS) T.step(s, bus); }
  const ref = T.serializeState(res[0]);
  for (const s of res) assert.strictEqual(T.serializeState(s), ref);
});
test('отладочная скорость и разный шаг кадров дают то же состояние', () => {
  const a = play(T.DEBUG_SPEED, 400, 16).st, b = play(1, 1e5, 33).st, c = play(3, 1e5 / 4, 7).st;
  const n = Math.min(a.ticks, b.ticks, c.ticks);
  assert.ok(n > 50, 'тиков ' + n);
  const bus = T.createBus();
  bus.onTick(s => { s.score = (s.score || 0) + T.rngInt(s, 100); });
  bus.onDay(s => { if (T.rngNext(s) < .1) s.owners[3] = s.owners[3] === 'A' ? 'B' : 'A'; });
  bus.onMonth(s => { s.months = (s.months || 0) + 1; });
  // прогоняем три состояния с одного и того же старта ровно на max тиков
  const max = Math.max(a.ticks, b.ticks, c.ticks);
  for (const s of [a, b, c]) { s.speed = 0; s.paused = true; while (s.ticks < max) T.step(s, bus); }
  assert.strictEqual(T.serializeState(a), T.serializeState(b));
  assert.strictEqual(T.serializeState(b), T.serializeState(c));
});

test('догоняние после неактивной вкладки — не больше MAX_CATCHUP_TICKS', () => {
  const st = T.createState({}, {startHours: 0}), bus = T.createBus();
  let now = 0; const clock = T.createClock(st, bus, {now: () => now, noBudget: true});
  clock.resume(); clock.frame(0);
  now = 60 * 60 * 1000;   // вкладка час в фоне
  assert.strictEqual(clock.frame(now), T.MAX_CATCHUP_TICKS);
});

test('пауза: время стоит, приказы копятся и применяются в начале следующего тика', () => {
  const st = T.createState({}, {startHours: 0}), bus = T.createBus(), seen = [];
  T.registerCommand('test.note', (s, d) => { s.notes = (s.notes || []).concat(d + '@' + s.time); });
  bus.onTick(s => seen.push((s.notes || []).length));
  let now = 0; const clock = T.createClock(st, bus, {now: () => now, noBudget: true});
  clock.frame(0); now = 5000; clock.frame(now);
  assert.strictEqual(st.ticks, 0);
  T.issueCommand(st, 'test.note', 'x');
  assert.strictEqual(st.pending.length, 1);
  clock.resume(); clock.frame(now); now += 1000; clock.frame(now);
  assert.strictEqual(st.ticks, 1);
  assert.deepStrictEqual(st.notes, ['x@0']);    // применён до шага времени, в начале тика
  assert.deepStrictEqual(seen, [1]);
  assert.strictEqual(st.pending.length, 0);
});

test('getTickAlpha между тиками', () => {
  const st = T.createState({}, {startHours: 0}), bus = T.createBus();
  let now = 0; const clock = T.createClock(st, bus, {now: () => now, noBudget: true});
  clock.resume(); clock.frame(0); now = 250; clock.frame(now);
  assert.ok(Math.abs(clock.getTickAlpha() - .25) < 1e-9);
  now = 1100; clock.frame(now);
  assert.strictEqual(st.ticks, 1); assert.ok(Math.abs(clock.getTickAlpha() - .1) < 1e-9);
});

test('RNG: детерминирован, зерно и состояние сохраняются', () => {
  const a = T.createState({}, {seed: 7}), b = T.createState({}, {seed: 7}), c = T.createState({}, {seed: 8});
  const sa = Array.from({length: 50}, () => T.rngNext(a)), sb = Array.from({length: 50}, () => T.rngNext(b)), sc = Array.from({length: 50}, () => T.rngNext(c));
  assert.deepStrictEqual(sa, sb); assert.notDeepStrictEqual(sa, sc);
  assert.ok(sa.every(x => x >= 0 && x < 1));
  const saved = T.loadState(T.serializeState(a));
  assert.strictEqual(T.rngNext(saved), T.rngNext(a));
  assert.strictEqual(saved.rngSeed, 7);
});

test('тяжёлый тик: скорость проседает, тики не пропускаются, индикатор «проседает»', () => {
  let now = 0;
  const st = T.createState({}, {startHours: 0}), bus = T.createBus();
  bus.onTick(() => { now += 200; });   // каждый тик «стоит» 200 мс — дольше, чем тик скорости 4 (125 мс)
  const clock = T.createClock(st, bus, {now: () => now});
  clock.setSpeed(4); clock.resume(); clock.frame(now);
  const t0 = st.time; let frames = 0;
  while (now < 5000) { now += 16; clock.frame(now); frames++; }
  const ticks = (st.time - t0) / T.TICK_HOURS;
  assert.strictEqual(ticks, st.ticks);                                // каждый тик выполнен целиком, время = число тиков
  assert.ok(ticks < 5000 / T.tickMs(4) * .9, 'тиков ' + ticks);    // на скорости 4 было бы 40, вышло меньше
  assert.ok(clock.actual(now).lagging);
});

test('скорости: множители ×1…×16, «+» не поднимает выше 5, отладочная только явно', () => {
  assert.deepStrictEqual(T.SPEEDS, [1, 2, 4, 8, 16]);
  assert.strictEqual(T.MAX_SPEED, 5); assert.strictEqual(T.DEBUG_SPEED, 6);
  assert.strictEqual(T.tickMs(5), 62.5);                         // день = 4 тика = 0,25 с
  assert.strictEqual(T.tickMs(5) * 4 * 30, 7500);                // месяц из 30 дней = 7,5 с
  const st = T.createState({}, {startHours: 0}), clock = T.createClock(st, T.createBus(), {now: () => 0});
  clock.setSpeed(5); clock.faster(); assert.strictEqual(st.speed, 5);
  clock.setSpeed(9); assert.strictEqual(st.speed, 5);
  clock.setSpeed(T.DEBUG_SPEED); assert.strictEqual(st.speed, 6);
  clock.slower(); assert.strictEqual(st.speed, 5);
  clock.setSpeed(T.DEBUG_SPEED); clock.faster(); assert.strictEqual(st.speed, 5);
  // скорость 5 идёт ровно ×16: за 1 с реального времени — 16 тиков
  let now = 0; const s2 = T.createState({}, {startHours: 0}), c2 = T.createClock(s2, T.createBus(), {now: () => now, noBudget: true});
  c2.setSpeed(5); c2.resume(); c2.frame(0); while (now < 1000) { now += 10; c2.frame(now); }
  assert.strictEqual(s2.ticks, 16);
});

console.log(`\nвсе тесты прошли (${ok})`);
