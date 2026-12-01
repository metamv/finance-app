"""Доступ к данным finance-app в Supabase от имени пользователя.

Бот входит по почте и паролю, как приложение, поэтому работают те же правила доступа
(каждый видит только свою строку), а секретный ключ базы не нужен.
Операции добавляются функциями add_transaction / patch_transaction / delete_transaction
из supabase/setup.sql — они меняют данные прямо в базе, одной командой.
"""
from __future__ import annotations

import time

import httpx

# Те же адрес и публичный ключ, что в js/cloud.js: они не секретные.
DEFAULT_URL = 'https://ubbrssrvwoldvcfcuesb.supabase.co'
DEFAULT_KEY = 'sb_publishable_f3FVDulBD_ytOOyHh766cg_Dd-Ktt7D'


class FinanceError(RuntimeError):
    pass


class Finance:
    def __init__(self, email: str, password: str, url: str = DEFAULT_URL, key: str = DEFAULT_KEY):
        self.url, self.key = url.rstrip('/'), key
        self.email, self.password = email, password
        self.http = httpx.AsyncClient(timeout=20)
        self.token: str | None = None
        self.refresh: str | None = None
        self.expires = 0.0
        self.user_id: str | None = None
        self._data: dict | None = None
        self._data_at = 0.0

    # ---- вход ----

    async def _auth(self, grant: str, body: dict) -> None:
        r = await self.http.post(f'{self.url}/auth/v1/token', params={'grant_type': grant},
                                 headers={'apikey': self.key}, json=body)
        if r.status_code != 200:
            raise FinanceError(f'Не удалось войти в Supabase: {r.text[:200]}')
        j = r.json()
        self.token, self.refresh = j['access_token'], j['refresh_token']
        self.expires = time.time() + j.get('expires_in', 3600) - 60
        self.user_id = j['user']['id']

    async def _headers(self) -> dict:
        if not self.token or time.time() > self.expires:
            if self.refresh:
                try:
                    await self._auth('refresh_token', {'refresh_token': self.refresh})
                except FinanceError:
                    await self._auth('password', {'email': self.email, 'password': self.password})
            else:
                await self._auth('password', {'email': self.email, 'password': self.password})
        return {'apikey': self.key, 'Authorization': f'Bearer {self.token}'}

    # ---- данные ----

    async def data(self, max_age: float = 60) -> dict:
        """Данные пользователя: счета, категории, проекты, настройки. Кешируются на max_age секунд."""
        if self._data is not None and time.time() - self._data_at < max_age:
            return self._data
        h = await self._headers()
        r = await self.http.get(f'{self.url}/rest/v1/user_data', headers=h,
                                params={'select': 'data', 'user_id': f'eq.{self.user_id}'})
        if r.status_code != 200:
            raise FinanceError(f'Не удалось прочитать данные: {r.text[:200]}')
        rows = r.json()
        if not rows:
            raise FinanceError('В облаке ещё нет данных. Откройте приложение и войдите — оно их загрузит.')
        data = rows[0]['data']
        # Для ответа боту хватает справочников, сами операции держать в памяти незачем.
        self._data = {k: data.get(k) for k in ('settings', 'accounts', 'categories', 'projects')}
        self._data['accounts'] = data.get('accounts') or []
        self._data['categories'] = data.get('categories') or []
        self._data['projects'] = data.get('projects') or []
        self._data['settings'] = data.get('settings') or {}
        self._data_at = time.time()
        return self._data

    async def _rpc(self, name: str, args: dict) -> bool:
        h = await self._headers()
        r = await self.http.post(f'{self.url}/rest/v1/rpc/{name}', headers=h, json=args)
        if r.status_code == 404:
            raise FinanceError('В базе нет функций для бота. Выполните supabase/setup.sql в Supabase → SQL Editor.')
        if r.status_code != 200:
            raise FinanceError(f'Supabase ответил ошибкой: {r.text[:200]}')
        return r.json() is not None  # null — строка не изменилась

    async def add(self, tx: dict) -> None:
        if not await self._rpc('add_transaction', {'tx': tx}):
            raise FinanceError('Операция не записалась (такая уже есть или в облаке нет данных)')

    async def patch(self, tx_id: str, patch: dict) -> bool:
        return await self._rpc('patch_transaction', {'tx_id': tx_id, 'patch': patch})

    async def delete(self, tx_id: str) -> bool:
        return await self._rpc('delete_transaction', {'tx_id': tx_id})

    async def close(self) -> None:
        await self.http.aclose()
