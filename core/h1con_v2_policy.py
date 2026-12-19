"""H1CON F1 V2 — live PAPER_ONLY decision policy (no broker orders).

Main  : H1CON_F1TP30_V1, unchanged (H1_con_cool signal, no AI, filter F1, TP 30 / SL 12, one position).
        New on every main entry, information only: trade['regime'] = Choppiness Index 14 on closed H1 bars and the
        F1B weight it implies (0.5 when CHOP >= 50 = ranging, else 1.0). F1B is NOT traded; the weight is used
        by the report to score "F1B + B2x1.5".
Shadow: B2_NR4_V1 (core.b2_nr4) in its own paper book, state['shadow']['book']. Events SHADOW_ENTRY / SHADOW_EXIT,
        plus B2_DAY_PLAN / B2_SKIPPED for the audit.
Retired: the H1CON_RAW_V1 shadow. Its record stays in the events table; an H1CON_RAW_V1 shadow trade open at install
        is kept in state['raw_tail'] and still exits on its own TP/SL (SHADOW_EXIT with policy H1CON_RAW_V1).
Also  : exits seen only after a feed hole are recorded at the TP/SL level (core.h1con_raw_policy._gap_fill);
        WAIT results report setup_mode 'H1CON_RSI_F1_TP30' (was the old 'H1CON_RSI_AI' label).
"""
import math
from copy import deepcopy

from core import b2_nr4 as B2
from core.h1con_f1_policy import H1ConF1, POLICY
from core.h1con_raw_policy import _quote_exit, POLICY as RAW_POLICY

SHADOW_POLICY = B2.POLICY
V2_VERSION = 1
SYSTEM_LABEL = 'H1CON_F1TP30_V1 main (no AI, F1, TP30/SL12) + B2_NR4_V1 shadow'
CHOP_N = 14
CHOP_RANGING = 50.0


def choppiness(h1, n=CHOP_N):
    """Choppiness Index on the last n+1 closed H1 bars (oldest first); None when bars are missing."""
    w = h1[-(n + 1):]
    if len(w) < n + 1 or w[-1]['time'] - w[0]['time'] > n * 3600 * 1.8:
        return None
    trs = sum(max(w[j]['high'] - w[j]['low'], abs(w[j]['high'] - w[j - 1]['close']),
                  abs(w[j]['low'] - w[j - 1]['close'])) for j in range(1, n + 1))
    rg = max(x['high'] for x in w[1:]) - min(x['low'] for x in w[1:])
    return 100 * math.log10(trs / rg) / math.log10(n) if rg > 0 else 100.0


def regime(h1):
    c = choppiness(h1)
    return {'chop14_h1': None if c is None else round(c, 2),
            'market': None if c is None else ('RANGING' if c >= CHOP_RANGING else 'TRENDING'),
            'f1b_weight': 0.5 if (c is not None and c >= CHOP_RANGING) else 1.0}


class H1ConF1V2(H1ConF1):
    MAIN = POLICY
    SHADOW = SHADOW_POLICY
    LABEL = SYSTEM_LABEL

    @staticmethod
    def migrate(state):
        if state.get('v2_version') == V2_VERSION:
            return state
        state = H1ConF1.migrate(state)
        old = state.get('shadow') or {}
        raw_book = old.get('book') if old.get('policy') == RAW_POLICY else None
        state.setdefault('retired_shadows', []).append(
            {'policy': old.get('policy'), 'open_book_at_retire': deepcopy(raw_book), 'retired_at': state.get('last_quote_time')})
        state['raw_tail'] = deepcopy(raw_book)
        state['shadow'] = {'policy': SHADOW_POLICY, 'book': None}
        state['b2'] = B2.new_state()
        state['v2_version'] = V2_VERSION
        state['v2_since'] = state.get('v2_since') or state.get('last_quote_time') or None
        return state

    def _trade(self, payload, now, bid, ask, side, d, m15_time, policy, component, reason, tp_d, sl_d, tag):
        trade = super()._trade(payload, now, bid, ask, side, d, m15_time, policy, component, reason, tp_d, sl_d, tag)
        trade['regime'] = regime(payload['candles']['H1'])
        return trade

    def _evaluate_both(self, state, payload, timeframes, now, bid, ask, m15_time, book_events):
        # The parent's shadow part only runs when state['shadow']['book'] is None; process() parks the B2 book
        # outside the state during the parent call, so mark the shadow "busy" with a placeholder to skip it.
        state['shadow']['book'] = {'placeholder': True}
        try:
            info = super()._evaluate_both(state, payload, timeframes, now, bid, ask, m15_time, book_events)
        finally:
            state['shadow']['book'] = None
        info.pop('shadow_status', None)
        return info

    def process(self, state, payload):
        state = self.migrate(deepcopy(state or {}))
        quote = payload['quote']
        now, bid, ask = quote['time'], quote['bid'], quote['ask']
        if now <= state.get('last_quote_time', 0):
            return state, deepcopy(state.get('last_result')), []
        previous_quote = state.get('last_quote_time', 0)
        if not state.get('v2_since'):
            state['v2_since'] = now
        b2_book = state['shadow']['book']
        state['shadow']['book'] = None                     # parent must not manage the B2 book
        state, result, events = H1ConF1.process(self, state, payload)
        extra = []
        tail = state.get('raw_tail')                       # retired H1CON_RAW_V1 shadow trade, until it exits
        if tail and _quote_exit(tail, now, bid, ask, previous_quote):
            extra.append({'time': now, 'kind': 'SHADOW_EXIT', 'trade': deepcopy(tail)})
            state['raw_tail'] = None
        state['b2'], b2_book, b2_events = B2.step(state['b2'], b2_book, payload, now, bid, ask, previous_quote,
                                                 payload['symbol'])
        extra.extend(b2_events)
        state['shadow']['book'] = b2_book
        events.extend(extra)

        d = result['diagnostics']
        d.update(policy=self.MAIN, system_label=self.LABEL, shadow_policy=self.SHADOW,
                 shadow_position=deepcopy(b2_book), b2=B2.status_view(state['b2'], b2_book),
                 raw_tail_position=deepcopy(state.get('raw_tail')), v2_since=state.get('v2_since'),
                 regime_now=regime(payload['candles']['H1']),
                 feed={'sender': deepcopy(payload.get('sender')) if isinstance(payload.get('sender'), dict) else None,
                       'quote_gap_seconds': round(now - previous_quote, 1) if previous_quote else None})
        if result.get('state') == 'WAIT' and result.get('setup_mode') == 'H1CON_RSI_AI':
            result['setup_mode'] = 'H1CON_RSI_F1_TP30'
        for e in events:                                   # keep the EVALUATION audit consistent with the result
            if e.get('kind') == 'EVALUATION' and isinstance(e.get('diagnostics'), dict):
                e['diagnostics'] = deepcopy(d)
        state['last_result'] = deepcopy(result)
        return state, result, events
