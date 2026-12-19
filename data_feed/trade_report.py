"""Daily paper-trade report (07:00 Asia/Bangkok reset) from committed forward events; no broker P/L."""
import json
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


def build_report(path, now, entry_kind='ENTRY', exit_kind='EXIT', shadow=False):
    local = datetime.fromtimestamp(now, timezone(timedelta(hours=7)))
    boundary = local.replace(hour=7, minute=0, second=0, microsecond=0)
    if local < boundary:
        boundary -= timedelta(days=1)
    start = boundary.timestamp()
    reset = (boundary + timedelta(days=1)).timestamp()
    report = {
        'schema_version': 1, 'mode': 'PAPER_ONLY', 'status': 'OK',
        'generated_at_utc': iso(now), 'window_start_utc': iso(start),
        'window_end_utc': iso(now), 'next_reset_utc': iso(reset),
        'reset_timezone': 'Asia/Bangkok', 'reset_local_time': '07:00',
        'audit_started_at_utc': None,
        'counts': {'buy_entries': 0, 'sell_entries': 0, 'tp_observed': 0,
                   'sl_observed': 0, 'exits_with_coverage_gap': 0,
                   'open_positions': 0, 'unresolved_positions': 0},
        'trades': [],
    }
    path = Path(path)
    if not path.exists():
        report['status'] = 'NO_AUDIT_DATABASE'
        return report
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        connection.execute('BEGIN')
        first = connection.execute(
            "SELECT MIN(time) FROM events WHERE symbol=? AND kind='EVALUATION' AND time<=?",
            ('XAUUSD', now)).fetchone()[0]
        report['audit_started_at_utc'] = iso(first)
        # Indexed event kinds avoid reading the growing quote-evaluation audit.
        rows = connection.execute(
            "SELECT kind,value FROM events WHERE symbol=? AND kind IN (?,?,'AMBIGUOUS_OUTCOME') "
            'AND time>=? AND time<=? ORDER BY id', ('XAUUSD', entry_kind, exit_kind, start, now)).fetchall()
        state_row = connection.execute('SELECT value FROM engine_state WHERE symbol=?', ('XAUUSD',)).fetchone()
        state = json.loads(state_row[0]) if state_row else {}
        by_id = {}
        ambiguous = set()
        for kind, raw in rows:
            event = json.loads(raw)
            if kind == 'AMBIGUOUS_OUTCOME':
                ambiguous.add(event['trade_id'])
                continue
            trade = event['trade']
            # ENTRY and EXIT share one id: count one trade, retain exit evidence.
            by_id[trade['id']] = {**by_id.get(trade['id'], {}), **trade}
        live = (state.get('shadow') or {}).get('book') if shadow else state.get('trade')
        if live and live.get('entry_time', now + 1) <= now:
            by_id[live['id']] = {**by_id.get(live['id'], {}), **live}
        for trade in by_id.values():
            entered = start <= trade['entry_time'] <= now
            exited = trade.get('exit_time') is not None and start <= trade['exit_time'] <= now
            active = bool(live and live['id'] == trade['id'])
            if not (entered or exited or active):
                continue
            if entered:
                report['counts']['buy_entries' if trade['side'] == 'BUY' else 'sell_entries'] += 1
            outcome = trade.get('outcome')
            gap = bool(trade.get('coverage_gap'))
            unresolved = bool(trade.get('unresolved') or trade['id'] in ambiguous)
            if exited:
                if outcome == 'TP_TOUCHED':
                    report['counts']['tp_observed'] += 1
                elif outcome == 'SL_TOUCHED':
                    report['counts']['sl_observed'] += 1
                if gap:
                    report['counts']['exits_with_coverage_gap'] += 1
            if active:
                report['counts']['open_positions'] += 1
                if unresolved:
                    report['counts']['unresolved_positions'] += 1
            status = ('UNRESOLVED_TP_SL' if unresolved else
                      outcome if exited else 'OPEN' if active else 'MISSING_EXIT_RECORD')
            row = {
                'id': trade['id'], 'side': trade['side'],
                'entry_time_utc': iso(trade['entry_time']), 'entry_price': trade['entry_price'],
                'tp': trade['tp'], 'sl': trade['sl'], 'rr': trade.get('rr'),
                'exit_time_utc': iso(trade.get('exit_time')),
                'exit_observed_price': trade.get('exit_observed_price'),
                'status': status, 'coverage_gap': gap, 'unresolved': unresolved,
                'evidence': trade.get('outcome_evidence'),
                'entry_in_window': entered, 'exit_in_window': exited,
                'mfe_observed': trade.get('mfe_observed'),
                'mae_observed': trade.get('mae_observed'),
                'policy': trade.get('policy'), 'selection': trade.get('selection'),
                'setup_mode': trade.get('mode'),
            }
            # A quote observation is not a broker fill or realized money profit.
            row['observed_price_move'] = (
                (1 if trade['side'] == 'BUY' else -1) * (trade['exit_observed_price'] - trade['entry_price'])
                if exited and trade.get('exit_observed_price') is not None else None)
            report['trades'].append(row)
        report['trades'].sort(key=lambda row: row['entry_time_utc'], reverse=True)
        return report
    finally:
        connection.close()


def build_comparison(path, now):
    """Cumulative main vs the CURRENT shadow (policy names read from the live state) since the main policy started;
    price units. With V2 the shadow is B2_NR4_V1 (no TP: 'tp' counts profitable time exits)."""
    out = {'schema_version': 1, 'mode': 'PAPER_ONLY', 'status': 'OK', 'generated_at_utc': iso(now),
           'since_utc': None, 'systems': {}}
    path = Path(path)
    if not path.exists():
        out['status'] = 'NO_AUDIT_DATABASE'
        return out
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        connection.execute('BEGIN')
        row = connection.execute('SELECT value FROM engine_state WHERE symbol=?', ('XAUUSD',)).fetchone()
        state = json.loads(row[0]) if row else {}
        since = state.get('main_policy_since')
        if not since:
            out['status'] = 'NOT_STARTED'
            return out
        out['since_utc'] = iso(since)
        shadow_policy = (state.get('shadow') or {}).get('policy') or 'H1CON_RAW_V1'
        for name, kinds, policy, live in (
                ('main', ('ENTRY', 'EXIT'), 'H1CON_F1TP30_V1', state.get('trade')),
                ('shadow', ('SHADOW_ENTRY', 'SHADOW_EXIT'), shadow_policy, (state.get('shadow') or {}).get('book'))):
            trades = {}
            for (raw,) in connection.execute(
                    'SELECT value FROM events WHERE symbol=? AND kind IN (?,?) AND time>=? AND time<=? ORDER BY id',
                    ('XAUUSD', kinds[0], kinds[1], since, now)):
                t = json.loads(raw)['trade']
                if t.get('policy') == policy and t.get('entry_time', 0) >= since:
                    trades[t['id']] = {**trades.get(t['id'], {}), **t}
            closed = [t for t in trades.values() if t.get('exit_time') is not None]
            move = lambda t: (1 if t['side'] == 'BUY' else -1) * (t['exit_observed_price'] - t['entry_price'])
            tp = sum(t.get('outcome') == 'TP_TOUCHED' or (t.get('outcome') == 'TIME_EXIT' and move(t) > 0) for t in closed)
            sl = sum(t.get('outcome') == 'SL_TOUCHED' for t in closed)
            net = sum(move(t) for t in closed if t.get('exit_observed_price') is not None)
            open_t = live if live and live.get('policy') == policy else None
            out['systems'][name] = {'policy': policy, 'closed': len(closed), 'tp': tp, 'sl': sl,
                                    'net_price_move': round(net, 2),
                                    'win_rate': round(tp / len(closed), 3) if closed else None,
                                    'open_side': open_t['side'] if open_t else None,
                                    'gaps': sum(bool(t.get('coverage_gap')) for t in closed)}
        return out
    finally:
        connection.close()


# ---------------------------------------------------------------- V2 contest: F1 vs B2 vs "F1B + B2x1.5" (R units)
MAIN_POLICY = 'H1CON_F1TP30_V1'
B2_POLICY = 'B2_NR4_V1'
R_DOLLARS = 12.0            # 1R = $12 = SL 12 price units at 0.01 lot
ACCOUNT = 1000.0
DD_WARN, DD_ALERT = 0.20, 0.30
B2_WEIGHT = 1.5
PROMOTE_MONTHS, PROMOTE_B2_TRADES = 2.0, 10


def _curve(rows):
    """rows: [(exit_time, R)] -> metrics in R and $ (1R = $12) on a $1000 paper account."""
    rows = sorted(rows)
    eq = peak = dd = 0.0
    for _, r in rows:
        eq += r; peak = max(peak, eq); dd = max(dd, peak - eq)
    cur = peak - eq
    lvl = lambda x: 'ALERT' if x * R_DOLLARS >= DD_ALERT * ACCOUNT else 'WARN' if x * R_DOLLARS >= DD_WARN * ACCOUNT else 'OK'
    return {'trades': len(rows), 'wins': sum(r > 0 for _, r in rows), 'total_r': round(eq, 3),
            'total_usd': round(eq * R_DOLLARS, 2), 'max_dd_r': round(dd, 3), 'max_dd_usd': round(dd * R_DOLLARS, 2),
            'max_dd_pct': round(100 * dd * R_DOLLARS / ACCOUNT, 1), 'current_dd_r': round(cur, 3),
            'current_dd_usd': round(cur * R_DOLLARS, 2), 'current_dd_pct': round(100 * cur * R_DOLLARS / ACCOUNT, 1),
            'r_per_dd': round(eq / dd, 2) if dd > 0 else None, 'dd_level': lvl(cur), 'max_dd_level': lvl(dd)}


def trade_r(t):
    """Result of a closed paper trade in R (1R = its own SL distance)."""
    s = 1 if t['side'] == 'BUY' else -1
    move = s * (t['exit_observed_price'] - t['entry_price'])
    if t.get('policy') == B2_POLICY:
        return move / t['risk']
    return move / abs(t['entry_price'] - t['sl'])


def build_contest(path, now):
    out = {'schema_version': 1, 'mode': 'PAPER_ONLY', 'status': 'OK', 'generated_at_utc': iso(now), 'since_utc': None,
           'r_dollars': R_DOLLARS, 'account_usd': ACCOUNT, 'b2_weight': B2_WEIGHT,
           'dd_warn_pct': 100 * DD_WARN, 'dd_alert_pct': 100 * DD_ALERT, 'systems': {}, 'trades': [], 'excluded': []}
    path = Path(path)
    if not path.exists():
        out['status'] = 'NO_AUDIT_DATABASE'
        return out
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        connection.execute('BEGIN')
        row = connection.execute('SELECT value FROM engine_state WHERE symbol=?', ('XAUUSD',)).fetchone()
        state = json.loads(row[0]) if row else {}
        since = state.get('v2_since')
        if not since:
            out['status'] = 'NOT_STARTED'
            return out
        out['since_utc'] = iso(since)
        trades = {}
        for (raw,) in connection.execute(
                "SELECT value FROM events WHERE symbol=? AND kind IN ('ENTRY','EXIT','SHADOW_ENTRY','SHADOW_EXIT') "
                'AND time>=? AND time<=? ORDER BY id', ('XAUUSD', since, now)):
            t = json.loads(raw)['trade']
            if t.get('policy') in (MAIN_POLICY, B2_POLICY) and t.get('entry_time', 0) >= since:
                trades[t['id']] = {**trades.get(t['id'], {}), **t}
        f1, b2, combo = [], [], []
        for t in sorted(trades.values(), key=lambda t: t['entry_time']):
            if t.get('exit_time') is None or t.get('exit_observed_price') is None:
                continue
            r = trade_r(t)
            item = {'id': t['id'], 'policy': t['policy'], 'side': t['side'], 'entry_time_utc': iso(t['entry_time']),
                    'exit_time_utc': iso(t['exit_time']), 'entry_price': t['entry_price'],
                    'exit_price': t['exit_observed_price'], 'outcome': t.get('outcome'), 'r': round(r, 3),
                    'evidence': t.get('outcome_evidence')}
            if t['policy'] == B2_POLICY and t.get('entry_after_data_gap'):
                out['excluded'].append(dict(item, reason='ENTRY_AFTER_DATA_GAP'))
                continue
            if t['policy'] == MAIN_POLICY:
                w = ((t.get('regime') or {}).get('f1b_weight')) or 1.0
                item.update(weight_combined=w, chop14_h1=(t.get('regime') or {}).get('chop14_h1'))
                f1.append((t['exit_time'], r))
            else:
                w = B2_WEIGHT
                item.update(weight_combined=w, risk=t.get('risk'))
                b2.append((t['exit_time'], r))
            combo.append((t['exit_time'], r * w))
            item['r_combined'] = round(r * w, 3)
            out['trades'].append(item)
        months = max((now - since) / (30.44 * 86400), 1e-9)
        for key, rows, label in (('F1', f1, 'H1CON_F1TP30_V1 (ระบบหลัก)'), ('B2', b2, 'B2_NR4_V1 (shadow)'),
                                 ('F1B_B2x1.5', combo, 'F1B + B2x1.5 (คำนวณจากไม้จริงของ F1 และ B2)')):
            m = _curve(rows)
            m.update(label=label, r_per_month=round(m['total_r'] / months, 3))
            out['systems'][key] = m
        out['months'] = round(months, 2)
        a, c = out['systems']['F1'], out['systems']['F1B_B2x1.5']
        ready = months >= PROMOTE_MONTHS and len(b2) >= PROMOTE_B2_TRADES
        better = c['r_per_month'] > a['r_per_month'] and c['max_dd_r'] <= a['max_dd_r']
        out['promotion'] = {'rule': f'>= {PROMOTE_MONTHS:g} months and >= {PROMOTE_B2_TRADES} B2 trades; '
                                    'F1B+B2x1.5 R/month above F1 and max DD not above F1',
                            'months': round(months, 2), 'b2_trades': len(b2), 'enough_data': ready,
                            'combined_better': better,
                            'status': 'PROMOTE_CANDIDATE' if ready and better else 'KEEP_F1' if ready else 'COLLECTING'}
        out['open'] = {'F1': (state.get('trade') or {}).get('side'),
                       'B2': ((state.get('shadow') or {}).get('book') or {}).get('side')}
        out['trades'] = out['trades'][-40:][::-1]
        return out
    finally:
        connection.close()
