"""Разбор сообщения вроде «1200 бат такси карта» в операцию для finance-app.

Работает на правилах, без внешних сервисов. Категории, счета и проекты ищутся
по названиям из данных пользователя (то, что видно в приложении), плюс
небольшой словарь синонимов для частых слов.

Порядок разбора:
  1. «+» в начале — доход, иначе расход.
  2. Первое число — сумма: «350», «1 200», «12,5», «1.5к».
  3. Валюта рядом с суммой или отдельным словом: «₽», «руб», «бат», «$», «usd»…
  4. Дата: «вчера», «позавчера», «12.11».
  5. Счёт, проект и категория — по совпадению слов с названиями.
  6. Всё остальное — комментарий.
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import dataclass, field

# ---- валюты ----

CURRENCY_WORDS = {
    'RUB': ['₽', 'р', 'р.', 'руб', 'рубль', 'рубля', 'рублей', 'rub', 'rur'],
    'THB': ['฿', 'бат', 'бата', 'батов', 'баты', 'thb'],
    'USD': ['$', 'долл', 'доллар', 'доллара', 'долларов', 'бакс', 'бакса', 'баксов', 'usd'],
    'EUR': ['€', 'евро', 'eur'],
    'USDT': ['₮', 'usdt', 'тезер', 'тетер'],
    'KZT': ['₸', 'тенге', 'kzt'],
    'CNY': ['¥', 'юань', 'юаня', 'юаней', 'cny'],
    'GBP': ['£', 'фунт', 'фунта', 'фунтов', 'gbp'],
    'AED': ['дирхам', 'дирхама', 'дирхамов', 'aed'],
    'TRY': ['₺', 'лира', 'лиры', 'лир', 'try'],
    'VND': ['₫', 'донг', 'донга', 'донгов', 'vnd'],
    'IDR': ['rp', 'рупия', 'рупий', 'idr'],
    'GEL': ['₾', 'лари', 'gel'],
    'AMD': ['֏', 'драм', 'драма', 'драмов', 'amd'],
    'UAH': ['₴', 'грн', 'гривна', 'гривен', 'uah'],
    'BYN': ['byn', 'бел'],
    'KGS': ['сом', 'сома', 'сомов', 'kgs'],
    'JPY': ['иена', 'иены', 'иен', 'йен', 'jpy'],
    'KRW': ['₩', 'вона', 'вон', 'krw'],
}
CURRENCY_BY_WORD = {w: code for code, words in CURRENCY_WORDS.items() for w in words}
CURRENCY_SYMBOLS = {'₽': 'RUB', '฿': 'THB', '$': 'USD', '€': 'EUR', '₮': 'USDT', '₸': 'KZT',
                    '¥': 'CNY', '£': 'GBP', '₺': 'TRY', '₫': 'VND', '₾': 'GEL', '֏': 'AMD',
                    '₴': 'UAH', '₩': 'KRW'}
SYMBOL = {'RUB': '₽', 'THB': '฿', 'USD': '$', 'EUR': '€', 'USDT': '₮', 'KZT': '₸', 'CNY': '¥',
          'GBP': '£', 'TRY': '₺', 'VND': '₫', 'GEL': '₾', 'AMD': '֏', 'UAH': '₴', 'KRW': '₩'}

# ---- синонимы: слово (или его начало) → название категории в приложении ----
# Ищутся по началу слова, так что «такси», «таксист», «такси до дома» дадут «Такси».

SYNONYMS = {
    'expense': {
        'Кофе': ['кофе', 'капуч', 'латте', 'эспрессо', 'американо', 'coffee', 'starbucks'],
        'Заведения': ['кафе', 'ресторан', 'обед', 'ужин', 'завтрак', 'бар', 'пиво', 'кафешк'],
        'Готовая еда и доставка': ['доставк', 'grabfood', 'foodpanda', 'lineman', 'шаурм', 'пицц', 'роллы', 'суши'],
        'Супермаркет': ['продукт', 'супермаркет', 'магазин', '7-11', '711', 'seven', 'макро', 'makro', 'lotus', 'tops', 'bigc', 'пятёрочк', 'пятерочк', 'перекрёст', 'перекрест', 'вкусвилл'],
        'Рынок': ['рынок', 'рынке', 'фрукт', 'овощ'],
        'Вода и напитки': ['вода', 'воды', 'напит'],
        'Такси': ['такси', 'grab', 'bolt', 'uber', 'yandex', 'яндекс', 'убер', 'болт', 'грэб', 'граб'],
        'Топливо': ['бензин', 'заправк', 'топливо', 'дизель', 'солярк'],
        'Аренда байка / авто': ['байк', 'скутер', 'мотобайк', 'прокат'],
        'Общественный транспорт': ['метро', 'автобус', 'bts', 'mrt', 'электричк', 'трамва', 'троллейб'],
        'Перелёты': ['билет', 'самолёт', 'самолет', 'перелёт', 'перелет', 'авиа', 'airasia'],
        'Аренда': ['аренда', 'квартир', 'кондо', 'жильё', 'жилье'],
        'Коммунальные': ['коммунал', 'электричеств', 'свет', 'жкх'],
        'Интернет и связь': ['интернет', 'связь', 'симк', 'мобильн', 'телефон', 'ais', 'dtac', 'true'],
        'Ремонт и быт': ['ремонт', 'хозтовар', 'бытов', 'стирк', 'прачечн', 'химчистк'],
        'Аптека': ['аптек', 'лекарств', 'таблетк', 'витамин'],
        'Врачи': ['врач', 'клиник', 'больниц', 'стоматолог', 'зуб', 'анализ', 'доктор'],
        'Спорт': ['спорт', 'зал', 'фитнес', 'тренировк', 'бассейн', 'тайский бокс', 'муай'],
        'Одежда и обувь': ['одежд', 'обувь', 'кроссовк', 'футболк', 'шорты', 'джинс'],
        'Техника': ['техник', 'наушник', 'ноутбук', 'зарядк', 'iphone', 'айфон'],
        'Для дома': ['посуд', 'подушк', 'полотенц', 'для дома'],
        'Кино и события': ['кино', 'концерт', 'театр', 'выставк', 'вечеринк'],
        'Путешествия': ['отель', 'гостиниц', 'хостел', 'экскурс', 'booking', 'airbnb', 'агода', 'agoda'],
        'Хобби': ['хобби', 'игра', 'игры', 'steam'],
        'Красота': ['стрижк', 'барбер', 'парикмах', 'маникюр', 'массаж', 'салон', 'косметик'],
        'Подарки': ['подарок', 'подарк', 'цветы', 'букет'],
        'Обучение': ['курс', 'обучени', 'книга', 'книги', 'урок', 'учёба', 'учеба'],
        'Документы': ['виза', 'визы', 'документ', 'паспорт', 'нотари', 'пошлин'],
        'Банковские комиссии': ['комисси', 'банк', 'обслуживани'],
        'Подписки и сервисы': ['подписк', 'netflix', 'spotify', 'youtube', 'icloud', 'chatgpt', 'claude'],
        'Ремонт и запчасти': ['запчаст', 'сто', 'шиномонтаж', 'масло', 'автосервис', 'покрышк', 'резин'],
        'Оформление': ['оформлени', 'регистраци', 'страховк', 'осаго', 'каско'],
        'Подготовка к продаже': ['мойк', 'полировк', 'химчистка салона'],
    },
    'income': {
        'Зарплата': ['зарплат', 'зп', 'аванс', 'оклад'],
        'Подработка': ['подработк', 'фриланс', 'заказ', 'халтур'],
        'Проценты и кешбэк': ['процент', 'кешбэк', 'кэшбэк', 'кешбек', 'cashback', 'вклад', 'дивиденд'],
        'Подарки': ['подарок', 'подарил'],
        'Возвраты': ['возврат', 'вернули', 'refund'],
        'Продажа': ['продал', 'продажа', 'продажи'],
    },
}

# Слова, по которым понятно, что это доход, даже без «+».
INCOME_WORDS = ['доход', 'получил', 'получила', 'пришл', 'зарплат', 'зп', 'кешбэк', 'кэшбэк', 'вернули', 'продал']

NUMBER_RE = re.compile(r'^([+-]?)(\d[\d\s]*(?:[.,]\d+)?)\s*(к|k|тыс|тыс\.)?$', re.I)
TOKEN_RE = re.compile(r'\d[\d.,]*|[^\s\d]+')
DATE_RE = re.compile(r'^(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?$')


@dataclass
class Parsed:
    type: str  # 'expense' | 'income'
    amount: float
    currency: str | None = None
    date: str | None = None  # 'YYYY-MM-DD'
    account_id: str | None = None
    category_id: str | None = None
    project_id: str | None = None
    note: str = ''
    matched: dict = field(default_factory=dict)  # что по каким словам нашлось — для ответа и отладки


class ParseError(ValueError):
    pass


def _norm(s: str) -> str:
    return s.lower().replace('ё', 'е').strip('.,;:!?()«»"\'')


def _stem_match(word: str, name_word: str) -> bool:
    """Слово сообщения похоже на слово из названия: совпадает целиком или по началу (от 4 букв)."""
    w, n = _norm(word), _norm(name_word)
    if not w or not n:
        return False
    if w == n:
        return True
    k = min(len(w), len(n))
    return k >= 4 and (w.startswith(n[:max(4, len(n) - 2)]) or n.startswith(w[:max(4, len(w) - 2)]))


def _parse_number(s: str) -> float | None:
    m = NUMBER_RE.match(s.strip())
    if not m:
        return None
    n = float(m.group(2).replace(' ', '').replace(',', '.'))
    if m.group(3):
        n *= 1000
    return -n if m.group(1) == '-' else n


def _split(text: str) -> list[str]:
    """Отделяет знаки валют и «к» от чисел: «350₽» → ['350', '₽'], «1.5к» → ['1.5к']."""
    # «1 200» и «1 200 000» → одно число; «28.11 500» не склеиваем.
    prev = None
    while prev != text:
        prev, text = text, re.sub(r'(?<![\d.,])(\d{1,3}) (?=\d{3}(?!\d))', r'\1', text)
    for sym in CURRENCY_SYMBOLS:
        text = text.replace(sym, f' {sym} ')
    out = []
    for raw in text.split():
        m = re.match(r'^([+-]?\d[\d.,]*)(к|k|тыс\.?)?(.*)$', raw, re.I)
        if m and m.group(3):
            out.append(m.group(1) + (m.group(2) or ''))
            out.append(m.group(3))
        else:
            out.append(raw)
    return out


def _find_by_name(words: list[str], used: set[int], items: list[dict]) -> tuple[dict | None, list[int]]:
    """Ищет запись по словам названия. Подходит, если в сообщении есть все слова названия
    или хотя бы два (для длинных названий вроде «Аренда байка / авто»).
    Побеждает больше совпавших слов, при равенстве — более короткое название."""
    best, best_idx, best_len = None, [], 0
    for item in items:
        name_words = [w for w in re.split(r'[\s/]+', item.get('name', '')) if _norm(w)]
        if not name_words:
            continue
        idx = []
        for nw in name_words:
            hit = next((i for i, w in enumerate(words) if i not in used and i not in idx and _stem_match(w, nw)), None)
            if hit is not None:
                idx.append(hit)
        if len(idx) < min(len(name_words), 2):
            continue
        if len(idx) > len(best_idx) or (len(idx) == len(best_idx) and len(name_words) < best_len):
            best, best_idx, best_len = item, idx, len(name_words)
    return best, best_idx


def _find_by_synonym(words: list[str], used: set[int], tx_type: str, cats: list[dict]) -> tuple[dict | None, list[int]]:
    by_name = {}
    for c in cats:
        by_name.setdefault(_norm(c['name']), c)
    for i, w in enumerate(words):
        if i in used:
            continue
        nw = _norm(w)
        for cat_name, stems in SYNONYMS[tx_type].items():
            cat = by_name.get(_norm(cat_name))
            if not cat:
                continue
            for stem in stems:
                if ' ' in stem:
                    continue
                if nw == stem or (len(stem) >= 4 and nw.startswith(stem)):
                    return cat, [i]
    return None, []


def parse(text: str, data: dict, today: dt.date | None = None) -> Parsed:
    """text — сообщение, data — данные пользователя из finance-app (accounts, categories, projects)."""
    today = today or dt.date.today()
    text = text.strip()
    if not text:
        raise ParseError('Пустое сообщение')

    words = _split(text)
    used: set[int] = set()
    matched: dict = {}

    # Тип: «+» перед суммой или слово вроде «зарплата».
    tx_type = 'expense'
    if words[0] == '+' and len(words) > 1:
        tx_type = 'income'
        used.add(0)

    # Сумма — первое число. Если чисел несколько и одно похоже на дату «12.11», это дата.
    nums = [(i, w) for i, w in enumerate(words) if i not in used and _parse_number(w) is not None]
    date_like = [i for i, w in nums if DATE_RE.match(w) and '.' in w]
    if len(nums) > 1 and date_like:
        nums = [(i, w) for i, w in nums if i != date_like[0]]
    amount = None
    if nums:
        i, w = nums[0]
        amount = _parse_number(w)
        used.add(i)
        if w.startswith('+'):
            tx_type = 'income'
    if amount is None or amount == 0:
        raise ParseError('Не нашёл сумму. Пример: «350 кофе» или «+50000 зарплата»')
    if amount < 0:
        amount = -amount

    # Валюта.
    currency = None
    for i, w in enumerate(words):
        if i in used:
            continue
        nw = _norm(w) if w not in CURRENCY_SYMBOLS else w
        code = CURRENCY_SYMBOLS.get(w) or CURRENCY_BY_WORD.get(nw) or (w.upper() if w.upper() in CURRENCY_WORDS else None)
        if code:
            currency = code
            used.add(i)
            matched['currency'] = w
            break

    # Дата.
    date = None
    for i, w in enumerate(words):
        if i in used:
            continue
        nw = _norm(w)
        if nw == 'вчера':
            date = today - dt.timedelta(days=1)
        elif nw == 'позавчера':
            date = today - dt.timedelta(days=2)
        elif nw == 'сегодня':
            date = today
        else:
            m = DATE_RE.match(w)
            if m:
                d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
                year = int(y) + (2000 if y and len(y) == 2 else 0) if y else today.year
                try:
                    date = dt.date(year, mo, d)
                except ValueError:
                    continue
                if not y and date > today:
                    date = date.replace(year=year - 1)
        if date:
            used.add(i)
            matched['date'] = w
            break

    if tx_type == 'expense' and any(_norm(w).startswith(s) for i, w in enumerate(words) if i not in used for s in INCOME_WORDS):
        tx_type = 'income'

    # Счёт.
    accounts = [a for a in data.get('accounts', []) if not a.get('archived')]
    account, idx = _find_by_name(words, used, accounts)
    if account:
        used.update(idx)
        matched['account'] = ' '.join(words[i] for i in idx)

    # Проект.
    projects = [p for p in data.get('projects', []) if not p.get('archived')]
    project, idx = _find_by_name(words, used, projects)
    if project:
        used.update(idx)
        matched['project'] = ' '.join(words[i] for i in idx)

    # Категория: сначала по названиям (подкатегории точнее групп), потом по синонимам.
    cats = [c for c in data.get('categories', []) if c.get('type') == tx_type]
    subs = [c for c in cats if c.get('parentId')]
    groups = [c for c in cats if not c.get('parentId')]
    category, idx = _find_by_name(words, used, subs)
    if not category:
        category, idx = _find_by_name(words, used, groups)
    if not category:
        category, idx = _find_by_synonym(words, used, tx_type, cats)
    if category:
        used.update(idx)
        matched['category'] = ' '.join(words[i] for i in idx)

    note = ' '.join(w for i, w in enumerate(words) if i not in used).strip(' ,.-—')
    return Parsed(
        type=tx_type, amount=round(amount, 2), currency=currency,
        date=(date or today).isoformat(),
        account_id=account and account['id'], category_id=category and category['id'],
        project_id=project and project['id'], note=note, matched=matched,
    )


# ---- сборка операции в формате приложения (как в js/sheets.js → save) ----

def convert(amount: float, frm: str, to: str, rates: dict) -> float:
    """Курсы — сколько единиц валюты за 1 доллар, как в настройках приложения."""
    if frm == to:
        return amount
    a, b = rates.get(frm), rates.get(to)
    if not a or not b:
        raise ParseError(f'Нет курса для {frm} или {to}. Добавьте его в настройках приложения.')
    return amount / a * b


def default_account(data: dict, currency: str | None, preferred_id: str | None = None) -> dict | None:
    accounts = [a for a in data.get('accounts', []) if not a.get('archived')]
    if not accounts:
        return None
    if currency:
        same = [a for a in accounts if a.get('currency') == currency]
        for want in (preferred_id, data.get('settings', {}).get('lastAccountId')):
            hit = next((a for a in same if a['id'] == want), None)
            if hit:
                return hit
        if same:
            return same[0]
    for want in (preferred_id, data.get('settings', {}).get('lastAccountId')):
        hit = next((a for a in accounts if a['id'] == want), None)
        if hit:
            return hit
    return accounts[0]


def build_transaction(p: Parsed, data: dict, default_account_id: str | None = None, now_ms: int | None = None) -> dict:
    account = next((a for a in data.get('accounts', []) if a['id'] == p.account_id), None) \
        or default_account(data, p.currency, default_account_id)
    if not account:
        raise ParseError('В приложении нет ни одного счёта')
    currency = p.currency or account['currency']
    rates = dict(data.get('settings', {}).get('rates') or {})
    account_amount = round(convert(p.amount, currency, account['currency'], rates), 2)
    now_ms = now_ms or int(dt.datetime.now().timestamp() * 1000)
    return {
        'id': str(uuid.uuid4()),
        'type': p.type,
        'date': p.date,
        'accountId': account['id'],
        'amount': p.amount,
        'currency': currency,
        'accountAmount': account_amount,
        'toAccountId': None,
        'toAmount': None,
        'categoryId': p.category_id,
        'projectId': p.project_id,
        'personId': None,
        'note': p.note,
        'snap': rates,
        'splitId': None,
        'recurringId': None,
        'createdAt': now_ms,
        'updatedAt': now_ms,
        'source': 'telegram',
    }


def fmt_amount(n: float, cur: str) -> str:
    s = f'{n:,.2f}'.rstrip('0').rstrip('.').replace(',', ' ')
    return f'{s} {SYMBOL.get(cur, cur)}'


def describe(tx: dict, data: dict) -> str:
    """Короткое подтверждение: «☕ Кофе · −350 ฿ · Наличные»."""
    cats = {c['id']: c for c in data.get('categories', [])}
    cat = cats.get(tx.get('categoryId'))
    acc = next((a for a in data.get('accounts', []) if a['id'] == tx['accountId']), None)
    proj = next((p for p in data.get('projects', []) if p['id'] == tx.get('projectId')), None)
    if cat:
        parent = cats.get(cat.get('parentId'))
        title = f"{cat.get('icon', '')} {parent['name'] + ' › ' if parent else ''}{cat['name']}".strip()
    else:
        title = '❔ Без категории'
    sign = '+' if tx['type'] == 'income' else '−'
    parts = [title, f"{sign}{fmt_amount(tx['amount'], tx['currency'])}"]
    if acc:
        line = f"{acc.get('icon', '')} {acc['name']}".strip()
        if acc['currency'] != tx['currency']:
            line += f" ({sign}{fmt_amount(tx['accountAmount'], acc['currency'])})"
        parts.append(line)
    out = ' · '.join(parts)
    extra = []
    if proj:
        extra.append(f"проект «{proj['name']}»")
    if tx['date'] != dt.date.today().isoformat():
        extra.append(dt.date.fromisoformat(tx['date']).strftime('%d.%m.%Y'))
    if tx.get('note'):
        extra.append(f"«{tx['note']}»")
    if extra:
        out += '\n' + ', '.join(extra)
    return out
