// Разбор сообщения вроде «1200 бат такси карта» в операцию для finance-app.
//
// Работает на правилах, без внешних сервисов и платных API. Категории, счета и проекты
// ищутся по названиям из данных пользователя (то, что видно в приложении), плюс
// словарь синонимов для частых слов (words.ts).
//
// Порядок разбора:
//   1. «+» в начале — доход, иначе расход.
//   2. Первое число — сумма: «350», «1 200», «12,5», «1.5к».
//   3. Валюта рядом с суммой или отдельным словом: «₽», «руб», «бат», «$», «usd»…
//   4. Дата: «вчера», «позавчера», «12.11».
//   5. Счёт, проект и категория — по совпадению слов с названиями.
//   6. Всё остальное — комментарий.

import { CURRENCY_SYMBOLS, CURRENCY_WORDS, INCOME_WORDS, SYMBOL, SYNONYMS } from './words.ts';

export type TxType = 'expense' | 'income';
export type Named = { id: string; name: string; icon?: string; archived?: boolean; [k: string]: unknown };
export type Category = Named & { type: TxType; parentId: string | null };
export type Account = Named & { currency: string };
export type Data = {
  settings?: { rates?: Record<string, number>; lastAccountId?: string | null; [k: string]: unknown };
  accounts?: Account[];
  categories?: Category[];
  projects?: Named[];
};
export type Parsed = {
  type: TxType;
  amount: number;
  currency: string | null;
  date: string; // YYYY-MM-DD
  accountId: string | null;
  categoryId: string | null;
  projectId: string | null;
  note: string;
};
export type Tx = {
  id: string; type: TxType; date: string; accountId: string; amount: number; currency: string;
  accountAmount: number; toAccountId: null; toAmount: null; categoryId: string | null;
  projectId: string | null; personId: null; note: string; snap: Record<string, number>;
  splitId: null; recurringId: null; createdAt: number; updatedAt: number; source: 'telegram';
};

export class ParseError extends Error {}

const CURRENCY_BY_WORD: Record<string, string> = {};
for (const [code, words] of Object.entries(CURRENCY_WORDS)) for (const w of words) CURRENCY_BY_WORD[w] = code;

const NUMBER_RE = /^([+-]?)(\d[\d\s]*(?:[.,]\d+)?)\s*(к|k|тыс|тыс\.)?$/i;
const DATE_RE = /^(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?$/;
const STRIP = '.,;:!?()«»"\'';

function norm(s: string): string {
  let t = s.toLowerCase().replaceAll('ё', 'е');
  let a = 0, b = t.length;
  while (a < b && STRIP.includes(t[a])) a++;
  while (b > a && STRIP.includes(t[b - 1])) b--;
  return t.slice(a, b);
}

// Слово сообщения похоже на слово из названия: совпадает целиком или по началу (от 4 букв).
function stemMatch(word: string, nameWord: string): boolean {
  const w = norm(word), n = norm(nameWord);
  if (!w || !n) return false;
  if (w === n) return true;
  const k = Math.min(w.length, n.length);
  return k >= 4 && (w.startsWith(n.slice(0, Math.max(4, n.length - 2))) || n.startsWith(w.slice(0, Math.max(4, w.length - 2))));
}

function parseNumber(s: string): number | null {
  const m = NUMBER_RE.exec(s.trim());
  if (!m) return null;
  let n = parseFloat(m[2].replace(/\s/g, '').replace(',', '.'));
  if (m[3]) n *= 1000;
  return m[1] === '-' ? -n : n;
}

// Отделяет знаки валют от чисел: «350₽» → ['350', '₽'], «1.5к» остаётся одним словом.
function split(text: string): string[] {
  // «1 200» и «1 200 000» → одно число; «28.11 500» не склеиваем.
  let prev: string | null = null;
  while (prev !== text) {
    prev = text;
    text = text.replace(/(?<![\d.,])(\d{1,3}) (?=\d{3}(?!\d))/g, '$1');
  }
  for (const sym of Object.keys(CURRENCY_SYMBOLS)) text = text.replaceAll(sym, ` ${sym} `);
  const out: string[] = [];
  for (const raw of text.split(/\s+/).filter(Boolean)) {
    const m = /^([+-]?\d[\d.,]*)(к|k|тыс\.?)?(.*)$/i.exec(raw);
    if (m && m[3]) out.push(m[1] + (m[2] ?? ''), m[3]);
    else out.push(raw);
  }
  return out;
}

// Ищет запись по словам названия. Подходит, если в сообщении есть все слова названия
// или хотя бы два (для длинных названий вроде «Аренда байка / авто»).
// Побеждает больше совпавших слов, при равенстве — более короткое название.
function findByName<T extends Named>(words: string[], used: Set<number>, items: T[]): [T | null, number[]] {
  let best: T | null = null, bestIdx: number[] = [], bestLen = 0;
  for (const item of items) {
    const nameWords = (item.name ?? '').split(/[\s/]+/).filter((w) => norm(w));
    if (!nameWords.length) continue;
    const idx: number[] = [];
    for (const nw of nameWords) {
      const hit = words.findIndex((w, i) => !used.has(i) && !idx.includes(i) && stemMatch(w, nw));
      if (hit >= 0) idx.push(hit);
    }
    if (idx.length < Math.min(nameWords.length, 2)) continue;
    if (idx.length > bestIdx.length || (idx.length === bestIdx.length && nameWords.length < bestLen)) {
      best = item; bestIdx = idx; bestLen = nameWords.length;
    }
  }
  return [best, bestIdx];
}

function findBySynonym(words: string[], used: Set<number>, type: TxType, cats: Category[]): [Category | null, number[]] {
  const byName = new Map<string, Category>();
  for (const c of cats) if (!byName.has(norm(c.name))) byName.set(norm(c.name), c);
  for (let i = 0; i < words.length; i++) {
    if (used.has(i)) continue;
    const nw = norm(words[i]);
    for (const [catName, stems] of Object.entries(SYNONYMS[type])) {
      const cat = byName.get(norm(catName));
      if (!cat) continue;
      for (const stem of stems) {
        if (stem.includes(' ')) continue;
        if (nw === stem || (stem.length >= 4 && nw.startsWith(stem))) return [cat, [i]];
      }
    }
  }
  return [null, []];
}

const iso = (d: Date) => d.toISOString().slice(0, 10);
const addDays = (isoDate: string, n: number) => {
  const d = new Date(isoDate + 'T00:00:00Z');
  d.setUTCDate(d.getUTCDate() + n);
  return iso(d);
};

/** Сегодняшняя дата 'YYYY-MM-DD' в нужном часовом поясе (функция в облаке живёт по UTC). */
export function todayIn(timeZone: string, now = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(now);
}

/** text — сообщение, data — данные пользователя из finance-app, today — 'YYYY-MM-DD'. */
export function parse(text: string, data: Data, today: string): Parsed {
  text = text.trim();
  if (!text) throw new ParseError('Пустое сообщение');

  const words = split(text);
  const used = new Set<number>();

  // Тип: «+» перед суммой или слово вроде «зарплата».
  let type: TxType = 'expense';
  if (words[0] === '+' && words.length > 1) { type = 'income'; used.add(0); }

  // Сумма — первое число. Если чисел несколько и одно похоже на дату «12.11», это дата.
  let nums = words.map((w, i) => [i, w] as const).filter(([i, w]) => !used.has(i) && parseNumber(w) !== null);
  const dateLike = nums.filter(([, w]) => DATE_RE.test(w) && w.includes('.')).map(([i]) => i);
  if (nums.length > 1 && dateLike.length) nums = nums.filter(([i]) => i !== dateLike[0]);
  let amount: number | null = null;
  if (nums.length) {
    const [i, w] = nums[0];
    amount = parseNumber(w);
    used.add(i);
    if (w.startsWith('+')) type = 'income';
  }
  if (!amount) throw new ParseError('Не нашёл сумму. Пример: «350 кофе» или «+50000 зарплата»');
  amount = Math.abs(amount);

  // Валюта.
  let currency: string | null = null;
  for (let i = 0; i < words.length; i++) {
    if (used.has(i)) continue;
    const w = words[i];
    const code = CURRENCY_SYMBOLS[w] ?? CURRENCY_BY_WORD[norm(w)] ?? (w.toUpperCase() in CURRENCY_WORDS ? w.toUpperCase() : null);
    if (code) { currency = code; used.add(i); break; }
  }

  // Дата.
  let date: string | null = null;
  for (let i = 0; i < words.length && !date; i++) {
    if (used.has(i)) continue;
    const w = words[i], nw = norm(w);
    if (nw === 'вчера') date = addDays(today, -1);
    else if (nw === 'позавчера') date = addDays(today, -2);
    else if (nw === 'сегодня') date = today;
    else {
      const m = DATE_RE.exec(w);
      if (!m) continue;
      const d = +m[1], mo = +m[2], y = m[3];
      let year = y ? +y + (y.length === 2 ? 2000 : 0) : +today.slice(0, 4);
      const check = new Date(Date.UTC(year, mo - 1, d));
      if (check.getUTCMonth() !== mo - 1 || check.getUTCDate() !== d) continue;
      date = iso(check);
      if (!y && date > today) date = `${year - 1}${date.slice(4)}`;
    }
    if (date) used.add(i);
  }

  if (type === 'expense' && words.some((w, i) => !used.has(i) && INCOME_WORDS.some((s) => norm(w).startsWith(s)))) type = 'income';

  // Счёт.
  const [account, accIdx] = findByName(words, used, (data.accounts ?? []).filter((a) => !a.archived));
  accIdx.forEach((i) => used.add(i));

  // Проект.
  const [project, projIdx] = findByName(words, used, (data.projects ?? []).filter((p) => !p.archived));
  projIdx.forEach((i) => used.add(i));

  // Категория: сначала по названиям (подкатегории точнее групп), потом по синонимам.
  const cats = (data.categories ?? []).filter((c) => c.type === type);
  let [category, catIdx] = findByName(words, used, cats.filter((c) => c.parentId));
  if (!category) [category, catIdx] = findByName(words, used, cats.filter((c) => !c.parentId));
  if (!category) [category, catIdx] = findBySynonym(words, used, type, cats);
  catIdx.forEach((i) => used.add(i));

  const note = words.filter((_, i) => !used.has(i)).join(' ').replace(/^[\s,.\-—]+|[\s,.\-—]+$/g, '');
  return {
    type, amount: round(amount), currency, date: date ?? today,
    accountId: account?.id ?? null, categoryId: category?.id ?? null, projectId: project?.id ?? null, note,
  };
}

// ---- сборка операции в формате приложения (как в js/sheets.js → save) ----

export const round = (n: number, digits = 2) => Math.round(n * 10 ** digits) / 10 ** digits;

/** Курсы — сколько единиц валюты за 1 доллар, как в настройках приложения. */
export function convert(amount: number, from: string, to: string, rates: Record<string, number>): number {
  if (from === to) return amount;
  const a = rates[from], b = rates[to];
  if (!a || !b) throw new ParseError(`Нет курса для ${from} или ${to}. Добавьте его в настройках приложения.`);
  return (amount / a) * b;
}

export function defaultAccount(data: Data, currency: string | null, preferredId: string | null = null): Account | null {
  const accounts = (data.accounts ?? []).filter((a) => !a.archived);
  if (!accounts.length) return null;
  const wanted = [preferredId, data.settings?.lastAccountId ?? null];
  if (currency) {
    const same = accounts.filter((a) => a.currency === currency);
    for (const id of wanted) { const hit = same.find((a) => a.id === id); if (hit) return hit; }
    if (same.length) return same[0];
  }
  for (const id of wanted) { const hit = accounts.find((a) => a.id === id); if (hit) return hit; }
  return accounts[0];
}

export function buildTransaction(p: Parsed, data: Data, defaultAccountId: string | null = null, nowMs = Date.now()): Tx {
  const account = (data.accounts ?? []).find((a) => a.id === p.accountId) ?? defaultAccount(data, p.currency, defaultAccountId);
  if (!account) throw new ParseError('В приложении нет ни одного счёта');
  const currency = p.currency ?? account.currency;
  const rates = { ...(data.settings?.rates ?? {}) };
  return {
    id: crypto.randomUUID(), type: p.type, date: p.date, accountId: account.id,
    amount: p.amount, currency, accountAmount: round(convert(p.amount, currency, account.currency, rates)),
    toAccountId: null, toAmount: null, categoryId: p.categoryId, projectId: p.projectId, personId: null,
    note: p.note, snap: rates, splitId: null, recurringId: null, createdAt: nowMs, updatedAt: nowMs, source: 'telegram',
  };
}

export function fmtAmount(n: number, cur: string): string {
  const s = n.toFixed(2).replace(/\.?0+$/, '').replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
  return `${s} ${SYMBOL[cur] ?? cur}`;
}

/** Короткое подтверждение: «☕ Еда вне дома › Кофе · −350 ฿ · 💵 Наличные». */
export function describe(tx: Tx, data: Data, today: string): string {
  const cats = new Map((data.categories ?? []).map((c) => [c.id, c]));
  const cat = tx.categoryId ? cats.get(tx.categoryId) : undefined;
  const acc = (data.accounts ?? []).find((a) => a.id === tx.accountId);
  const proj = (data.projects ?? []).find((p) => p.id === tx.projectId);
  let title = '❔ Без категории';
  if (cat) {
    const parent = cat.parentId ? cats.get(cat.parentId) : undefined;
    title = `${cat.icon ?? ''} ${parent ? parent.name + ' › ' : ''}${cat.name}`.trim();
  }
  const sign = tx.type === 'income' ? '+' : '−';
  const parts = [title, `${sign}${fmtAmount(tx.amount, tx.currency)}`];
  if (acc) {
    let line = `${acc.icon ?? ''} ${acc.name}`.trim();
    if (acc.currency !== tx.currency) line += ` (${sign}${fmtAmount(tx.accountAmount, acc.currency)})`;
    parts.push(line);
  }
  let out = parts.join(' · ');
  const extra: string[] = [];
  if (proj) extra.push(`проект «${proj.name}»`);
  if (tx.date !== today) extra.push(tx.date.split('-').reverse().join('.'));
  if (tx.note) extra.push(`«${tx.note}»`);
  if (extra.length) out += '\n' + extra.join(', ');
  return out;
}
