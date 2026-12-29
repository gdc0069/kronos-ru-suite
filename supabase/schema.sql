-- Kronos RU 天然橡胶主力合约信号表（Supabase PostgreSQL）
-- 在 Supabase Dashboard -> SQL Editor 中直接执行本脚本

create table if not exists public.ru_signals (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    bar_time text not null,                     -- 最新一根已收盘 K 线时间（北京时间）
    contract text not null,                     -- 真实主力合约代码，例如 SHFE.ru2705
    timeframe text not null default '1H',       -- 周期：1H / 1D
    mode text not null default 'intraday',      -- intraday(盘中异动) / review(收盘复盘) / manual

    direction text not null check (direction in ('LONG', 'SHORT', 'BOTH', 'WAIT')),
    confidence integer not null default 50 check (confidence >= 0 and confidence <= 100),
    last_price numeric(10, 2) not null,

    entry_low numeric(10, 2),
    entry_high numeric(10, 2),
    stop_loss numeric(10, 2),
    tp1 numeric(10, 2),
    tp2 numeric(10, 2),
    rr_ratio numeric(6, 2),

    r1 numeric(10, 2),
    r2 numeric(10, 2),
    s1 numeric(10, 2),
    s2 numeric(10, 2),

    donchian_signal text not null default 'NONE', -- BREAK_UP / BREAK_DOWN / NONE
    oi_change numeric(12, 2),                     -- 最新持仓量变化（手）
    oi_change_pct numeric(8, 3),                  -- 近 5 根持仓变化率（%）
    vol_ratio numeric(8, 2),                      -- 量比（当前量 / 20均量）
    macd_hist numeric(10, 3),
    rsi_14 numeric(6, 2),
    atr_14 numeric(10, 2),

    kronos_ran boolean not null default false,
    kronos_bias text not null default 'NEUTRAL' check (kronos_bias in ('BULL', 'BEAR', 'NEUTRAL')),
    kronos_consensus text not null default '0/0', -- 例如 3/3看涨
    kronos_pred_close numeric(10, 2),             -- 预测终点中位收盘价
    kronos_pred_high numeric(10, 2),              -- 预测区间最高价
    kronos_pred_low numeric(10, 2),               -- 预测区间最低价
    kronos_paths jsonb not null default '[]'::jsonb, -- 预测路径数组，供手机端绘图

    summary_text text not null,                   -- 精简战报（多维路径+期货+期权策略）
    risk_note text not null default '',
    options_context jsonb not null default '{}'::jsonb, -- 期权微结构（Call/Put Wall、Max Pain、PCR、IV、价差）
    path_forecast jsonb not null default '{}'::jsonb,   -- 多维大概率路径推演（主路径% vs 尾部路径%）
    market_context jsonb not null default '{}'::jsonb   -- 四维现货/价差/仓单/席位快照
);

-- 重要位置实时检测与文字推送事件表（支持冷却去重与移动端只读展示）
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

-- 按时间倒序查询索引（加速移动端首屏加载）
create index if not exists idx_ru_signals_created_at
    on public.ru_signals (created_at desc);

-- 开启行级安全（RLS）
alter table public.ru_signals enable row level security;

-- 允许移动端使用 Anon Key 只读查询（严禁匿名写入）
drop policy if exists "Allow anon read ru_signals" on public.ru_signals;
create policy "Allow anon read ru_signals"
    on public.ru_signals
    for select
    to anon, authenticated
    using (true);

-- 说明：GCP 后端使用 service_role key 通过 REST API 写入，默认绕过 RLS，
-- 手机端仅填写 URL + anon key，无法篡改数据，兼顾便捷与安全。
