// Тесты разбора. Запуск: node --experimental-strip-types --test (Node 22+) или deno test.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { buildTransaction, describe, parse, ParseError, todayIn, type Data } from './parser.ts';

const DATA: Data = JSON.parse(readFileSync(new URL('./sample_data.test.json', import.meta.url), 'utf8'));
const TODAY = '2026-12-01';
const CAT = Object.fromEntries((DATA.categories ?? []).map((c) => [c.id, c.name]));
const ACC = Object.fromEntries((DATA.accounts ?? []).map((a) => [a.id, a.name]));
const p = (t: string) => parse(t, DATA, TODAY);
const name = (map: Record<string, string>, id: string | null) => (id ? map[id] : null);

const expenses: [string, number, string | null, string | null, string | null, string][] = [
  ['350 кофе', 350, null, 'Кофе', null, ''],
  ['кофе 350', 350, null, 'Кофе', null, ''],
  ['1200 бат такси карта', 1200, 'THB', 'Такси', 'Карта', ''],
  ['1200฿ grab до аэропорта', 1200, 'THB', 'Такси', null, 'до аэропорта'],
  ['2 500 ₽ продукты', 2500, 'RUB', 'Продукты', null, ''],
  ['12,5$ netflix', 12.5, 'USD', 'Подписки и сервисы', null, ''],
  ['1.5к аптека', 1500, null, 'Аптека', null, ''],
  ['800 бензин наличные', 800, null, 'Топливо', 'Наличные', ''],
  ['450 обед с Петей', 450, null, 'Заведения', null, 'с Петей'],
  ['300 что-то непонятное', 300, null, null, null, 'что-то непонятное'],
  ['5000 руб аренда байка', 5000, 'RUB', 'Аренда байка / авто', null, ''],
  ['99 eur подарок маме', 99, 'EUR', 'Подарки', null, 'маме'],
  ['200 барбер', 200, null, 'Красота', null, ''],
];
for (const [text, amount, cur, cat, acc, note] of expenses) {
  test(`расход: ${text}`, () => {
    const r = p(text);
    assert.equal(r.type, 'expense');
    assert.equal(r.amount, amount);
    assert.equal(r.currency, cur);
    assert.equal(name(CAT, r.categoryId), cat);
    assert.equal(name(ACC, r.accountId), acc);
    assert.equal(r.note, note);
    assert.equal(r.date, TODAY);
  });
}

for (const [text, cat] of [['+50000 зарплата', 'Зарплата'], ['50000 зп', 'Зарплата'], ['+120 кешбэк', 'Проценты и кешбэк'],
  ['+3000 вернули за заказ', 'Возвраты'], ['+700', null]] as const) {
  test(`доход: ${text}`, () => {
    const r = p(text);
    assert.equal(r.type, 'income');
    assert.equal(name(CAT, r.categoryId), cat);
  });
}

test('проект и категория', () => {
  const r = p('2500 ₽ запчасти Камри');
  assert.equal(r.projectId, DATA.projects![0].id);
  assert.equal(CAT[r.categoryId!], 'Ремонт и запчасти');
  assert.equal(r.note, '');
});

for (const [text, date, amount] of [
  ['вчера 500 продукты', '2026-11-30', 500],
  ['позавчера 500 кофе', '2026-11-29', 500],
  ['28.11 500 кофе', '2026-11-28', 500],
  ['500 кофе 28.11', '2026-11-28', 500],
  ['500 кофе 25.12', '2025-12-25', 500], // будущая дата без года — прошлый год
  ['12.5 кофе', '2026-12-01', 12.5], // одно число — это сумма, а не дата
] as const) {
  test(`дата: ${text}`, () => {
    const r = p(text);
    assert.equal(r.date, date);
    assert.equal(r.amount, amount);
  });
}

for (const text of ['', 'кофе', '0 кофе']) {
  test(`ошибка: «${text}»`, () => assert.throws(() => p(text), ParseError));
}

test('архивный счёт не выбирается', () => assert.equal(p('100 старый счёт').accountId, null));

test('счёт по умолчанию и пересчёт валюты', () => {
  let tx = buildTransaction(p('350 кофе'), DATA, null, 1);
  assert.deepEqual([tx.accountId, tx.currency, tx.accountAmount], ['a1', 'THB', 350]);
  tx = buildTransaction(p('500 ₽ кофе'), DATA, null, 1);
  assert.deepEqual([tx.accountId, tx.accountAmount], ['a2', 500]);
  tx = buildTransaction(p('325 бат кофе карта'), DATA, null, 1);
  assert.deepEqual([tx.accountId, tx.currency], ['a2', 'THB']);
  assert.equal(tx.accountAmount, Math.round((325 / 32.5) * 81 * 100) / 100);
  assert.deepEqual(tx.snap, DATA.settings!.rates);
});

test('текст подтверждения', () => {
  const tx = buildTransaction(p('1200 бат такси карта'), DATA, null, 1);
  const s = describe(tx, DATA, TODAY);
  assert.match(s, /Транспорт › Такси/);
  assert.match(s, /−1 200 ฿/);
  assert.match(s, /Карта \(−2 990\.77 ₽\)/);
  assert.equal(describe({ ...tx, date: '2026-11-28', note: 'до дома' }, DATA, TODAY).split('\n')[1], '28.11.2026, «до дома»');
});

test('сегодня в часовом поясе', () => {
  const t = new Date('2026-12-01T20:00:00Z');
  assert.equal(todayIn('UTC', t), '2026-12-01');
  assert.equal(todayIn('Asia/Bangkok', t), '2026-12-02');
});
