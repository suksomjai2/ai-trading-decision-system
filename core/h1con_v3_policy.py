"""H1CON F1 V3 (project 9187) — live PAPER_ONLY decision policy (no broker orders).

Main   : H1CON_F1TP30_V1, rules unchanged (H1_con_cool, no AI, filter F1, TP 30 / SL 12, one position, no spread rule).
         Every main entry still records CHOP14 / F1B weight (V2) and now also the D1 direction: d1_trend = sign of the
         20-NY-day return from the H4 bars, with_d1 = the trade goes that way (information only; a filter candidate).
Shadows: ASIA_BOX_V1, H1M15_EDGE_V1, H1BOX_M15_BREAK_V1 (core.shadows_v3), each its own paper book, events
         SHADOW_ENTRY / SHADOW_EXIT / SHADOW_SKIPPED with trade['policy'] naming the book.
Retired: B2_NR4_V1. Its history stays in the events table; a B2 trade open at install is kept in state['b2_tail'] and
         still exits by the B2 rules (SL at the day open or 16:55 ET). A leftover H1CON_RAW_V1 tail is handled as in V2.
"""
from copy import deepcopy

from core import b2_nr4 as B2
from core import shadows_v3 as S
from core.h1con_f1_policy import H1ConF1, POLICY
from core.h1con_raw_policy import _quote_exit
from core.h1con_v2_policy import H1ConF1V2, regime

SHADOW_POLICY = '+'.join(S.SHADOWS)
V3_VERSION = 1
SYSTEM_LABEL = 'H1CON_F1TP30_V1 main (no AI, F1, TP30/SL12) + shadows ASIA_BOX_V1, H1M15_EDGE_V1, H1BOX_M15_BREAK_V1'


def d1_trend(h4, days=20):
    """Sign of the close of the last finished NY day vs the close `days` NY days before (from H4 bars)."""
    closes = {}
    for b in h4:
        closes[B2.ny_trading_day(b['time'])] = b['close']
    if not h4:
        return None
    today = B2.ny_trading_day(h4[-1]['time'] + 14400)
    finished = sorted(d for d in closes if d < today)
    if len(finished) <= days:
        return None
    a, b = closes[finished[-1 - days]], closes[finished[-1]]
    return 1 if b > a else -1 if b < a else 0


class H1ConF1V3(H1ConF1V2):
    MAIN = POLICY
    SHADOW = SHADOW_POLICY
    LABEL = SYSTEM_LABEL

    @staticmethod
    def migrate(state):
        if state.get('v3_version') == V3_VERSION:
            return state
        state = H1ConF1V2.migrate(state)
        old = state.get('shadow') or {}
        b2_book = old.get('book') if old.get('policy') == B2.POLICY else None
        state.setdefault('retired_shadows', []).append(
            {'policy': old.get('policy'), 'open_book_at_retire': deepcopy(b2_book), 'retired_at': state.get('last_quote_time')})
        state['b2_tail'] = deepcopy(b2_book)
        state['shadow'] = {'policy': SHADOW_POLICY, 'book': None}
        state['shadows'] = {p: S.new_book(p) for p in S.SHADOWS}
        state['v3_version'] = V3_VERSION
        state['v3_since'] = state.get('v3_since') or state.get('last_quote_time') or None
        return state

    def _trade(self, payload, now, bid, ask, side, d, m15_time, policy, component, reason, tp_d, sl_d, tag):
        trade = super()._trade(payload, now, bid, ask, side, d, m15_time, policy, component, reason, tp_d, sl_d, tag)
        t = d1_trend(payload['candles']['H4'])
        s = 1 if side == 'BUY' else -1
        trade.setdefault('regime', {}).update(d1_trend=t, with_d1=None if not t else t == s)
        return trade

    def process(self, state, payload):
        state = self.migrate(deepcopy(state or {}))
        quote = payload['quote']
        now, bid, ask = quote['time'], quote['bid'], quote['ask']
        if now <= state.get('last_quote_time', 0):
            return state, deepcopy(state.get('last_result')), []
        previous_quote = state.get('last_quote_time', 0)
        if not state.get('v3_since'):
            state['v3_since'] = now
        state['shadow']['book'] = None
        state, result, events = H1ConF1.process(self, state, payload)
        extra = []
        tail = state.get('raw_tail')
        if tail and _quote_exit(tail, now, bid, ask, previous_quote):
            extra.append({'time': now, 'kind': 'SHADOW_EXIT', 'trade': deepcopy(tail)})
            state['raw_tail'] = None
        if state.get('b2_tail'):
            # B2 exit rules only: an empty H4 history means B2 can make no new plan or entry.
            state['b2'], state['b2_tail'], b2_events = B2.step(state.get('b2') or B2.new_state(), state['b2_tail'],
                                                               {'candles': {'H4': [], 'M5': []}}, now, bid, ask,
                                                               previous_quote, payload['symbol'])
            extra += [e for e in b2_events if e['kind'] == 'SHADOW_EXIT']
        rg = regime(payload['candles']['H1'])
        minute_closed = S.update_minute(state, now, bid)
        extra += S.step_all(state['shadows'], payload, now, bid, ask, previous_quote, rg, minute_closed)
        events.extend(extra)

        d = result['diagnostics']
        d.update(policy=self.MAIN, system_label=self.LABEL, shadow_policy=self.SHADOW,
                 shadow_position=None, shadows=S.status_view(state['shadows']),
                 b2_tail_position=deepcopy(state.get('b2_tail')), raw_tail_position=deepcopy(state.get('raw_tail')),
                 v3_since=state.get('v3_since'), regime_now=dict(rg, d1_trend=d1_trend(payload['candles']['H4'])),
                 feed={'sender': deepcopy(payload.get('sender')) if isinstance(payload.get('sender'), dict) else None,
                       'quote_gap_seconds': round(now - previous_quote, 1) if previous_quote else None})
        d.pop('b2', None)
        if result.get('state') == 'WAIT' and result.get('setup_mode') == 'H1CON_RSI_AI':
            result['setup_mode'] = 'H1CON_RSI_F1_TP30'
        for e in events:
            if e.get('kind') == 'EVALUATION' and isinstance(e.get('diagnostics'), dict):
                e['diagnostics'] = deepcopy(d)
        state['last_result'] = deepcopy(result)
        return state, result, events
