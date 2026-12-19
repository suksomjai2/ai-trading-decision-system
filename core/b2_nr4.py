"""B2_NR4_V1 — shadow paper book (PAPER_ONLY, no broker orders). Rules fixed 19 Dec 2026, same as the research:

New York trading day = 17:00 ET -> 17:00 ET (named by the ET date it ends on). Day ranges come from the closed
H4 bars of the payload (XM H4 bars start at 17:00 ET, so each bar belongs to one NY day).
  NR4      : the previous NY day's range (high - low) is strictly smaller than each of the 3 days before it.
  stretch  : mean over the 10 previous NY days of min(high - open, open - low)      (Crabel)
  open     : the day's open = open of the first closed M5 bar of the NY day (as in the research). The live feed
             resumes ~50 min after the daily reopen; a stop level already touched inside those M5 bars cannot be
             filled on quotes, so that day is skipped (B2_SKIPPED TOUCHED_BEFORE_FEED).
  orders   : buy stop = open + stretch (filled at the first ask >= level), sell stop = open - stretch (first bid <=
             level). First touch is the trade; one trade per day; no new entry at/after 16:55 ET.
  stop     : SL = the day's open. Risk = |entry - open| must be >= 8.0 price units, else the day is skipped.
  exit     : SL (BUY at bid <= open, SELL at ask >= open) or the time exit at 16:55 ET, whichever comes first.
             No take-profit. An exit first seen after a feed hole is recorded at the SL level (see _gap_fill).
Result in R = side * (exit - entry) / risk. In the combined book "F1B + B2x1.5" each B2 trade counts 1.5R.
"""
import statistics
from copy import deepcopy

from core.market_hours import ny_trading_day, ny_time_on_day, expected_feed_seconds

POLICY = 'B2_NR4_V1'
NR_DAYS = 4
STRETCH_DAYS = 10
MIN_RISK = 8.0
COMBINED_WEIGHT = 1.5
EXIT_HM = (16, 55)
HOLE = 600


def day_table(h4):
    """{ny_day: {open, high, low, first_bar, bars}} from closed H4 bars (oldest first)."""
    days = {}
    for b in h4:
        d = ny_trading_day(b['time'])
        r = days.get(d)
        if r is None:
            days[d] = {'open': b['open'], 'high': b['high'], 'low': b['low'], 'first_bar': b['time'], 'bars': 1}
        else:
            r['high'] = max(r['high'], b['high']); r['low'] = min(r['low'], b['low']); r['bars'] += 1
    return days


def day_start(day):
    """17:00 ET of the previous ET date, unix time."""
    from datetime import date, timedelta
    prev = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    return ny_time_on_day(prev, 17, 0)


def plan(day, h4):
    """NR4 / stretch for `day` from the days before it. -> dict or None when history is short."""
    days = day_table(h4)
    before = sorted(d for d in days if d < day)
    if len(before) < max(NR_DAYS, STRETCH_DAYS):
        return None
    rg = lambda d: days[d]['high'] - days[d]['low']
    prev, older = before[-1], before[-NR_DAYS:-1]
    nr4 = rg(prev) < min(rg(d) for d in older)
    stretch = statistics.mean(min(days[d]['high'] - days[d]['open'], days[d]['open'] - days[d]['low'])
                              for d in before[-STRETCH_DAYS:])
    return {'day': day, 'nr4': nr4, 'prev_day': prev, 'prev_range': round(rg(prev), 2),
            'min_range_3_before': round(min(rg(d) for d in older), 2), 'stretch': round(stretch, 3)}


def new_state():
    return {'policy': POLICY, 'version': 1, 'day': None, 'plan': None, 'open': None, 'open_source': None,
            'done': False, 'status': 'WAIT_DAY', 'last_bid': None, 'last_ask': None, 'last_time': None}


def step(b2, book, payload, now, bid, ask, previous_quote, symbol='XAUUSD'):
    """One quote. Returns (b2_state, book, events). `book` is the open B2 trade or None."""
    events = []
    day = ny_trading_day(now)
    exit_t = ny_time_on_day(day, *EXIT_HM)

    # 1) manage the open trade (it may belong to an earlier day if quotes stopped before 16:55 ET)
    if book:
        s = 1 if book['side'] == 'BUY' else -1
        px = bid if s == 1 else ask
        if now - (previous_quote or now) > 30:
            book['coverage_gap'] = True
        book['mfe_observed'] = max(book.get('mfe_observed', 0.0), s * (px - book['entry_price']))
        book['mae_observed'] = max(book.get('mae_observed', 0.0), -s * (px - book['entry_price']))
        outcome = None
        hole = previous_quote and now - previous_quote > HOLE and expected_feed_seconds(previous_quote, now) > HOLE
        if now >= book['time_exit']:
            outcome = 'TIME_EXIT'
            if now - book['time_exit'] > HOLE and b2.get('last_time') and b2['last_time'] < book['time_exit']:
                # no quote near 16:55 ET: the last quote before the exit time stands in for it
                px = b2['last_bid'] if s == 1 else b2['last_ask']
                book['outcome_evidence'] = 'LAST_QUOTE_BEFORE_TIME_EXIT'
            if s * (px - book['sl']) <= 0 and hole:
                outcome, px = 'SL_TOUCHED', book['sl']
                book['outcome_evidence'] = 'LEVEL_AFTER_DATA_GAP'; book['exit_after_data_gap'] = True
        elif s * (px - book['sl']) <= 0:
            outcome = 'SL_TOUCHED'
            if hole:
                book.update(first_quote_after_gap=px, exit_after_data_gap=True, outcome_evidence='LEVEL_AFTER_DATA_GAP')
                px = book['sl']
        if outcome:
            book.setdefault('outcome_evidence', 'OBSERVED_QUOTE')
            r = s * (px - book['entry_price']) / book['risk']
            book.update(outcome=outcome, exit_time=now, exit_observed_price=px, r_multiple=round(r, 4),
                        observed_price_move=round(s * (px - book['entry_price']), 4))
            events.append({'time': now, 'kind': 'SHADOW_EXIT', 'trade': deepcopy(book)})
            book = None

    # 2) a new NY day: fresh plan
    if b2.get('day') != day:
        b2.update(day=day, plan=None, open=None, open_source=None, done=False, status='WAIT_PLAN')
    if b2['plan'] is None:
        p = plan(day, payload['candles']['H4'])
        if p is None:
            b2['status'] = 'INSUFFICIENT_H4_HISTORY'
        else:
            b2['plan'] = p
            b2['status'] = 'NR4_ARMED' if p['nr4'] else 'NOT_NR4_DAY'
            if not p['nr4']:
                b2['done'] = True
            events.append({'time': now, 'kind': 'B2_DAY_PLAN', **p})
    p = b2['plan']

    # 3) the day's open = open of the day's first closed M5 bar (the feed itself only resumes ~50 min after the
    #    reopen, because the validator waits for a fresh closed H1 bar). Stop touches inside the bars before the
    #    first usable quote cannot be filled on quotes, so such a day is skipped and logged.
    if p and p['nr4'] and not b2['done'] and b2['open'] is None:
        start = day_start(day)
        today = [x for x in payload['candles'].get('M5', []) if start <= x['time'] < now]
        if not today:
            b2['status'] = 'WAIT_FIRST_M5_BAR'
        else:
            op = today[0]['open']
            up, dn = round(op + p['stretch'], 3), round(op - p['stretch'], 3)
            b2.update(open=op, open_source='M5_FIRST_BAR', open_bar=today[0]['time'],
                      levels={'buy_stop': up, 'sell_stop': dn}, status='NR4_ARMED')
            spread = max(ask - bid, 0.0)
            hit = next((x for x in today if x['high'] + spread >= up or x['low'] <= dn), None)
            if hit:
                b2['done'] = True; b2['status'] = 'SKIPPED_TOUCHED_BEFORE_FEED'
                events.append({'time': now, 'kind': 'B2_SKIPPED', 'reason': 'TOUCHED_BEFORE_FEED', 'day': day,
                               'bar_time': hit['time'], 'open': op, 'levels': b2['levels']})

    # 4) first touch
    if p and p['nr4'] and not b2['done'] and b2['open'] is not None and book is None:
        if now >= exit_t:
            b2['done'] = True; b2['status'] = 'NO_BREAKOUT_TODAY'
        else:
            up, dn = b2['levels']['buy_stop'], b2['levels']['sell_stop']
            side = 'BUY' if ask >= up else 'SELL' if bid <= dn else None
            if side:
                s = 1 if side == 'BUY' else -1
                entry = ask if s == 1 else bid
                risk = s * (entry - b2['open'])
                b2['done'] = True
                if risk < MIN_RISK:
                    b2['status'] = 'SKIPPED_MIN_SL'
                    events.append({'time': now, 'kind': 'B2_SKIPPED', 'reason': 'RISK_BELOW_MIN', 'side': side,
                                   'entry': entry, 'open': b2['open'], 'risk': round(risk, 3), 'day': day})
                else:
                    tid = f'{symbol}:B2:{now}'
                    gap = bool(previous_quote and now - previous_quote > HOLE and expected_feed_seconds(previous_quote, now) > HOLE)
                    book = {'id': tid, 'side': side, 'entry_time': now, 'entry_price': entry, 'tp': None,
                            'sl': b2['open'], 'risk': round(risk, 4), 'rr': None, 'time_exit': exit_t,
                            'mfe_observed': 0.0, 'mae_observed': ask - bid, 'coverage_gap': gap,
                            'entry_after_data_gap': gap, 'basis': 'OBSERVED_QUOTE_PAPER_FILL',
                            'mode': 'B2_NR4_STRETCH', 'component': 'SHADOW', 'component_id': tid,
                            'policy': POLICY, 'combined_weight': COMBINED_WEIGHT,
                            'selection': {'selection_reason': 'B2_NR4_STRETCH', 'day': day, 'open': b2['open'],
                                          'open_source': b2['open_source'], 'stretch': p['stretch'],
                                          'prev_range': p['prev_range'], 'min_range_3_before': p['min_range_3_before'],
                                          'buy_stop': up, 'sell_stop': dn}}
                    b2['status'] = 'IN_TRADE'
                    events.append({'time': now, 'kind': 'SHADOW_ENTRY', 'trade': deepcopy(book)})
    elif book is not None:
        b2['status'] = 'IN_TRADE'
    elif b2['done'] and b2['status'] == 'IN_TRADE':
        b2['status'] = 'DONE_TODAY'

    b2.update(last_bid=bid, last_ask=ask, last_time=now)
    return b2, book, events


def status_view(b2, book):
    """Small dict for diagnostics / dashboard."""
    p = b2.get('plan') or {}
    return {'policy': POLICY, 'status': b2.get('status'), 'day': b2.get('day'), 'nr4': p.get('nr4'),
            'prev_range': p.get('prev_range'), 'min_range_3_before': p.get('min_range_3_before'),
            'stretch': p.get('stretch'), 'open': b2.get('open'), 'open_source': b2.get('open_source'),
            'levels': b2.get('levels') if p.get('nr4') else None,
            'position': deepcopy(book)}
