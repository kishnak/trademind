-- TradeMind Flight-Recorder: read-only paper lab schema (16 sleeves)
-- Public website gets strictly read-only SELECT on non-replay summary/trade tables.
-- Raw operational logs (paper_events) are service_role only.

create or replace function public.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at = pg_catalog.now();
  return new;
end;
$$;

create table if not exists public.flight_recorder_daily (
  session date primary key,
  run_id text not null default '',
  mode text not null default 'LIVE_PAPER_READONLY_BROAD',
  market_status text,
  nifty_spot double precision,
  nifty_prev_close double precision,
  nifty_15m_pct double precision,
  india_vix double precision,
  adv integer,
  dec integer,
  median_abs_gap_pct double precision,
  median_rvol15 double precision,
  universe_count integer,
  eligible_count integer,
  inplay_count integer,
  trades_closed integer not null default 0,
  net_by_sleeve jsonb not null default '{}'::jsonb,
  scanner_top jsonb not null default '[]'::jsonb,
  skip_reason_counts jsonb not null default '{}'::jsonb,
  swing_readonly jsonb not null default '{}'::jsonb,
  feed_status text,
  last_tick_ist timestamptz,
  is_replay boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop trigger if exists trg_flight_recorder_daily_updated_at on public.flight_recorder_daily;
create trigger trg_flight_recorder_daily_updated_at
  before update on public.flight_recorder_daily
  for each row execute function public.set_updated_at();

create table if not exists public.paper_trades (
  trade_id text primary key,
  session date not null references public.flight_recorder_daily(session) on delete cascade,
  run_id text not null default '',
  sleeve text not null,
  sym text not null,
  side text not null check (side in ('LONG', 'SHORT')),
  qty integer not null check (qty > 0),
  entry_t text not null,
  trigger_px double precision not null,
  bid_at_entry double precision,
  ask_at_entry double precision,
  spread_bp_at_entry double precision,
  entry_fill_px double precision not null,
  entry_slip_bp double precision not null default 0,
  stop_px double precision,
  exit_t text,
  exit_fill_px double precision,
  exit_reason text,
  fee_rs double precision not null default 0,
  gross_rs double precision not null default 0,
  net_rs double precision not null default 0,
  mae_bp double precision not null default 0,
  mfe_bp double precision not null default 0,
  is_replay boolean not null default false,
  created_at timestamptz not null default now()
);

create index if not exists idx_paper_trades_session on public.paper_trades (session desc);
create index if not exists idx_paper_trades_sleeve_session on public.paper_trades (sleeve, session desc);
create index if not exists idx_paper_trades_public on public.paper_trades (is_replay, session desc);

create table if not exists public.options_shadow_trades (
  trade_id text primary key,
  session date not null,
  run_id text not null default '',
  strategy text not null,
  margin_tier text not null,
  expiry date,
  entry_ts timestamptz,
  exit_ts timestamptz,
  reason text,
  legs jsonb not null default '[]'::jsonb,
  gross_rs double precision not null default 0,
  fee_rs double precision not null default 0,
  net_rs double precision not null default 0,
  is_replay boolean not null default false,
  created_at timestamptz not null default now()
);

create index if not exists idx_options_shadow_session on public.options_shadow_trades (session desc);
create index if not exists idx_options_shadow_strategy on public.options_shadow_trades (strategy, session desc);
create index if not exists idx_options_shadow_public on public.options_shadow_trades (is_replay, session desc);

create table if not exists public.paper_events (
  id bigserial primary key,
  session date not null,
  run_id text not null default '',
  ts_ist timestamptz not null,
  sleeve text not null,
  event text not null,
  data jsonb not null default '{}'::jsonb,
  is_replay boolean not null default false,
  created_at timestamptz not null default now()
);

create index if not exists idx_paper_events_session_id on public.paper_events (session desc, id desc);

create or replace view public.v_strategy_scoreboard
with (security_invoker = true) as
with all_trades as (
  select
    sleeve as strategy,
    'CASH_30K'::text as tier,
    session,
    gross_rs,
    fee_rs,
    net_rs,
    entry_slip_bp
  from public.paper_trades
  where is_replay = false
  union all
  select
    strategy,
    margin_tier as tier,
    session,
    gross_rs,
    fee_rs,
    net_rs,
    null::double precision as entry_slip_bp
  from public.options_shadow_trades
  where is_replay = false
),
daily as (
  select strategy, session, sum(net_rs) as day_net
  from all_trades
  group by strategy, session
),
agg as (
  select
    t.strategy,
    max(t.tier) as tier,
    count(*)::integer as trades,
    count(*) filter (where t.net_rs > 0)::integer as wins,
    round(coalesce(avg(t.entry_slip_bp), 0)::numeric, 2)::double precision as avg_slip_bp_raw,
    count(t.entry_slip_bp)::integer as slip_count,
    round(coalesce(sum(t.fee_rs), 0)::numeric, 2)::double precision as fees_rs,
    round(coalesce(sum(t.gross_rs), 0)::numeric, 2)::double precision as gross_rs,
    round(coalesce(sum(t.net_rs), 0)::numeric, 2)::double precision as net_rs,
    coalesce(sum(t.net_rs) filter (where t.net_rs > 0), 0)::double precision as win_sum,
    coalesce(sum(abs(t.net_rs)) filter (where t.net_rs <= 0), 0)::double precision as loss_sum,
    max(t.session) as last_session
  from all_trades t
  group by t.strategy
),
day_agg as (
  select
    strategy,
    count(*) filter (where day_net > 0)::integer as green_days,
    count(*)::integer as total_days
  from daily
  group by strategy
)
select
  a.strategy,
  a.tier,
  a.trades,
  a.wins,
  round((100.0 * a.wins / nullif(a.trades, 0))::numeric, 1)::double precision as wr_pct,
  case
    when a.loss_sum > 0 then round((a.win_sum / a.loss_sum)::numeric, 2)::double precision
    when a.win_sum > 0 then 99.0::double precision
    else 0.0::double precision
  end as pf,
  case when a.slip_count > 0 then a.avg_slip_bp_raw else null::double precision end as avg_slip_bp,
  a.fees_rs,
  a.gross_rs,
  a.net_rs,
  d.green_days,
  d.total_days,
  a.last_session,
  case
    when a.trades < 15 then 'COLLECTING'
    when a.net_rs <= 0 then 'LOSING'
    when (case when a.loss_sum > 0 then a.win_sum / a.loss_sum when a.win_sum > 0 then 99.0 else 0.0 end) >= 1.2
         and (a.slip_count = 0 or a.avg_slip_bp_raw <= 4.0) then 'PROMISING'
    else 'MIXED_WATCH'
  end as status
from agg a
join day_agg d using (strategy)
order by a.net_rs desc;

-- Strict least-privilege RLS & grants
alter table public.flight_recorder_daily enable row level security;
alter table public.paper_trades enable row level security;
alter table public.options_shadow_trades enable row level security;
alter table public.paper_events enable row level security;

revoke all on public.flight_recorder_daily from anon, authenticated;
revoke all on public.paper_trades from anon, authenticated;
revoke all on public.options_shadow_trades from anon, authenticated;
revoke all on public.paper_events from anon, authenticated;
revoke all on public.v_strategy_scoreboard from anon, authenticated;

grant select on public.flight_recorder_daily to anon, authenticated;
grant select on public.paper_trades to anon, authenticated;
grant select on public.options_shadow_trades to anon, authenticated;
grant select on public.v_strategy_scoreboard to anon, authenticated;

drop policy if exists "public_read_live_daily" on public.flight_recorder_daily;
create policy "public_read_live_daily"
  on public.flight_recorder_daily
  for select
  to anon, authenticated
  using (is_replay = false);

drop policy if exists "public_read_live_paper_trades" on public.paper_trades;
create policy "public_read_live_paper_trades"
  on public.paper_trades
  for select
  to anon, authenticated
  using (is_replay = false);

drop policy if exists "public_read_live_options_shadow" on public.options_shadow_trades;
create policy "public_read_live_options_shadow"
  on public.options_shadow_trades
  for select
  to anon, authenticated
  using (is_replay = false);
