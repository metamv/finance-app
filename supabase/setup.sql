-- Настройка облака для приложения «Финансы».
-- Выполняется один раз: Supabase → SQL Editor → вставить весь текст → Run.

-- Таблица: у каждого пользователя одна строка со всеми его данными.
create table if not exists public.user_data (
  user_id uuid primary key references auth.users (id) on delete cascade,
  data jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

-- Защита: каждый видит и меняет только свою строку.
alter table public.user_data enable row level security;

drop policy if exists "own data: read" on public.user_data;
drop policy if exists "own data: insert" on public.user_data;
drop policy if exists "own data: update" on public.user_data;

create policy "own data: read" on public.user_data
  for select using (auth.uid() = user_id);
create policy "own data: insert" on public.user_data
  for insert with check (auth.uid() = user_id);
create policy "own data: update" on public.user_data
  for update using (auth.uid() = user_id) with check (auth.uid() = user_id);

grant select, insert, update on public.user_data to authenticated;

-- Время последнего изменения ставит сервер — так часы разных устройств не мешают синхронизации.
create or replace function public.touch_updated_at() returns trigger
language plpgsql as $$
begin
  new.updated_at = now();
  return new;
end $$;

drop trigger if exists user_data_touch on public.user_data;
create trigger user_data_touch
  before insert or update on public.user_data
  for each row execute function public.touch_updated_at();

-- ---- Операции из Telegram-бота (supabase/functions/telegram-bot) ----
-- У бота своя учётная запись. Какому владельцу данных он помогает, записано в bot_access;
-- без такой записи учётка работает только со своими данными, как обычный пользователь.
-- Бот не может прочитать или перезаписать данные целиком напрямую: только справочники
-- через get_data() и по одной операции через функции ниже.
-- Функции правят список операций прямо в базе, одной командой, поэтому не мешают
-- приложению: оно увидит новую версию при следующей синхронизации и сольёт её со своими правками.
-- Чтобы добавить их к уже настроенной базе, достаточно выполнить этот блок ещё раз.

-- Учётка бота → чьи данные ведёт. Через API таблица недоступна никому (RLS без правил):
-- заполняется только здесь, в SQL Editor (см. README бота).
create table if not exists public.bot_access (
  bot_user_id uuid primary key references auth.users (id) on delete cascade,
  owner_id uuid not null references auth.users (id) on delete cascade
);
alter table public.bot_access enable row level security;
revoke all on public.bot_access from anon, authenticated;

-- Чьи данные меняет текущий вошедший: владельца из bot_access или свои.
create or replace function public.data_owner() returns uuid
language sql stable security definer set search_path = public as $$
  select coalesce((select owner_id from public.bot_access where bot_user_id = auth.uid()), auth.uid());
$$;

-- Счета, категории, проекты, настройки и операции — для разбора сообщений и кнопок бота.
create or replace function public.get_data() returns jsonb
language sql stable security definer set search_path = public as $$
  select data from public.user_data where user_id = public.data_owner();
$$;

-- Добавить операцию (если операции с таким id ещё нет).
create or replace function public.add_transaction(tx jsonb) returns timestamptz
language sql security definer set search_path = public as $$
  update public.user_data
     set data = jsonb_set(data, '{transactions}', coalesce(data->'transactions', '[]'::jsonb) || jsonb_build_array(tx))
   where user_id = public.data_owner()
     and tx ? 'id'
     and not coalesce(data->'transactions', '[]'::jsonb) @> jsonb_build_array(jsonb_build_object('id', tx->'id'))
  returning updated_at;
$$;

-- Изменить поля операции (например, категорию). updatedAt ставится заново,
-- чтобы при слиянии версий победила эта правка.
create or replace function public.patch_transaction(tx_id text, patch jsonb) returns timestamptz
language sql security definer set search_path = public as $$
  update public.user_data
     set data = jsonb_set(data, '{transactions}', coalesce((
           select jsonb_agg(
                    case when t->>'id' = tx_id
                         then t || patch || jsonb_build_object('updatedAt', (extract(epoch from now()) * 1000)::bigint)
                         else t end
                    order by n)
             from jsonb_array_elements(data->'transactions') with ordinality as e(t, n)), '[]'::jsonb))
   where user_id = public.data_owner()
     and data->'transactions' @> jsonb_build_array(jsonb_build_object('id', tx_id))
  returning updated_at;
$$;

-- Удалить операцию. Её id попадает в список удалённых, чтобы она не «воскресла» с другого устройства.
create or replace function public.delete_transaction(tx_id text) returns timestamptz
language sql security definer set search_path = public as $$
  update public.user_data
     set data = jsonb_set(
                  jsonb_set(data, '{transactions}', coalesce((
                    select jsonb_agg(t order by n)
                      from jsonb_array_elements(data->'transactions') with ordinality as e(t, n)
                     where t->>'id' is distinct from tx_id), '[]'::jsonb)),
                  '{deleted}', coalesce(data->'deleted', '[]'::jsonb) || to_jsonb(tx_id))
   where user_id = public.data_owner()
     and data->'transactions' @> jsonb_build_array(jsonb_build_object('id', tx_id))
  returning updated_at;
$$;

revoke all on function public.data_owner() from public, anon;
revoke all on function public.get_data() from public, anon;
grant execute on function public.data_owner() to authenticated;
grant execute on function public.get_data() to authenticated;
revoke all on function public.add_transaction(jsonb) from public, anon;
revoke all on function public.patch_transaction(text, jsonb) from public, anon;
revoke all on function public.delete_transaction(text) from public, anon;
grant execute on function public.add_transaction(jsonb) to authenticated;
grant execute on function public.patch_transaction(text, jsonb) to authenticated;
grant execute on function public.delete_transaction(text) to authenticated;
