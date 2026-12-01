// Telegram-бот «Финансов» как функция Supabase (Edge Function): бесплатно и без своего сервера.
// Telegram присылает каждое сообщение сюда (вебхук), функция разбирает текст и дописывает
// операцию в данные приложения функцией add_transaction из supabase/setup.sql.
//
//   350 кофе                     → расход 350 в валюте счёта по умолчанию, «Кофе»
//   1200 бат такси карта         → 1200 THB со счёта «Карта», «Такси»
//   +50000 зарплата              → доход
//   вчера 2500 ₽ запчасти Камри  → вчерашний расход в проект «Камри»
//
// Под ответом кнопки «Отменить» и «Категория». Развёртывание — в README.md рядом.
// Внешних библиотек нет: только fetch к Telegram и к Supabase.

import { buildTransaction, describe, parse, ParseError, todayIn, type Category, type Data, type Tx } from './parser.ts';

const env = (k: string, fallback = '') => Deno.env.get(k) ?? fallback;

const TG_TOKEN = env('TELEGRAM_BOT_TOKEN');
const TG_API = env('TELEGRAM_API', 'https://api.telegram.org'); // подменяется в проверках
const WEBHOOK_SECRET = env('TELEGRAM_WEBHOOK_SECRET');
// Бот личный: отвечает только этим людям (id через запятую; свой id бот подскажет на /id).
const ALLOWED = new Set(env('TELEGRAM_ALLOWED_IDS').split(',').map((s) => s.trim()).filter(Boolean));
const TIMEZONE = env('TIMEZONE', 'UTC');
const DEFAULT_ACCOUNT_ID = env('FINANCE_DEFAULT_ACCOUNT_ID') || null;
// SUPABASE_URL и SUPABASE_ANON_KEY Supabase подставляет в функцию сам; запасной ключ — публичный из js/cloud.js.
const SB_URL = env('SUPABASE_URL').replace(/\/$/, '');
const SB_KEY = env('SUPABASE_ANON_KEY') || 'sb_publishable_f3FVDulBD_ytOOyHh766cg_Dd-Ktt7D';

const HELP = [
  'Пришлите операцию одним сообщением:',
  '• <code>350 кофе</code>',
  '• <code>1200 бат такси карта</code>',
  '• <code>+50000 зарплата</code>',
  '• <code>вчера 2500 ₽ запчасти Камри</code>',
  '',
  'Сумма, затем по желанию валюта, категория, счёт, проект, дата («вчера», «28.11»). Остальные слова станут комментарием.',
].join('\n');

class FinanceError extends Error {}

// ---- Supabase: вход под отдельной учёткой бота (FINANCE_EMAIL / FINANCE_PASSWORD) ----

let session: { token: string; refresh: string; expires: number } | null = null;

async function auth(grant: 'password' | 'refresh_token', body: unknown) {
  const r = await fetch(`${SB_URL}/auth/v1/token?grant_type=${grant}`, {
    method: 'POST', headers: { apikey: SB_KEY, 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r.ok) throw new FinanceError(`Не удалось войти в Supabase: ${(await r.text()).slice(0, 200)}`);
  const j = await r.json();
  session = { token: j.access_token, refresh: j.refresh_token, expires: Date.now() + (j.expires_in - 60) * 1000 };
}

async function headers() {
  if (!session || Date.now() > session.expires) {
    try {
      if (!session) throw new Error();
      await auth('refresh_token', { refresh_token: session.refresh });
    } catch {
      await auth('password', { email: env('FINANCE_EMAIL'), password: env('FINANCE_PASSWORD') });
    }
  }
  return { apikey: SB_KEY, authorization: `Bearer ${session!.token}`, 'content-type': 'application/json' };
}

// Данные владельца, которому помогает учётка бота (bot_access в supabase/setup.sql).
async function loadData(): Promise<Data & { transactions?: Tx[] }> {
  const r = await fetch(`${SB_URL}/rest/v1/rpc/get_data`, { method: 'POST', headers: await headers(), body: '{}' });
  if (r.status === 404) throw new FinanceError('В базе нет функций для бота. Выполните supabase/setup.sql в Supabase → SQL Editor.');
  if (!r.ok) throw new FinanceError(`Не удалось прочитать данные: ${(await r.text()).slice(0, 200)}`);
  const data = await r.json();
  if (!data) throw new FinanceError('Нет данных: проверьте, что учётка бота привязана к вашей (bot_access) и что приложение хоть раз синхронизировалось.');
  return data;
}

async function rpc(name: string, args: unknown): Promise<boolean> {
  const r = await fetch(`${SB_URL}/rest/v1/rpc/${name}`, { method: 'POST', headers: await headers(), body: JSON.stringify(args) });
  if (r.status === 404) throw new FinanceError('В базе нет функций для бота. Выполните supabase/setup.sql в Supabase → SQL Editor.');
  if (!r.ok) throw new FinanceError(`Supabase ответил ошибкой: ${(await r.text()).slice(0, 200)}`);
  return (await r.json()) !== null; // null — строка не изменилась
}

// ---- Telegram ----

type Button = { text: string; callback_data: string };

async function tg(method: string, body: Record<string, unknown>) {
  const r = await fetch(`${TG_API}/bot${TG_TOKEN}/${method}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r.ok) console.warn(method, r.status, await r.text());
}

// В callback_data влезает 64 байта: «u:» + id операции (36) — с запасом.
const txKeyboard = (id: string) => ({ inline_keyboard: [[
  { text: '↩️ Отменить', callback_data: `u:${id}` },
  { text: '🏷 Категория', callback_data: `g:${id}` },
]] });

function groupsKeyboard(id: string, data: Data, type: string) {
  const groups = (data.categories ?? []).filter((c) => c.type === type && !c.parentId);
  const rows: Button[][] = [];
  groups.forEach((g, i) => {
    const b = { text: `${g.icon ?? ''} ${g.name}`.trim(), callback_data: `G:${id}:${i}` };
    if (i % 2 === 0) rows.push([b]); else rows[rows.length - 1].push(b);
  });
  rows.push([{ text: '← Назад', callback_data: `b:${id}` }]);
  return { inline_keyboard: rows };
}

function subsKeyboard(id: string, data: Data, group: Category) {
  const all = data.categories ?? [];
  const cats = [group, ...all.filter((c) => c.parentId === group.id)];
  const rows: Button[][] = cats.map((c) => [{
    text: c === group ? `${group.name} (без подкатегории)` : `${c.icon ?? ''} ${c.name}`.trim(),
    callback_data: `c:${id}:${all.indexOf(c)}`,
  }]);
  rows.push([{ text: '← Назад', callback_data: `g:${id}` }]);
  return { inline_keyboard: rows };
}

async function onMessage(msg: any) {
  const chat_id = msg.chat.id;
  const text: string = msg.text ?? '';
  if (text.startsWith('/id')) return tg('sendMessage', { chat_id, text: `Ваш Telegram id: <code>${msg.from.id}</code>`, parse_mode: 'HTML' });
  if (!ALLOWED.has(String(msg.from?.id))) return; // чужим не отвечаем
  if (!text || text.startsWith('/')) return tg('sendMessage', { chat_id, text: HELP, parse_mode: 'HTML' });

  const today = todayIn(TIMEZONE);
  try {
    const data = await loadData();
    const tx = buildTransaction(parse(text, data, today), data, DEFAULT_ACCOUNT_ID);
    if (!(await rpc('add_transaction', { tx }))) throw new FinanceError('Операция не записалась');
    const hint = tx.categoryId ? '' : '\nКатегорию не узнал — выберите кнопкой ниже.';
    await tg('sendMessage', { chat_id, text: `✅ ${describe(tx, data, today)}${hint}`, reply_markup: txKeyboard(tx.id) });
  } catch (e) {
    const known = e instanceof ParseError || e instanceof FinanceError;
    if (!known) console.error(e);
    await tg('sendMessage', { chat_id, text: `⚠️ ${known ? (e as Error).message : 'Что-то пошло не так, операция не записана.'}` });
  }
}

async function onButton(q: any) {
  const answer = (text?: string) => tg('answerCallbackQuery', { callback_query_id: q.id, text, show_alert: !!text });
  if (!ALLOWED.has(String(q.from?.id))) return answer();
  const [action, id, arg] = String(q.data).split(':');
  const where = { chat_id: q.message.chat.id, message_id: q.message.message_id };
  const today = todayIn(TIMEZONE);
  try {
    const data = await loadData();
    const tx = data.transactions?.find((t) => t.id === id);
    if (!tx) {
      await tg('editMessageReplyMarkup', { ...where, reply_markup: { inline_keyboard: [] } });
      return answer('Этой операции уже нет в приложении');
    }
    if (action === 'u') {
      await rpc('delete_transaction', { tx_id: id });
      await tg('editMessageText', { ...where, text: `❌ Отменено: ${describe(tx, data, today)}` });
    } else if (action === 'g') {
      await tg('editMessageReplyMarkup', { ...where, reply_markup: groupsKeyboard(id, data, tx.type) });
    } else if (action === 'G') {
      const groups = (data.categories ?? []).filter((c) => c.type === tx.type && !c.parentId);
      await tg('editMessageReplyMarkup', { ...where, reply_markup: subsKeyboard(id, data, groups[+arg]) });
    } else if (action === 'c') {
      const cat = (data.categories ?? [])[+arg];
      await rpc('patch_transaction', { tx_id: id, patch: { categoryId: cat.id } });
      await tg('editMessageText', { ...where, text: `✅ ${describe({ ...tx, categoryId: cat.id }, data, today)}`, reply_markup: txKeyboard(id) });
    } else if (action === 'b') {
      await tg('editMessageReplyMarkup', { ...where, reply_markup: txKeyboard(id) });
    }
    await answer();
  } catch (e) {
    console.error(e);
    await answer(e instanceof FinanceError ? e.message.slice(0, 190) : 'Что-то пошло не так');
  }
}

Deno.serve(async (req) => {
  // Секрет из setWebhook: так функцию может вызвать только Telegram.
  if (!WEBHOOK_SECRET || req.headers.get('x-telegram-bot-api-secret-token') !== WEBHOOK_SECRET) {
    return new Response('forbidden', { status: 403 });
  }
  const update = await req.json().catch(() => null);
  if (update?.message) await onMessage(update.message);
  else if (update?.callback_query) await onButton(update.callback_query);
  return new Response('ok');
});
