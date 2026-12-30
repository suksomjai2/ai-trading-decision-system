"""Project 9187 (H1CON F1 V3): F1 main unchanged + shadows ASIA / EDGE / BREAK, B2 retired, morning feed fix, D1 tag."""
import json
from datetime import datetime, timezone

import pytest

from core import b2_nr4 as B2
from core import h1con_ai as H
from core import h1con_f1_policy as F
from core import shadows_v3 as S
from core.h1con_v2_policy import H1ConF1V2
from core.h1con_v3_policy import H1ConF1V3, POLICY, SHADOW_POLICY, d1_trend
from data_feed.hybrid_feed import PERIODS, validate
from data_feed.state_store import StateStore
from tests.test_h1con_f1_policy import later, ready
from tests.test_h1con_policy import NOW, ConstModel, payload

UTC = timezone.utc
T = lambda *a: datetime(*a, tzinfo=UTC).timestamp()


@pytest.fixture
def force_buy(monkeypatch):
    monkeypatch.setattr(H, 'signal', lambda h1, m15: 'BUY')
    monkeypatch.setattr(F, 'f1_check', lambda side, h1: (True, 101.0, 100.0))


def test_names():
    assert POLICY == 'H1CON_F1TP30_V1' and (F.MAIN_TP, F.MAIN_SL) == (30.0, 12.0)
    assert SHADOW_POLICY == 'ASIA_BOX_V1+H1M15_EDGE_V1+H1BOX_M15_BREAK_V1' and S.SHADOWS == tuple(SHADOW_POLICY.split('+'))


# ------------------------------------------------------------------ morning feed fix
def feed_at(stamp, ends, m5_times=None):
    """Valid closed history whose last bar of each timeframe ends at ends[tf] (UTC seconds)."""
    c = {}
    for tf, period in PERIODS.items():
        if tf == 'M5' and m5_times is not None:
            times = m5_times
        else:
            times = [ends[tf] - period * (80 - i) for i in range(80)]
        c[tf] = [dict(time=t, open=100, high=101, low=99, close=100, volume=1) for t in times]
    return dict(schema_version=2, symbol='XAUUSD', bar_clock='UTC', quote=dict(time=stamp, bid=100.0, ask=100.3), candles=c)


def test_quotes_accepted_right_after_the_daily_reopen():
    close = T(2027, 1, 13, 22, 0)                     # Wed 17:00 ET: last bars of the session end here
    stamp = T(2027, 1, 13, 23, 11)                    # Wed 18:11 ET, minutes after the 18:00 reopen
    ends = {'H4': close, 'H1': close, 'M15': close, 'M5': close}
    m5 = [close - 300 * (78 - i) for i in range(78)] + [T(2027, 1, 13, 23, 5)]   # first new M5 bar 18:05-18:10 ET
    validate(feed_at(stamp, ends, m5), now=stamp)      # before V3: STALE_HISTORY:M5/M15/H1 until ~19:00 ET


def test_quotes_accepted_after_a_weekend():
    fri = T(2027, 1, 15, 22, 0)                       # Fri 17:00 ET
    stamp = T(2027, 1, 17, 23, 2)                     # Sun 18:02 ET
    validate(feed_at(stamp, {tf: fri for tf in PERIODS}), now=stamp)


def test_frozen_history_still_rejected_while_market_open():
    end = T(2027, 1, 14, 15, 0)                       # Thu 10:00 ET
    stamp = end + 20 * 60                              # 20 open-market minutes later, M5 not updated
    with pytest.raises(ValueError, match='STALE_HISTORY:M5'):
        validate(feed_at(stamp, {tf: end for tf in PERIODS}), now=stamp)
    # M5 fresh, but a closed H1 period that has M5 bars is missing from H1
    h1_end = T(2027, 1, 14, 13, 0); stamp = T(2027, 1, 14, 15, 1)
    m5 = [T(2027, 1, 14, 15, 0) - 300 * (80 - i) for i in range(80)]
    with pytest.raises(ValueError, match='STALE_HISTORY:H1'):
        validate(feed_at(stamp, {'H4': T(2027, 1, 14, 14, 0), 'H1': h1_end, 'M15': T(2027, 1, 14, 15, 0), 'M5': 0}, m5), now=stamp)


# ------------------------------------------------------------------ ASIA_BOX_V1
DAY = '2027-01-15'
BASE = T(2027, 1, 15)


def asia_payload(last_m15_start, last_m15_close, box=(99.0, 101.0)):
    m5 = [dict(time=BASE + 300 * i, open=100, high=box[1], low=box[0], close=100, volume=1) for i in range(84)]
    m5 += [dict(time=BASE + 7 * 3600 + 300 * i, open=100, high=100.5, low=99.5, close=100, volume=1) for i in range(30)]
    m15 = [dict(time=last_m15_start - 900 * (59 - i), open=100, high=100.2, low=99.8, close=100.0, volume=1) for i in range(60)]
    m15[-1]['close'] = last_m15_close
    flat = [dict(time=BASE - 3600 * (60 - i), open=100, high=100.2, low=99.8, close=100, volume=1) for i in range(60)]
    return {'symbol': 'XAUUSD', 'candles': {'M5': m5, 'M15': m15, 'H1': flat, 'H4': flat}}


def run_asia(steps):
    book, ev, prev = S.new_book(S.ASIA), [], 0
    for now, p, bid, ask in steps:
        if book['trade']:
            closed = S._manage(book['trade'], now, bid, ask, prev)
            if closed:
                ev.append(('EXIT', closed)); book['trade'] = None
        for e in S.step_asia(book, p, now, bid, ask, prev, {'chop14_h1': 40.0}, None):
            ev.append((e['kind'], e.get('trade')))
        prev = now
    return book, ev


def test_asia_london_break_buy_and_time_exit():
    p = asia_payload(BASE + 7 * 3600, 101.5)               # M15 bar 07:00-07:15 UTC closed above the box
    t0 = BASE + 7 * 3600 + 905
    exit_t = B2.ny_time_on_day(DAY, 16, 55)
    book, ev = run_asia([(BASE + 6 * 3600, p, 100, 100.3), (t0, p, 101.6, 101.9), (t0 + 60, p, 102.5, 102.8),
                         (exit_t + 5, p, 103.0, 103.3)])
    kinds = [k for k, _ in ev]
    assert kinds == ['SHADOW_ENTRY', 'EXIT']
    tr = ev[0][1]
    assert tr['policy'] == S.ASIA and tr['side'] == 'BUY' and tr['entry_price'] == 101.9
    assert tr['sl'] == pytest.approx(93.9) and tr['tp'] == pytest.approx(104.0)       # mid too close -> 8; edge + 1.5 x 2
    assert tr['selection']['window'] == 'LONDON' and tr['regime'] == {'chop14_h1': 40.0}
    out = ev[1][1]
    assert out['outcome'] == 'TIME_EXIT' and out['exit_observed_price'] == 103.0
    assert out['r_multiple'] == pytest.approx((103.0 - 101.9) / 8.0, abs=1e-4)
    assert book['done']


def test_asia_sell_uses_box_middle_when_far_enough_and_one_trade_per_day():
    p = asia_payload(BASE + 7 * 3600 + 900, 88.0, box=(90.0, 110.0))   # wide box, close below
    t0 = BASE + 7 * 3600 + 1805
    book, ev = run_asia([(t0, p, 87.9, 88.2), (t0 + 30, p, 70.0, 70.3), (t0 + 120, p, 85.0, 85.3)])
    tr = ev[0][1]
    assert tr['side'] == 'SELL' and tr['entry_price'] == 87.9 and tr['sl'] == 100.0 and tr['tp'] == pytest.approx(60.0)
    assert [k for k, _ in ev] == ['SHADOW_ENTRY']                      # 70 is not yet TP 60; no second trade
    assert book['done']


def test_asia_ny_window_and_no_trade_inside_box():
    inside = asia_payload(BASE + 7 * 3600 + 2700, 100.5)
    book, ev = run_asia([(BASE + 8 * 3600 + 5, inside, 100.4, 100.7)])
    assert ev == [] and not book['done'] and book['status'] == 'WAIT_NY_WINDOW'
    ny = asia_payload(BASE + 12.5 * 3600, 98.0)
    book2, ev2 = run_asia([(BASE + 8 * 3600 + 5, inside, 100.4, 100.7), (BASE + 12.5 * 3600 + 905, ny, 97.9, 98.2)])
    assert ev2[0][1]['selection']['window'] == 'NY' and ev2[0][1]['side'] == 'SELL'


def test_asia_skips_when_target_already_passed_and_builds_box_first():
    book, ev = run_asia([(BASE + 3 * 3600, asia_payload(BASE + 2 * 3600, 100), 100, 100.3)])
    assert book['status'] == 'BUILDING_BOX' and ev == []
    p = asia_payload(BASE + 7 * 3600, 101.5)
    book, ev = run_asia([(BASE + 7 * 3600 + 905, p, 104.5, 104.8)])     # TP 104 already passed
    assert ev == [('SHADOW_SKIPPED', None)] and book['done']


# ------------------------------------------------------------------ EDGE / BREAK
def trend_bars(period, n, start_close, step, end):
    return [dict(time=end - period * (n - i), open=start_close + step * i - step / 2, high=start_close + step * i + 0.3,
                 low=start_close + step * i - 0.3, close=start_close + step * i, volume=1) for i in range(n)]


def box_payload(m15_step, h1_step):
    end = T(2027, 1, 14, 15, 0)
    return {'symbol': 'XAUUSD', 'candles': {'M15': trend_bars(900, 60, 100, m15_step, end), 'H1': trend_bars(3600, 60, 100, h1_step, end),
                                            'M5': [], 'H4': []}}


def test_edge_buys_the_dip_only_when_h1_and_m15_agree():
    p = box_payload(0.5, 0.5)                          # both rising; last 6 M15 bars span 126.7 .. 129.8
    book = S.new_book(S.EDGE)
    ev = S._box_trader(S.EDGE, book, p, 1000.0, 127.0, 127.3, {}, {'time': 940.0, 'close': 127.0})
    assert [e['kind'] for e in ev] == ['SHADOW_ENTRY']
    tr = ev[0]['trade']
    assert tr['side'] == 'BUY' and tr['entry_price'] == 127.3 and tr['sl'] == pytest.approx(115.3) and tr['tp'] == pytest.approx(157.3)
    # near the top of the box: no buy (that is BREAK's zone)
    assert S._box_trader(S.EDGE, S.new_book(S.EDGE), p, 1000.0, 129.6, 129.9, {}, {'time': 940.0, 'close': 129.6}) == []
    # H1 falling, M15 rising -> no direction
    q = box_payload(0.5, -0.5); b = S.new_book(S.EDGE)
    assert S._box_trader(S.EDGE, b, q, 1000.0, 127.0, 127.3, {}, {'time': 940.0, 'close': 127.0}) == [] and b['status'] == 'NO_DIRECTION'


def test_break_follows_the_break_of_the_h1_box():
    p = box_payload(-0.5, 2.0)                         # M15 falling -> SELL side; H1 box = last 6 H1 bars 207.7 .. 218.3
    book = S.new_book(S.BREAK)
    hi = max(b['high'] for b in p['candles']['H1'][-6:]); lo = min(b['low'] for b in p['candles']['H1'][-6:])
    near_low = lo + 0.1 * (hi - lo)
    ev = S._box_trader(S.BREAK, book, p, 1000.0, near_low, near_low + 0.3, {}, {'time': 940.0, 'close': near_low})
    assert ev[0]['trade']['side'] == 'SELL' and ev[0]['trade']['sl'] == pytest.approx(near_low + 12)
    near_high = hi - 0.1 * (hi - lo)
    assert S._box_trader(S.BREAK, S.new_book(S.BREAK), p, 1000.0, near_high, near_high + 0.3, {}, {'time': 940.0, 'close': near_high}) == []
    assert S._box_trader(S.BREAK, S.new_book(S.BREAK), p, 1000.0, near_low, near_low + 0.3, {}, None) == []   # only on a closed minute


def test_shadow_exits_sl_first_tp_and_gap_rule():
    tr = S._open(S.EDGE, 'XAUUSD', T(2027, 1, 14, 15, 0), 100.0, 100.3, 'BUY', 88.3, 130.3, {}, {})
    assert S._manage(tr, tr['entry_time'] + 60, 110, 110.3, tr['entry_time']) is None
    out = S._manage(dict(tr), tr['entry_time'] + 120, 130.5, 130.8, tr['entry_time'] + 60)
    assert out['outcome'] == 'TP_TOUCHED' and out['r_multiple'] == pytest.approx((130.5 - 100.3) / 12, abs=1e-3)
    gap = S._manage(dict(tr), tr['entry_time'] + 3 * 3600, 80.0, 80.3, tr['entry_time'])     # 3 h hole on a Thursday
    assert gap['outcome'] == 'SL_TOUCHED' and gap['exit_observed_price'] == 88.3 and gap['outcome_evidence'] == 'LEVEL_AFTER_DATA_GAP'


def test_minute_bars_from_quotes():
    st = {}
    assert S.update_minute(st, 600.0, 100.0) is None
    assert S.update_minute(st, 630.0, 101.0) is None
    closed = S.update_minute(st, 661.0, 99.0)
    assert closed == {'time': 600, 'close': 101.0, 'high': 101.0, 'low': 100.0}
    assert S.update_minute(st, 661.0 + 3600, 98.0) is None         # after a long hole the old minute is not used


# ------------------------------------------------------------------ V3 policy
def test_f1_entry_records_d1_and_shadows_run(force_buy):
    h = H1ConF1V3(model=ConstModel(0.4)); p = payload()
    state, out, events = h.process(ready(p), p)
    [entry] = [e['trade'] for e in events if e['kind'] == 'ENTRY']
    assert entry['policy'] == POLICY and entry['tp'] == pytest.approx(140.5) and entry['sl'] == pytest.approx(98.5)
    assert {'chop14_h1', 'f1b_weight', 'd1_trend', 'with_d1'} <= set(entry['regime'])
    d = out['diagnostics']
    assert d['shadow_policy'] == SHADOW_POLICY and set(d['shadows']) == set(S.SHADOWS) and 'b2' not in d
    assert state['v3_version'] == 1 and state['shadow'] == {'policy': SHADOW_POLICY, 'book': None}
    assert out['execution_mode'] == 'PAPER_ONLY'


def test_d1_trend_from_h4():
    up = [dict(time=T(2027, 1, 1) + 14400 * i, open=0, high=0, low=0, close=100 + i, volume=1) for i in range(200)]
    assert d1_trend(up) == 1 and d1_trend([dict(b, close=-b['close']) for b in up]) == -1
    assert d1_trend(up[:30]) is None


def test_migration_from_v2_keeps_open_b2_until_it_exits(force_buy):
    v2 = H1ConF1V2.migrate({})
    b2 = {'id': 'XAUUSD:B2:1', 'side': 'SELL', 'entry_time': NOW - 100, 'entry_price': 120.0, 'sl': 130.0, 'risk': 10.0,
          'tp': None, 'time_exit': NOW + 86400, 'policy': B2.POLICY, 'selection': {}}
    v2['shadow']['book'] = b2; v2['v2_since'] = 123.0
    h = H1ConF1V3(model=ConstModel(0.4)); p = payload()
    state, out, events = h.process(dict(ready(p), **v2), p)
    assert state['b2_tail']['id'] == b2['id'] and state['retired_shadows'][-1]['policy'] == B2.POLICY
    assert out['diagnostics']['b2_tail_position']['id'] == b2['id']
    state, out, events = h.process(state, later(p, 5, 130.5, 130.8))
    [x] = [e['trade'] for e in events if e['kind'] == 'SHADOW_EXIT' and e['trade']['policy'] == B2.POLICY]
    assert x['outcome'] == 'SL_TOUCHED' and state['b2_tail'] is None
    assert H1ConF1V3.migrate(json.loads(json.dumps(state))) == state
    assert state['v2_since'] == 123.0 and state['v3_since']


# ------------------------------------------------------------------ contest / server / dashboard / export
def _closed(tid, policy, side, t0, entry, exit_, sl, **extra):
    tr = {'id': tid, 'policy': policy, 'side': side, 'entry_time': t0, 'entry_price': entry, 'sl': sl, 'tp': None,
          'exit_time': t0 + 600, 'exit_observed_price': exit_, 'outcome': 'X', **extra}
    kind = ('ENTRY', 'EXIT') if policy == POLICY else ('SHADOW_ENTRY', 'SHADOW_EXIT')
    return [{'time': t0, 'kind': kind[0], 'trade': dict(tr, exit_time=None, exit_observed_price=None)},
            {'time': t0 + 600, 'kind': kind[1], 'trade': tr}]


def test_contest_v3(tmp_path):
    from data_feed.trade_report import build_contest
    db = tmp_path / 'engine.sqlite3'; store = StateStore(db); since = 1_000_000.0
    ev = _closed('f1a', POLICY, 'BUY', since + 100, 100.0, 130.0, 88.0, regime={'chop14_h1': 40, 'market': 'TRENDING', 'with_d1': True})
    ev += _closed('f1b', POLICY, 'BUY', since + 2000, 100.0, 88.0, 88.0)
    ev += _closed('br1', S.BREAK, 'SELL', since + 3000, 100.0, 70.0, 112.0, risk=12.0)          # +2.5R
    ev += _closed('as1', S.ASIA, 'BUY', since + 4000, 100.0, 96.0, 92.0, risk=8.0)              # -0.5R
    ev += _closed('ed1', S.EDGE, 'BUY', since + 5000, 100.0, 88.0, 88.0, risk=12.0, entry_after_data_gap=True)
    ev += _closed('b2', B2.POLICY, 'SELL', since + 6000, 100.0, 80.0, 110.0, risk=10.0)         # retired: not counted
    state = {'v3_since': since, 'trade': None, 'shadows': {p: S.new_book(p) for p in S.SHADOWS}}
    store.process('XAUUSD', lambda s: (state, None, ev))
    out = build_contest(db, since + 30 * 86400)
    sy = out['systems']
    assert (sy['F1']['trades'], sy['F1']['total_r']) == (2, 1.5)
    assert sy[S.BREAK]['total_r'] == 2.5 and sy[S.ASIA]['total_r'] == -0.5 and sy[S.EDGE]['trades'] == 0
    assert sy['F1+' + S.BREAK]['total_r'] == 4.0 and sy['F1+' + S.BREAK]['trades'] == 3
    assert [x['id'] for x in out['excluded']] == ['ed1'] and all(x['policy'] != B2.POLICY for x in out['trades'])
    assert out['promotion']['systems'][S.BREAK]['status'] == 'COLLECTING' and out['open']['F1'] is None
    assert [x for x in out['trades'] if x['id'] == 'f1a'][0]['with_d1'] is True


def test_server_health_v3(tmp_path, monkeypatch):
    from data_feed import hybrid_feed, live_server
    from tests.test_hybrid import NOW as FEED_NOW, feed
    monkeypatch.setattr(live_server, 'RUNTIME', tmp_path); monkeypatch.setattr(live_server, '_store', None)
    monkeypatch.setattr(hybrid_feed.time, 'time', lambda: FEED_NOW)
    out = live_server.analyze(feed())
    assert out['status'] == 'PROCESSED' and out['decision']['diagnostics']['shadow_policy'] == SHADOW_POLICY
    assert live_server.RELEASE == 'H1CONF1-V3' and isinstance(live_server.session_policy, H1ConF1V3)


def test_dashboard_v3_sections_and_both_photos_kept():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    src = (root / 'streamlit_app.py').read_text(encoding='utf-8')
    for name in ('def show_contest', 'def show_shadows_status', 'def show_feed_health', 'system_contest', 'feed_health',
                 "PHOTO_FILES = ('dashboard_photo.jpeg', 'dashboard_photo_2.jpeg')", 'photos = [load_photo(name) for name in PHOTO_FILES]',
                 'ASIA', 'EDGE', 'BREAK'):
        assert name in src
    assert (root / 'assets' / 'dashboard_photo.jpeg').stat().st_size > 10000
    assert (root / 'assets' / 'dashboard_photo_2.jpeg').stat().st_size > 10000


def test_export_v3_files(tmp_path, force_buy):
    import zipfile
    from data_feed.audit_export import THAI, export_audit
    root = tmp_path / 'proj'; (root / 'runtime').mkdir(parents=True)
    store = StateStore(root / 'runtime' / 'engine.sqlite3')
    h = H1ConF1V3(model=ConstModel(0.8)); p = payload()
    store.process('XAUUSD', lambda s: h.process(ready(p) if not s else s, p))
    store.process('XAUUSD', lambda s: h.process(s, later(p, 70, 140.6, 141.1)))
    day = datetime.fromtimestamp(NOW, THAI).strftime('%Y-%m-%d')
    before = (root / 'runtime' / 'engine.sqlite3').read_bytes()
    path = export_audit(root, day, day, tmp_path / 'out', now=datetime.fromtimestamp(NOW + 3600, UTC))
    assert path.name.startswith('AITrading-H1CONF1V3-Audit-') and (root / 'runtime' / 'engine.sqlite3').read_bytes() == before
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {'system_contest.json', 'shadow_events.json', 'trades.csv', 'shadow_trades.csv'} <= names
        assert 'd1_trend' in z.read('trades.csv').decode('utf-8-sig').splitlines()[0]
        assert json.loads(z.read('system_contest.json'))['status'] == 'OK'
        assert 'H1BOX_M15_BREAK_V1' in z.read('START_HERE_TH.txt').decode('utf-8')
        assert {t['policy'] for t in json.loads(z.read('shadow_trades.json'))} <= set(S.SHADOWS)
