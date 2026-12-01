import datetime as dt
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from parser import ParseError, build_transaction, describe, parse  # noqa: E402

DATA = json.loads((pathlib.Path(__file__).with_name('sample_data.json')).read_text(encoding='utf-8'))
TODAY = dt.date(2026, 12, 1)
CAT = {c['id']: c['name'] for c in DATA['categories']}
ACC = {a['id']: a['name'] for a in DATA['accounts']}


def p(text):
    return parse(text, DATA, today=TODAY)


@pytest.mark.parametrize('text, amount, cur, cat, acc, note', [
    ('350 кофе', 350, None, 'Кофе', None, ''),
    ('кофе 350', 350, None, 'Кофе', None, ''),
    ('1200 бат такси карта', 1200, 'THB', 'Такси', 'Карта', ''),
    ('1200฿ grab до аэропорта', 1200, 'THB', 'Такси', None, 'до аэропорта'),
    ('2 500 ₽ продукты', 2500, 'RUB', 'Продукты', None, ''),
    ('12,5$ netflix', 12.5, 'USD', 'Подписки и сервисы', None, ''),
    ('1.5к аптека', 1500, None, 'Аптека', None, ''),
    ('800 бензин наличные', 800, None, 'Топливо', 'Наличные', ''),
    ('450 обед с Петей', 450, None, 'Заведения', None, 'с Петей'),
    ('300 что-то непонятное', 300, None, None, None, 'что-то непонятное'),
    ('5000 руб аренда байка', 5000, 'RUB', 'Аренда байка / авто', None, ''),
    ('99 eur подарок маме', 99, 'EUR', 'Подарки', None, 'маме'),
    ('200 барбер', 200, None, 'Красота', None, ''),
])
def test_expenses(text, amount, cur, cat, acc, note):
    r = p(text)
    assert r.type == 'expense'
    assert r.amount == amount
    assert r.currency == cur
    assert CAT.get(r.category_id) == cat
    assert ACC.get(r.account_id) == acc
    assert r.note == note
    assert r.date == TODAY.isoformat()


@pytest.mark.parametrize('text, cat', [
    ('+50000 зарплата', 'Зарплата'),
    ('50000 зп', 'Зарплата'),
    ('+120 кешбэк', 'Проценты и кешбэк'),
    ('+3000 вернули за заказ', 'Возвраты'),
    ('+700', None),
])
def test_income(text, cat):
    r = p(text)
    assert r.type == 'income'
    assert CAT.get(r.category_id) == cat


def test_project_and_category():
    r = p('2500 ₽ запчасти Камри')
    assert DATA['projects'][0]['id'] == r.project_id
    assert CAT[r.category_id] == 'Ремонт и запчасти'
    assert r.note == ''


@pytest.mark.parametrize('text, date, amount', [
    ('вчера 500 продукты', '2026-11-30', 500),
    ('позавчера 500 кофе', '2026-11-29', 500),
    ('28.11 500 кофе', '2026-11-28', 500),
    ('500 кофе 28.11', '2026-11-28', 500),
    ('500 кофе 25.12', '2025-12-25', 500),  # будущая дата без года — прошлый год
    ('12.5 кофе', '2026-12-01', 12.5),  # одно число — это сумма, а не дата
])
def test_dates(text, date, amount):
    r = p(text)
    assert r.date == date
    assert r.amount == amount


@pytest.mark.parametrize('text', ['', 'кофе', '0 кофе'])
def test_errors(text):
    with pytest.raises(ParseError):
        p(text)


def test_archived_account_ignored():
    assert p('100 старый счёт').account_id is None


def test_build_default_account_and_conversion():
    # Без счёта и валюты — последний использованный счёт (Наличные, THB).
    tx = build_transaction(p('350 кофе'), DATA, now_ms=1)
    assert tx['accountId'] == 'a1' and tx['currency'] == 'THB' and tx['accountAmount'] == 350
    # Рубли без счёта — счёт в рублях.
    tx = build_transaction(p('500 ₽ кофе'), DATA, now_ms=1)
    assert tx['accountId'] == 'a2' and tx['accountAmount'] == 500
    # Баты со счёта в рублях — пересчёт по курсам из настроек.
    tx = build_transaction(p('325 бат кофе карта'), DATA, now_ms=1)
    assert tx['accountId'] == 'a2' and tx['currency'] == 'THB'
    assert tx['accountAmount'] == round(325 / 32.5 * 81, 2)
    assert tx['snap'] == DATA['settings']['rates']
    for key in ('id', 'type', 'date', 'accountId', 'amount', 'currency', 'accountAmount', 'toAccountId', 'toAmount',
                'categoryId', 'projectId', 'personId', 'note', 'snap', 'splitId', 'recurringId', 'createdAt', 'updatedAt'):
        assert key in tx


def test_describe():
    tx = build_transaction(p('1200 бат такси карта'), DATA, now_ms=1)
    tx['date'] = dt.date.today().isoformat()
    s = describe(tx, DATA)
    assert 'Транспорт › Такси' in s and '−1 200 ฿' in s and 'Карта' in s and '₽' in s
