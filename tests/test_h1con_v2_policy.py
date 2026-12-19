"""H1CON F1 V2: F1 main unchanged + B2_NR4_V1 shadow, F1B tagging, gap-aware exits, feed health, contest report."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from core import b2_nr4 as B2
from core import h1con_ai as H
from core import h1con_f1_policy as F
from core.h1con_f1_policy import H1ConF1
from core.h1con_raw_policy import _gap_fill
from core.h1con_v2_policy import H1ConF1V2, POLICY, SHADOW_POLICY, choppiness, regime
from core.market_hours import expected_feed_seconds, feed_expected, ny_time_on_day, ny_trading_day
from data_feed.state_store import StateStore
from tests.test_h1con_f1_policy import later, ready
from tests.test_h1con_policy import NOW, ConstModel, payload

UTC = timezone.utc
DAY = '2027-01-15'                                  # Friday (ET date); NY day = Thu 17:00 ET -> Fri 17:00 ET
START = B2.day_start(DAY)                           # Thu 2027-01-14 22:00 UTC


@pytest.fixture
def force_buy(monkeypatch):
    monkeypatch.setattr(H, 'signal', lambda h1, m15: 'BUY')
    monkeypatch.setattr(F, 'f1_check', lambda side, h1: (True, 101.0, 100.0))


def kinds(events):
    return [e['kind'] for e in events]


# ------------------------------------------------------------------ clock helpers
def test_ny_clock_and_feed_hours():
    assert START == datetime(2027, 1, 14, 22, tzinfo=UTC).timestamp()
    assert ny_trading_day(START) == DAY and ny_trading_day(START - 1) == '2027-01-14'
    assert ny_time_on_day(DAY, 16, 55) == datetime(2027, 1, 15, 21, 55, tzinfo=UTC).timestamp()
    assert ny_time_on_day('2027-07-15', 16, 55) == datetime(2027, 7, 15, 20, 55, tzinfo=UTC).timestamp()   # EDT
    assert feed_expected(datetime(2027, 1, 15, 15, tzinfo=UTC).timestamp())            # Fri 10:00 ET
    assert not feed_expected(datetime(2027, 1, 16, 15, tzinfo=UTC).timestamp())        # Saturday
    fri = datetime(2027, 1, 15, 21, 50, tzinfo=UTC).timestamp()
    sun = datetime(2027, 1, 17, 23, 30, tzinfo=UTC).timestamp()                        # Sun 18:30 ET
    assert expected_feed_seconds(fri, sun) < 600                                       # weekend is not a hole


# ------------------------------------------------------------------ B2 shadow book
def h4_days(ranges, open_=100.0, last_day=DAY):
    """Closed H4 bars for NY days before `last_day`: ranges[-1] = previous day. Each day 6 bars, open 100."""
    bars, d0 = [], date.fromisoformat(last_day)
    for k, r in enumerate(reversed(ranges), start=1):
        day = (d0 - timedelta(days=k)).isoformat()
        s = B2.day_start(day)
        for i in range(6):
            hi, lo = (open_ + r / 2, open_ - r / 2) if i == 2 else (open_ + 1, open_ - 1)
            bars.append({'time': s + 3600 + 4 * 3600 * i if i == 0 else s + 4 * 3600 * i,
                         'open': open_, 'high': hi, 'low': lo, 'close': open_, 'volume': 1})
    return sorted(bars, key=lambda b: b['time'])


NR4_RANGES = [30] * 10 + [20, 20, 20, 10]          # previous day 10 < 20,20,20 -> NR4; stretch = 12.5


def m5_today(first_open=100.0, high=101.0, low=99.0, n=6):
    return [{'time': START + 4200 + 300 * i, 'open': first_open if i == 0 else 100.0, 'high': high, 'low': low,
             'close': 100.0, 'volume': 1} for i in range(n)]


def b2_run(quotes, ranges=NR4_RANGES, m5=None):
    st, book, prev, events = B2.new_state(), None, 0, []
    payload_ = {'candles': {'H4': h4_days(ranges), 'M5': m5 if m5 is not None else m5_today()}}
    for t, bid, ask in quotes:
        st, book, ev = B2.step(st, book, payload_, t, bid, ask, prev)
        prev = t
        events += ev
    return st, book, events


def test_b2_plan_nr4_and_stretch():
    p = B2.plan(DAY, h4_days(NR4_RANGES))
    assert p['nr4'] is True and p['prev_range'] == 10 and p['min_range_3_before'] == 20
    assert p['stretch'] == pytest.approx(12.5)
    assert B2.plan(DAY, h4_days([30] * 10 + [20, 20, 20, 25]))['nr4'] is False
    assert B2.plan(DAY, h4_days([20, 20, 20, 10])) is None                 # fewer than 10 earlier days


def test_b2_buy_stop_then_sl_at_day_open():
    t = START + 7200                                                         # 19:00 ET, feed resumes
    st, book, ev = b2_run([(t, 100.0, 100.5), (t + 60, 112.1, 112.6), (t + 120, 99.9, 100.4)])
    assert kinds(ev) == ['B2_DAY_PLAN', 'SHADOW_ENTRY', 'SHADOW_EXIT']
    entry = ev[1]['trade']
    assert entry['policy'] == SHADOW_POLICY == 'B2_NR4_V1' and entry['side'] == 'BUY'
    assert entry['entry_price'] == 112.6 and entry['sl'] == 100.0 and entry['risk'] == pytest.approx(12.6)
    assert entry['tp'] is None and entry['selection']['open_source'] == 'M5_FIRST_BAR'
    assert entry['time_exit'] == ny_time_on_day(DAY, 16, 55)
    out = ev[2]['trade']
    assert out['outcome'] == 'SL_TOUCHED' and out['exit_observed_price'] == 99.9
    assert out['r_multiple'] == pytest.approx(-12.7 / 12.6, abs=1e-4)
    assert book is None and st['done'] and st['status'] == 'DONE_TODAY'
    # one trade per day: a second touch the same day does nothing
    st2, book2, ev2 = B2.step(st, None, {'candles': {'H4': h4_days(NR4_RANGES), 'M5': m5_today()}}, t + 180, 113, 113.5, t + 120)
    assert ev2 == [] and book2 is None


def test_b2_sell_stop_and_time_exit():
    t = START + 7200
    exit_t = ny_time_on_day(DAY, 16, 55)
    st, book, ev = b2_run([(t, 100.0, 100.5), (t + 60, 87.4, 87.9), (exit_t - 30, 80.0, 80.5), (exit_t + 2, 79.0, 79.5)])
    assert kinds(ev) == ['B2_DAY_PLAN', 'SHADOW_ENTRY', 'SHADOW_EXIT']
    out = ev[2]['trade']
    assert out['side'] == 'SELL' and out['entry_price'] == 87.4 and out['risk'] == pytest.approx(12.6)
    assert out['outcome'] == 'TIME_EXIT' and out['exit_observed_price'] == 79.5
    assert out['r_multiple'] == pytest.approx((87.4 - 79.5) / 12.6, abs=1e-4)


def test_b2_time_exit_uses_last_quote_when_feed_stopped_early():
    t = START + 7200
    exit_t = ny_time_on_day(DAY, 16, 55)
    next_open = exit_t + 3 * 86400                                          # Monday
    st, book, ev = b2_run([(t, 100.0, 100.5), (t + 60, 112.1, 112.6), (exit_t - 7200, 118.0, 118.5), (next_open, 90.0, 90.5)])
    [out] = [e['trade'] for e in ev if e['kind'] == 'SHADOW_EXIT']
    assert out['outcome'] == 'TIME_EXIT' and out['exit_observed_price'] == 118.0
    assert out['outcome_evidence'] == 'LAST_QUOTE_BEFORE_TIME_EXIT'


def test_b2_sl_after_feed_hole_is_recorded_at_the_level():
    t = START + 7200
    st, book, ev = b2_run([(t, 100.0, 100.5), (t + 60, 112.1, 112.6), (t + 60 + 3 * 3600, 95.0, 95.5)])
    out = ev[-1]['trade']
    assert out['outcome'] == 'SL_TOUCHED' and out['exit_observed_price'] == 100.0
    assert out['outcome_evidence'] == 'LEVEL_AFTER_DATA_GAP' and out['first_quote_after_gap'] == 95.0
    assert out['r_multiple'] == pytest.approx(-12.6 / 12.6)


def test_b2_skips_not_nr4_small_risk_and_touch_before_feed():
    t = START + 7200
    st, book, ev = b2_run([(t, 100.0, 100.5), (t + 60, 140, 140.5)], ranges=[30] * 10 + [20, 20, 20, 25])
    assert kinds(ev) == ['B2_DAY_PLAN'] and st['status'] == 'NOT_NR4_DAY' and book is None
    small = [12] * 10 + [8, 8, 8, 4]                                        # stretch 5 -> risk ~5.5 < 8
    st, book, ev = b2_run([(t, 100.0, 100.5), (t + 60, 105.0, 105.5)], ranges=small)
    assert kinds(ev) == ['B2_DAY_PLAN', 'B2_SKIPPED'] and ev[1]['reason'] == 'RISK_BELOW_MIN'
    assert st['status'] == 'SKIPPED_MIN_SL' and book is None
    st, book, ev = b2_run([(t, 100.0, 100.5)], m5=m5_today(high=113.0))
    assert kinds(ev) == ['B2_DAY_PLAN', 'B2_SKIPPED'] and ev[1]['reason'] == 'TOUCHED_BEFORE_FEED'


def test_b2_no_entry_after_1655_and_waits_for_first_m5_bar():
    exit_t = ny_time_on_day(DAY, 16, 55)
    st, book, ev = b2_run([(START + 7200, 100.0, 100.5)], m5=[])
    assert st['status'] == 'WAIT_FIRST_M5_BAR' and st['open'] is None
    st, book, ev = b2_run([(START + 7200, 100.0, 100.5), (exit_t + 10, 130, 130.5)])
    assert 'SHADOW_ENTRY' not in kinds(ev) and st['status'] == 'NO_BREAKOUT_TODAY'


# ------------------------------------------------------------------ policy
def test_names_main_unchanged():
    assert POLICY == 'H1CON_F1TP30_V1' == F.POLICY and SHADOW_POLICY == 'B2_NR4_V1'
    assert (F.MAIN_TP, F.MAIN_SL) == (30.0, 12.0)


def test_choppiness_and_regime():
    trend = [{'time': 3600 * i, 'open': 100 + i, 'high': 101 + i, 'low': 99.5 + i, 'close': 100.8 + i} for i in range(20)]
    flat = [{'time': 3600 * i, 'open': 100, 'high': 102 if i % 2 else 101, 'low': 98 if i % 2 else 99, 'close': 100} for i in range(20)]
    assert choppiness(trend) < 50 and regime(trend)['f1b_weight'] == 1.0 and regime(trend)['market'] == 'TRENDING'
    assert choppiness(flat) >= 50 and regime(flat)['f1b_weight'] == 0.5 and regime(flat)['market'] == 'RANGING'
    gappy = [dict(b, time=b['time'] * 3) for b in trend]
    assert choppiness(gappy) is None and regime(gappy)['f1b_weight'] == 1.0


def test_main_entry_tagged_and_b2_is_the_shadow(force_buy):
    h = H1ConF1V2(model=ConstModel(0.4))
    p = payload()
    state, out, events = h.process(ready(p), p)
    [entry] = [e['trade'] for e in events if e['kind'] == 'ENTRY']
    assert entry['policy'] == POLICY and entry['tp'] == pytest.approx(140.5) and entry['sl'] == pytest.approx(98.5)
    assert set(entry['regime']) == {'chop14_h1', 'market', 'f1b_weight'}
    assert not any(e['kind'] == 'SHADOW_ENTRY' and e['trade']['policy'] == 'H1CON_RAW_V1' for e in events)
    d = out['diagnostics']
    assert d['policy'] == POLICY and d['shadow_policy'] == SHADOW_POLICY and d['b2']['policy'] == SHADOW_POLICY
    assert state['shadow']['policy'] == SHADOW_POLICY and state['v2_version'] == 1
    assert 'shadow_status' not in (d['last_signal'] or {})
    assert out['execution_mode'] == 'PAPER_ONLY'


def test_wait_setup_mode_label_fixed(monkeypatch):
    monkeypatch.setattr(H, 'signal', lambda h1, m15: None)
    h = H1ConF1V2(model=ConstModel(0.4))
    p = payload()
    state, out, events = h.process(ready(p), p)
    assert out['state'] == 'WAIT' and out['setup_mode'] == 'H1CON_RSI_F1_TP30'


def test_main_exit_after_feed_hole_at_level_and_normal_exit_observed(force_buy):
    h = H1ConF1V2(model=ConstModel(0.4))
    p = payload()
    state, out, events = h.process(ready(p), p)
    s2, o2, e2 = h.process(state, later(p, 5, 98.0, 98.5))                  # no hole -> observed quote
    [x] = [e['trade'] for e in e2 if e['kind'] == 'EXIT']
    assert x['exit_observed_price'] == 98.0 and x['outcome_evidence'] == 'OBSERVED_QUOTE'
    s3, o3, e3 = h.process(state, later(p, 7200, 95.0, 95.5))               # 2 h hole on a Friday -> SL level
    [y] = [e['trade'] for e in e3 if e['kind'] == 'EXIT']
    assert y['outcome'] == 'SL_TOUCHED' and y['exit_observed_price'] == pytest.approx(98.5)
    assert y['outcome_evidence'] == 'LEVEL_AFTER_DATA_GAP' and y['first_quote_after_gap'] == 95.0


def test_gap_fill_keeps_weekend_gaps():
    fri = datetime(2027, 1, 15, 21, 50, tzinfo=UTC).timestamp()
    sun = datetime(2027, 1, 17, 23, 30, tzinfo=UTC).timestamp()
    t = {'tp': 130.0, 'sl': 100.0, 'exit_observed_price': 95.0}
    _gap_fill(t, 'SL_TOUCHED', sun, 95.0, fri)
    assert t['exit_observed_price'] == 95.0 and 'exit_after_data_gap' not in t


def test_migration_from_f1_keeps_open_raw_shadow_until_it_exits(force_buy):
    old = H1ConF1(model=ConstModel(0.4))
    p = payload()
    state, out, events = old.process(ready(p), p)
    raw = state['shadow']['book']
    assert raw['policy'] == 'H1CON_RAW_V1' and state['book']['policy'] == POLICY
    h = H1ConF1V2(model=ConstModel(0.4))
    state, out, events = h.process(state, later(p, 5, 111.0, 111.5))
    assert state['raw_tail']['id'] == raw['id'] and state['shadow'] == {'policy': SHADOW_POLICY, 'book': None}
    assert state['retired_shadows'][-1]['policy'] == 'H1CON_RAW_V1' and state['book']['policy'] == POLICY
    assert out['diagnostics']['raw_tail_position']['id'] == raw['id']
    state, out, events = h.process(state, later(p, 10, 122.6, 123.1))     # RAW TP 12
    [x] = [e['trade'] for e in events if e['kind'] == 'SHADOW_EXIT']
    assert x['policy'] == 'H1CON_RAW_V1' and x['outcome'] == 'TP_TOUCHED' and state['raw_tail'] is None
    assert state['book'] is not None                                         # main TP30 still open
    again = H1ConF1V2.migrate(json.loads(json.dumps(state)))
    assert again == state                                                    # idempotent


def test_migration_from_empty_state():
    s = H1ConF1V2.migrate({})
    assert s['shadow'] == {'policy': SHADOW_POLICY, 'book': None} and s['raw_tail'] is None and s['b2']['policy'] == SHADOW_POLICY


# ------------------------------------------------------------------ feed / server
def test_validator_allows_small_clock_skew():
    from data_feed.hybrid_feed import validate
    from tests.test_hybrid import NOW as FEED_NOW, feed
    validate(feed(), now=FEED_NOW - 10)                                      # quote 10 s "ahead" of the VPS clock
    with pytest.raises(ValueError, match='STALE_OR_INVALID_QUOTE'):
        validate(feed(), now=FEED_NOW - 20)


def test_feed_health_records_rejects_and_server_health(tmp_path, monkeypatch):
    from data_feed import feed_health, hybrid_feed, live_server
    from tests.test_hybrid import NOW as FEED_NOW, feed
    monkeypatch.setattr(live_server, 'RUNTIME', tmp_path)
    monkeypatch.setattr(live_server, '_store', None)
    monkeypatch.setattr(hybrid_feed.time, 'time', lambda: FEED_NOW - 40)     # VPS clock 40 s behind
    bad = feed(); bad['sender'] = {'ea_version': '2.11', 'age_seconds': -40.0, 'warning': 'CLOCK_SKEW', 'secret': 'x'}
    assert live_server.analyze(bad)['status'] == 'REJECTED'
    data = feed_health.load(tmp_path)
    assert data['status'] == 'OK' and data['last_reject_reason'] == 'STALE_OR_INVALID_QUOTE'
    assert data['sender'] == {'ea_version': '2.11', 'age_seconds': -40.0, 'warning': 'CLOCK_SKEW'}
    monkeypatch.setattr(hybrid_feed.time, 'time', lambda: FEED_NOW)
    out = live_server.analyze(feed())
    assert out['status'] == 'PROCESSED' and out['decision']['diagnostics']['shadow_policy'] == SHADOW_POLICY
    assert feed_health.summary()['accepted'] >= 1 and live_server.RELEASE == 'H1CONF1-V2'


# ------------------------------------------------------------------ contest report
def _closed(tid, policy, side, t0, entry, exit_, sl, **extra):
    tr = {'id': tid, 'policy': policy, 'side': side, 'entry_time': t0, 'entry_price': entry, 'sl': sl, 'tp': None,
          'exit_time': t0 + 600, 'exit_observed_price': exit_, 'outcome': 'X', **extra}
    kind = ('ENTRY', 'EXIT') if policy == POLICY else ('SHADOW_ENTRY', 'SHADOW_EXIT')
    return [{'time': t0, 'kind': kind[0], 'trade': dict(tr, exit_time=None, exit_observed_price=None)},
            {'time': t0 + 600, 'kind': kind[1], 'trade': tr}]


def test_contest_r_units_weights_and_dd(tmp_path):
    from data_feed.trade_report import build_contest
    db = tmp_path / 'engine.sqlite3'
    store = StateStore(db)
    since = 1_000_000.0
    ev = []
    ev += _closed('f1a', POLICY, 'BUY', since + 100, 100.0, 130.0, 88.0, regime={'f1b_weight': 1.0})       # +2.5R
    ev += _closed('f1b', POLICY, 'BUY', since + 2000, 100.0, 88.0, 88.0, regime={'f1b_weight': 0.5})       # -1R (x0.5)
    ev += _closed('b2a', SHADOW_POLICY, 'SELL', since + 4000, 90.0, 70.0, 100.0, risk=10.0)                # +2R (x1.5)
    ev += _closed('b2gap', SHADOW_POLICY, 'BUY', since + 6000, 90.0, 80.0, 80.0, risk=10.0, entry_after_data_gap=True)
    state = {'v2_since': since, 'trade': None, 'shadow': {'policy': SHADOW_POLICY, 'book': None}}
    store.process('XAUUSD', lambda s: (state, None, ev))
    out = build_contest(db, since + 30 * 86400)
    f1, b2, c = out['systems']['F1'], out['systems']['B2'], out['systems']['F1B_B2x1.5']
    assert (f1['trades'], f1['total_r'], f1['max_dd_r']) == (2, 1.5, 1.0)
    assert (b2['trades'], b2['total_r']) == (1, 2.0)
    assert c['total_r'] == pytest.approx(2.5 - 0.5 + 3.0) and c['max_dd_r'] == pytest.approx(0.5)
    assert f1['total_usd'] == 18.0 and f1['max_dd_pct'] == 1.2 and f1['dd_level'] == 'OK'
    assert [x['id'] for x in out['excluded']] == ['b2gap']
    assert out['promotion']['status'] == 'COLLECTING' and out['promotion']['b2_trades'] == 1


def test_contest_dd_alert_levels():
    from data_feed.trade_report import _curve
    assert _curve([(1, -17.0)])['dd_level'] == 'WARN'          # $204 = 20.4% of $1000
    assert _curve([(1, -25.0)])['dd_level'] == 'ALERT'         # $300
    assert _curve([(1, 5.0), (2, -2.0)])['current_dd_r'] == 2.0


def test_dashboard_v2_sections_and_photos_kept():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / 'streamlit_app.py').read_text(encoding='utf-8')
    for name in ('def show_contest', 'def show_b2_status', 'def show_feed_health', 'system_contest', 'feed_health',
                 "PHOTO_FILES = ('dashboard_photo.jpeg', 'dashboard_photo_2.jpeg')"):
        assert name in src


def test_export_v2_files(tmp_path, force_buy):
    import zipfile
    from data_feed.audit_export import THAI, export_audit
    root = tmp_path / 'proj'; (root / 'runtime').mkdir(parents=True)
    store = StateStore(root / 'runtime' / 'engine.sqlite3')
    h = H1ConF1V2(model=ConstModel(0.8))
    p = payload()
    store.process('XAUUSD', lambda s: h.process(ready(p) if not s else s, p))
    store.process('XAUUSD', lambda s: h.process(s, later(p, 30, 140.6, 141.1)))
    (root / 'runtime' / 'feed_health.json').write_text('{"accepted": 2}', encoding='utf-8')
    day = datetime.fromtimestamp(NOW, THAI).strftime('%Y-%m-%d')
    before = (root / 'runtime' / 'engine.sqlite3').read_bytes()
    path = export_audit(root, day, day, tmp_path / 'out', now=datetime.fromtimestamp(NOW + 3600, UTC))
    assert path.name.startswith('AITrading-H1CONF1V2-Audit-')
    assert (root / 'runtime' / 'engine.sqlite3').read_bytes() == before
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {'system_contest.json', 'b2_day_plans.json', 'feed_health.json', 'trades.csv'} <= names
        [t] = json.loads(z.read('trades.json'))
        assert t['policy'] == POLICY and 'regime' in t
        assert 'f1b_weight' in z.read('trades.csv').decode('utf-8-sig').splitlines()[0]
        assert json.loads(z.read('system_contest.json'))['status'] == 'OK'
        assert 'B2_NR4_V1' in z.read('START_HERE_TH.txt').decode('utf-8')
