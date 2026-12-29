-- 增量迁移脚本 v2：启用 BOTH 状态 + 接入期权微结构/大概率路径预测 + 重要位置预警事件表
-- 可在 Supabase Dashboard -> SQL Editor 中幂等重复执行

alter table public.ru_signals
    drop constraint if exists ru_signals_direction_check;

alter table public.ru_signals
    add constraint ru_signals_direction_check
    check (direction in ('LONG', 'SHORT', 'BOTH', 'WAIT'));

update public.ru_signals
set direction = 'BOTH'
where direction = 'WAIT'
  and (summary_text like '%多空均可%' or summary_text like '%高抛低吸%');

alter table public.ru_signals
    add column if not exists options_context jsonb not null default '{}'::jsonb,
    add column if not exists path_forecast jsonb not null default '{}'::jsonb,
    add column if not exists market_context jsonb not null default '{}'::jsonb;

create table if not exists public.ru_alert_events (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    contract text not null,
    event_key text not null,
    event_type text not null,
    severity text not null default 'INFO' check (severity in ('CRITICAL', 'HIGH', 'INFO')),
    price numeric(10, 2) not null,
    trigger_level numeric(10, 2),
    path_status text not null default '',
    message_text text not null,
    meta jsonb not null default '{}'::jsonb
);

create index if not exists idx_ru_alert_events_created_at
    on public.ru_alert_events (created_at desc);

create index if not exists idx_ru_alert_events_dedupe
    on public.ru_alert_events (contract, event_key, created_at desc);

alter table public.ru_alert_events enable row level security;

drop policy if exists "Allow anon read ru_alert_events" on public.ru_alert_events;
create policy "Allow anon read ru_alert_events"
    on public.ru_alert_events
    for select
    to anon, authenticated
    using (true);

grant select on public.ru_alert_events to anon, authenticated;
