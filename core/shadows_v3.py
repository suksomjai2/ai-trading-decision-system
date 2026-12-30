"""Project 9187 (V3) shadow paper books. PAPER_ONLY: no broker orders, never affect the main F1 decision.
Rules fixed 30 Dec 2026 from the tests on 55 days of recorded live quotes (6 Nov - 30 Dec 2026).

ASIA_BOX_V1  Asian box = high/low of the closed M5 bars from 00:00 to 07:00 UTC of the NY trading day (>= 60 bars).
             The first M15 bar that closes outside the box during the London open (bars starting 07:00-07:45 UTC) or,
             if London gave nothing, the NY open (bars starting 12:30-13:15 UTC) -> enter that way at the next quote.
             SL = box middle (at least 8 from entry), TP = broken edge + 1.5 x box width, exit 16:55 ET. One per day.
H1M15_EDGE_V1  H1 close vs H1 EMA50 and M15 close vs M15 EMA50 must agree (= direction). Box = high/low of the last 6
             closed M15 bars. On every closed 1-minute bar (built from the quotes): BUY if up and the minute close is in
             the bottom 25% of the box, SELL if down and in the top 25% (buy the dip / sell the rally). SL 12 / TP 30.
H1BOX_M15_BREAK_V1  Box = high/low of the last 6 closed H1 bars. Direction = M15 close vs M15 EMA50. On every closed
             1-minute bar: BUY if up and the close is in the top 25% of the box, SELL if down and in the bottom 25%
             (follow the break). SL 12 / TP 30.
All: one open paper trade per book, BUY fills at ask / SELL at bid, exits on observed quotes (SL first), an exit first
seen after a feed hole is recorded at the SL/TP level (core.h1con_raw_policy._gap_fill). Each entry records CHOP14 (H1)
for the later study of trending vs ranging markets.
"""
from copy import deepcopy

from core import h1con_ai as H
from core.h1con_raw_policy import _gap_fill
from core.market_hours import ny_trading_day, ny_time_on_day

ASIA, EDGE, BREAK = 'ASIA_BOX_V1', 'H1M15_EDGE_V1', 'H1BOX_M15_BREAK_V1'
SHADOWS = (ASIA, EDGE, BREAK)
MIN_SL = 8.0


def _utc_midnight(day):
    from datetime import datetime, timezone
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()


def _ema_dir(bars, n=50):
    closes = [b['close'] for b in bars]
    if len(closes) < n:
        return 0
    e = H.ema_series(closes, n)[-1]
    return 1 if closes[-1] > e else -1 if closes[-1] < e else 0


def _box(bars):
    return max(b['high'] for b in bars), min(b['low'] for b in bars)


def new_book(policy):
    return {'policy': policy, 'trade': None, 'status': 'WAIT', 'day': None, 'done': False, 'info': {}}


def _open(policy, symbol, now, bid, ask, side, sl, tp, regime, info, time_exit=None, gap=False):
    s = 1 if side == 'BUY' else -1
    e = ask if s == 1 else bid
    tid = f'{symbol}:{policy}:{now}'
    return {'id': tid, 'side': side, 'entry_time': now, 'entry_price': e, 'tp': round(tp, 3), 'sl': round(sl, 3),
            'risk': round(s * (e - sl), 4), 'rr': round(abs(tp - e) / abs(e - sl), 3), 'time_exit': time_exit,
            'mfe_observed': 0.0, 'mae_observed': ask - bid, 'coverage_gap': gap, 'basis': 'OBSERVED_QUOTE_PAPER_FILL',
            'mode': policy, 'component': 'SHADOW', 'component_id': tid, 'policy': policy, 'regime': regime,
            'selection': dict(info, selection_reason=policy)}


def _manage(trade, now, bid, ask, previous_quote):
    """SL first, then TP, then the optional time exit. Returns the closed trade or None."""
    s = 1 if trade['side'] == 'BUY' else -1
    px = bid if s == 1 else ask
    if previous_quote and now - previous_quote > 30:
        trade['coverage_gap'] = True
    trade['mfe_observed'] = max(trade.get('mfe_observed', 0.0), s * (px - trade['entry_price']))
    trade['mae_observed'] = max(trade.get('mae_observed', 0.0), -s * (px - trade['entry_price']))
    outcome = None
    if s * (px - trade['sl']) <= 0:
        outcome = 'SL_TOUCHED'
    elif s * (px - trade['tp']) >= 0:
        outcome = 'TP_TOUCHED'
    elif trade.get('time_exit') and now >= trade['time_exit']:
        outcome = 'TIME_EXIT'
    if not outcome:
        return None
    trade.update(outcome=outcome, exit_time=now, exit_observed_price=px, outcome_evidence='OBSERVED_QUOTE')
    if outcome != 'TIME_EXIT':
        _gap_fill(trade, outcome, now, px, previous_quote)
    trade['r_multiple'] = round(s * (trade['exit_observed_price'] - trade['entry_price']) / trade['risk'], 4)
    trade['observed_price_move'] = round(s * (trade['exit_observed_price'] - trade['entry_price']), 4)
    return trade


def step_asia(book, payload, now, bid, ask, previous_quote, regime, minute_closed):
    events = []
    day = ny_trading_day(now)
    if book['day'] != day:
        book.update(day=day, done=False, status='WAIT_BOX', info={})
    if book['trade'] or book['done']:
        return events
    c = payload['candles']
    base = _utc_midnight(day)
    box_bars = [b for b in c['M5'] if base <= b['time'] < base + 7 * 3600]
    if now < base + 7 * 3600:
        book['status'] = 'BUILDING_BOX'
        return events
    if len(box_bars) < 60:
        book.update(status='NO_BOX_TODAY', done=True)
        return events
    hi, lo = _box(box_bars)
    w, mid = hi - lo, (hi + lo) / 2
    book['info'] = {'box_high': hi, 'box_low': lo, 'box_bars': len(box_bars)}
    exit_t = ny_time_on_day(day, 16, 55)
    windows = ((base + 7 * 3600, base + 8 * 3600), (base + 12.5 * 3600, base + 13.5 * 3600))
    last = c['M15'][-1]
    if now >= windows[1][1] + 900:
        book.update(status='NO_BREAK_TODAY', done=True)
        return events
    book['status'] = 'WAIT_WINDOW'
    for a, b in windows:
        if a <= last['time'] < b and book.get('checked_bar') != last['time']:
            book['checked_bar'] = last['time']
            close = last['close']
            if close > hi or close < lo:
                s = 1 if close > hi else -1
                e = ask if s == 1 else bid
                sl = mid if s * (e - mid) >= MIN_SL else e - s * MIN_SL
                tp = (hi if s == 1 else lo) + s * 1.5 * w
                book['done'] = True
                if s * (tp - e) <= 0 or now >= exit_t:
                    book['status'] = 'SKIPPED_TP_ALREADY_PASSED'
                    events.append({'time': now, 'kind': 'SHADOW_SKIPPED', 'policy': ASIA, 'reason': book['status'], **book['info']})
                    return events
                book['trade'] = _open(ASIA, payload['symbol'], now, bid, ask, 'BUY' if s == 1 else 'SELL', sl, tp, regime,
                                      dict(book['info'], break_bar=last['time'], window='LONDON' if a == windows[0][0] else 'NY'),
                                      time_exit=exit_t)
                book['status'] = 'IN_TRADE'
                events.append({'time': now, 'kind': 'SHADOW_ENTRY', 'trade': deepcopy(book['trade'])})
            elif a == windows[1][0] and last['time'] >= b - 900:
                book.update(status='NO_BREAK_TODAY', done=True)
            elif a == windows[0][0] and last['time'] >= b - 900:
                book['status'] = 'WAIT_NY_WINDOW'
            return events
        if windows[0][1] <= last['time'] < windows[1][0]:
            book['status'] = 'WAIT_NY_WINDOW'
    return events


def _box_trader(policy, book, payload, now, bid, ask, regime, minute_closed):
    """EDGE and BREAK: decide on each closed 1-minute bar."""
    events = []
    if book['trade'] or minute_closed is None:
        return events
    c = payload['candles']
    d15 = _ema_dir(c['M15'])
    if policy == EDGE:
        d1 = _ema_dir(c['H1'])
        direction = d15 if d15 == d1 else 0
        hi, lo = _box(c['M15'][-6:])
    else:
        direction = d15
        hi, lo = _box(c['H1'][-6:])
    rg = hi - lo
    close = minute_closed['close']
    book['info'] = {'direction': direction, 'box_high': hi, 'box_low': lo, 'minute_close': close}
    if not direction or rg <= 0:
        book['status'] = 'NO_DIRECTION'
        return events
    top, bottom = close >= hi - 0.25 * rg, close <= lo + 0.25 * rg
    if policy == EDGE:
        side = 'BUY' if direction == 1 and bottom else 'SELL' if direction == -1 and top else None
    else:
        side = 'BUY' if direction == 1 and top else 'SELL' if direction == -1 and bottom else None
    book['status'] = 'WAIT_PRICE_AT_EDGE'
    if side:
        s = 1 if side == 'BUY' else -1
        e = ask if s == 1 else bid
        book['trade'] = _open(policy, payload['symbol'], now, bid, ask, side, e - s * 12.0, e + s * 30.0, regime,
                              dict(book['info'], minute=minute_closed['time']))
        book['status'] = 'IN_TRADE'
        events.append({'time': now, 'kind': 'SHADOW_ENTRY', 'trade': deepcopy(book['trade'])})
    return events


def update_minute(state, now, bid):
    """Builds 1-minute bid bars from the quotes. Returns the minute bar that just closed (or None)."""
    m = state.get('m1')
    key = int(now // 60) * 60
    closed = None
    if m is None or key != m['time']:
        if m is not None and key - m['time'] <= 300:      # only a minute we actually watched counts
            closed = dict(m)
        state['m1'] = {'time': key, 'close': bid, 'high': bid, 'low': bid}
    else:
        m.update(close=bid, high=max(m['high'], bid), low=min(m['low'], bid))
    return closed


def step_all(books, payload, now, bid, ask, previous_quote, regime, minute_closed):
    events = []
    for policy in SHADOWS:
        book = books[policy]
        if book['trade']:
            closed = _manage(book['trade'], now, bid, ask, previous_quote)
            if closed:
                events.append({'time': now, 'kind': 'SHADOW_EXIT', 'trade': deepcopy(closed)})
                book['trade'] = None
                book['status'] = 'DONE_TODAY' if policy == ASIA else 'WAIT'
        if policy == ASIA:
            events += step_asia(book, payload, now, bid, ask, previous_quote, regime, minute_closed)
        else:
            events += _box_trader(policy, book, payload, now, bid, ask, regime, minute_closed)
    return events


def status_view(books):
    return {p: {'status': b.get('status'), 'day': b.get('day'), 'info': deepcopy(b.get('info')),
                'position': deepcopy(b.get('trade'))} for p, b in books.items()}
