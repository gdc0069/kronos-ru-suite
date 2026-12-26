-- 增量迁移脚本：为已有 public.ru_signals 表启用 direction = 'BOTH'（区间高抛低吸）
-- 在 Supabase Dashboard -> SQL Editor 中安全重复执行（幂等）

alter table public.ru_signals
    drop constraint if exists ru_signals_direction_check;

alter table public.ru_signals
    add constraint ru_signals_direction_check
    check (direction in ('LONG', 'SHORT', 'BOTH', 'WAIT'));

-- 将历史被映射为 WAIT 的「多空均可 / 高抛低吸」记录回填为 BOTH，便于后续统计与复盘区分空仓观望
update public.ru_signals
set direction = 'BOTH'
where direction = 'WAIT'
  and (summary_text like '%多空均可%' or summary_text like '%高抛低吸%');
