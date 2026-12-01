"""Telegram-бот: записывает расходы и доходы в finance-app одним сообщением.

  350 кофе                     → расход 350 (валюта счёта по умолчанию), «Кофе»
  1200 бат такси карта         → 1200 THB, «Такси», со счёта «Карта»
  +50000 зарплата              → доход
  вчера 2500 ₽ запчасти Камри  → вчерашний расход в проект «Камри»

Под ответом кнопки «Отменить» и «Категория». Запуск: см. README.md.
"""
from __future__ import annotations

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from finance import Finance, FinanceError
from parser import ParseError, build_transaction, describe, parse

log = logging.getLogger('finance-bot')

TOKEN = os.environ['TELEGRAM_BOT_TOKEN']
# Бот личный: отвечает только этим людям (id через запятую; узнать свой id — команда /id).
ALLOWED = {int(x) for x in os.environ.get('TELEGRAM_ALLOWED_IDS', '').replace(' ', '').split(',') if x}
DEFAULT_ACCOUNT_ID = os.environ.get('FINANCE_DEFAULT_ACCOUNT_ID') or None

finance = Finance(
    email=os.environ['FINANCE_EMAIL'],
    password=os.environ['FINANCE_PASSWORD'],
    **({'url': os.environ['SUPABASE_URL']} if os.environ.get('SUPABASE_URL') else {}),
    **({'key': os.environ['SUPABASE_KEY']} if os.environ.get('SUPABASE_KEY') else {}),
)
dp = Dispatcher()

# Последние операции, записанные ботом: короткий номер → операция (для кнопок; в callback_data влезает 64 байта).
recent: dict[str, dict] = {}
counter = 0

HELP = (
    'Пришлите операцию одним сообщением:\n'
    '• <code>350 кофе</code>\n'
    '• <code>1200 бат такси карта</code>\n'
    '• <code>+50000 зарплата</code>\n'
    '• <code>вчера 2500 ₽ запчасти Камри</code>\n\n'
    'Сумма, затем по желанию валюта, категория, счёт, проект, дата («вчера», «28.11»). '
    'Остальные слова станут комментарием.'
)


def allowed(user_id: int) -> bool:
    return user_id in ALLOWED


def remember(tx: dict) -> str:
    global counter
    counter += 1
    key = str(counter)
    recent[key] = tx
    if len(recent) > 200:
        recent.pop(next(iter(recent)))
    return key


def tx_keyboard(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='↩️ Отменить', callback_data=f'u:{key}'),
        InlineKeyboardButton(text='🏷 Категория', callback_data=f'g:{key}'),
    ]])


def groups_keyboard(key: str, data: dict, tx_type: str) -> InlineKeyboardMarkup:
    groups = [c for c in data['categories'] if c.get('type') == tx_type and not c.get('parentId')]
    rows, row = [], []
    for i, g in enumerate(groups):
        row.append(InlineKeyboardButton(text=f"{g.get('icon', '')} {g['name']}".strip(), callback_data=f'G:{key}:{i}'))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text='← Назад', callback_data=f'b:{key}')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def subs_keyboard(key: str, data: dict, group: dict) -> InlineKeyboardMarkup:
    cats = [group] + [c for c in data['categories'] if c.get('parentId') == group['id']]
    rows = [[InlineKeyboardButton(text=(f"{c.get('icon', '')} {c['name']}" if c is not group else f"{group['name']} (без подкатегории)").strip(),
                                  callback_data=f"c:{key}:{data['categories'].index(c)}")] for c in cats]
    rows.append([InlineKeyboardButton(text='← Назад', callback_data=f'g:{key}')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(CommandStart())
@dp.message(Command('help'))
async def on_help(m: Message) -> None:
    if allowed(m.from_user.id):
        await m.answer(HELP, parse_mode='HTML')


@dp.message(Command('id'))
async def on_id(m: Message) -> None:
    await m.answer(f'Ваш Telegram id: <code>{m.from_user.id}</code>', parse_mode='HTML')


@dp.message(F.text & ~F.text.startswith('/'))
async def on_text(m: Message) -> None:
    if not allowed(m.from_user.id):
        return
    try:
        data = await finance.data()
        parsed = parse(m.text, data)
        tx = build_transaction(parsed, data, DEFAULT_ACCOUNT_ID)
        await finance.add(tx)
    except (ParseError, FinanceError) as e:
        await m.answer(f'⚠️ {e}')
        return
    except Exception:
        log.exception('Не удалось записать операцию')
        await m.answer('⚠️ Что-то пошло не так, операция не записана.')
        return
    key = remember(tx)
    hint = '\nКатегорию не узнал — выберите кнопкой ниже.' if not tx['categoryId'] else ''
    await m.answer(f"✅ {describe(tx, data)}{hint}", reply_markup=tx_keyboard(key))


@dp.callback_query()
async def on_button(q: CallbackQuery) -> None:
    if not allowed(q.from_user.id):
        return await q.answer()
    action, key, *rest = q.data.split(':')
    tx = recent.get(key)
    if not tx:
        return await q.answer('Эта операция уже недоступна из бота — поправьте её в приложении.', show_alert=True)
    try:
        data = await finance.data()
        if action == 'u':
            ok = await finance.delete(tx['id'])
            recent.pop(key, None)
            await q.message.edit_text(f"❌ Отменено: {describe(tx, data)}" if ok else '❌ Операции уже нет в приложении')
        elif action == 'g':
            await q.message.edit_reply_markup(reply_markup=groups_keyboard(key, data, tx['type']))
        elif action == 'G':
            groups = [c for c in data['categories'] if c.get('type') == tx['type'] and not c.get('parentId')]
            await q.message.edit_reply_markup(reply_markup=subs_keyboard(key, data, groups[int(rest[0])]))
        elif action == 'c':
            cat = data['categories'][int(rest[0])]
            if not await finance.patch(tx['id'], {'categoryId': cat['id']}):
                return await q.answer('Операции уже нет в приложении', show_alert=True)
            tx['categoryId'] = cat['id']
            await q.message.edit_text(f"✅ {describe(tx, data)}", reply_markup=tx_keyboard(key))
        elif action == 'b':
            await q.message.edit_reply_markup(reply_markup=tx_keyboard(key))
        await q.answer()
    except FinanceError as e:
        await q.answer(str(e)[:200], show_alert=True)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if not ALLOWED:
        log.warning('TELEGRAM_ALLOWED_IDS не задан — бот ничего не запишет. Узнайте свой id командой /id и задайте его.')
    await finance.data()  # проверяем вход сразу при запуске
    bot = Bot(TOKEN)
    try:
        await dp.start_polling(bot)
    finally:
        await finance.close()


if __name__ == '__main__':
    asyncio.run(main())
