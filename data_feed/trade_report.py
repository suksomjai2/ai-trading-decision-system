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
        if shadow:   # V3: several shadow books (state['shadows']); V2 and earlier: state['shadow']['book']
            lives = [b.get('trade') for b in (state.get('shadows') or {}).values()] + \
                    [(state.get('shadow') or {}).get('book'), state.get('b2_tail')]
        else:
            lives = [state.get('trade')]
        lives = [x for x in lives if x and not x.get('placeholder') and x.get('entry_time', now + 1) <= now]
        live_ids = {x['id'] for x in lives}
        for live in lives:
            by_id[live['id']] = {**by_id.get(live['id'], {}), **live}
        for trade in by_id.values():
            entered = start <= trade['entry_time'] <= now
            exited = trade.get('exit_time') is not None and start <= trade['exit_time'] <= now
            active = trade['id'] in live_ids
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
    price units. With V3 the shadow label is the three V3 books (ASIA/EDGE/BREAK); see build_contest."""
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
                if t.get('policy') in policy.split('+') and t.get('entry_time', 0) >= since:
                    trades[t['id']] = {**trades.get(t['id'], {}), **t}
            closed = [t for t in trades.values() if t.get('exit_time') is not None]
            move = lambda t: (1 if t['side'] == 'BUY' else -1) * (t['exit_observed_price'] - t['entry_price'])
            tp = sum(t.get('outcome') == 'TP_TOUCHED' or (t.get('outcome') == 'TIME_EXIT' and move(t) > 0) for t in closed)
            sl = sum(t.get('outcome') == 'SL_TOUCHED' for t in closed)
            net = sum(move(t) for t in closed if t.get('exit_observed_price') is not None)
            books = [b.get('trade') for b in (state.get('shadows') or {}).values()] if name == 'shadow' else []
            open_t = live if live and live.get('policy') in policy.split('+') else next((b for b in books if b), None)
            out['systems'][name] = {'policy': policy, 'closed': len(closed), 'tp': tp, 'sl': sl,
                                    'net_price_move': round(net, 2),
                                    'win_rate': round(tp / len(closed), 3) if closed else None,
                                    'open_side': open_t['side'] if open_t else None,
                                    'gaps': sum(bool(t.get('coverage_gap')) for t in closed)}
        return out
    finally:
        connection.close()


# ---------------------------------------------------------------- V3 contest (project 9187): F1 vs 3 shadows (R units)
MAIN_POLICY = 'H1CON_F1TP30_V1'
B2_POLICY = 'B2_NR4_V1'
SHADOW_POLICIES = ('ASIA_BOX_V1', 'H1M15_EDGE_V1', 'H1BOX_M15_BREAK_V1')
SHADOW_LABELS = {'ASIA_BOX_V1': 'ASIA เบรกกรอบ Asian', 'H1M15_EDGE_V1': 'EDGE ทิศ H1 + กรอบ M15 (เข้าสวนที่ขอบ)',
                 'H1BOX_M15_BREAK_V1': 'BREAK กรอบ H1 + ทิศ M15 (เข้าตามการเบรก)'}
R_DOLLARS = 12.0            # 1R = $12 = SL 12 price units at 0.01 lot
ACCOUNT = 1000.0
DD_WARN, DD_ALERT = 0.20, 0.30
PROMOTE_MONTHS, PROMOTE_TRADES = 2.0, 20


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
    """Result of a closed paper trade in R (1R = its own SL distance at entry)."""
    s = 1 if t['side'] == 'BUY' else -1
    move = s * (t['exit_observed_price'] - t['entry_price'])
    risk = t.get('risk') or abs(t['entry_price'] - t['sl'])
    return move / risk


def build_contest(path, now):
    out = {'schema_version': 2, 'mode': 'PAPER_ONLY', 'status': 'OK', 'generated_at_utc': iso(now), 'since_utc': None,
           'r_dollars': R_DOLLARS, 'account_usd': ACCOUNT, 'dd_warn_pct': 100 * DD_WARN, 'dd_alert_pct': 100 * DD_ALERT,
           'systems': {}, 'trades': [], 'excluded': []}
    path = Path(path)
    if not path.exists():
        out['status'] = 'NO_AUDIT_DATABASE'
        return out
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        connection.execute('BEGIN')
        row = connection.execute('SELECT value FROM engine_state WHERE symbol=?', ('XAUUSD',)).fetchone()
        state = json.loads(row[0]) if row else {}
        since = state.get('v3_since')
        if not since:
            out['status'] = 'NOT_STARTED'
            return out
        out['since_utc'] = iso(since)
        trades = {}
        for (raw,) in connection.execute(
                "SELECT value FROM events WHERE symbol=? AND kind IN ('ENTRY','EXIT','SHADOW_ENTRY','SHADOW_EXIT') "
                'AND time>=? AND time<=? ORDER BY id', ('XAUUSD', since, now)):
            t = json.loads(raw)['trade']
            if t.get('policy') in (MAIN_POLICY,) + SHADOW_POLICIES and t.get('entry_time', 0) >= since:
                trades[t['id']] = {**trades.get(t['id'], {}), **t}
        rows = {p: [] for p in (MAIN_POLICY,) + SHADOW_POLICIES}
        for t in sorted(trades.values(), key=lambda t: t['entry_time']):
            if t.get('exit_time') is None or t.get('exit_observed_price') is None:
                continue
            r = trade_r(t); rg = t.get('regime') or {}
            item = {'id': t['id'], 'policy': t['policy'], 'side': t['side'], 'entry_time_utc': iso(t['entry_time']),
                    'exit_time_utc': iso(t['exit_time']), 'entry_price': t['entry_price'],
                    'exit_price': t['exit_observed_price'], 'outcome': t.get('outcome'), 'r': round(r, 3),
                    'evidence': t.get('outcome_evidence'), 'chop14_h1': rg.get('chop14_h1'), 'market': rg.get('market'),
                    'with_d1': rg.get('with_d1')}
            if t.get('entry_after_data_gap'):
                out['excluded'].append(dict(item, reason='ENTRY_AFTER_DATA_GAP'))
                continue
            rows[t['policy']].append((t['exit_time'], r))
            out['trades'].append(item)
        months = max((now - since) / (30.44 * 86400), 1e-9)
        out['months'] = round(months, 2)
        def add(key, data, label):
            m = _curve(data); m.update(label=label, r_per_month=round(m['total_r'] / months, 3)); out['systems'][key] = m
        add('F1', rows[MAIN_POLICY], 'H1CON_F1TP30_V1 (ระบบหลัก)')
        for p in SHADOW_POLICIES:
            add(p, rows[p], SHADOW_LABELS[p] + ' (shadow)')
        for p in SHADOW_POLICIES:
            add('F1+' + p, rows[MAIN_POLICY] + rows[p], 'F1 + ' + SHADOW_LABELS[p].split()[0] + ' (รวมไม้จริงทั้งสอง)')
        a = out['systems']['F1']; promo = {}
        for p in SHADOW_POLICIES:
            sh, combo = out['systems'][p], out['systems']['F1+' + p]
            ready = months >= PROMOTE_MONTHS and sh['trades'] >= PROMOTE_TRADES
            better = sh['r_per_month'] > a['r_per_month'] and sh['max_dd_r'] <= max(a['max_dd_r'], 1e-9)
            promo[p] = {'trades': sh['trades'], 'enough_data': ready, 'better_than_f1': better,
                        'combo_r_per_month': combo['r_per_month'], 'combo_max_dd_r': combo['max_dd_r'],
                        'status': 'PROMOTE_CANDIDATE' if ready and better else 'KEEP_F1' if ready else 'COLLECTING'}
        out['promotion'] = {'rule': f'>= {PROMOTE_MONTHS:g} months and >= {PROMOTE_TRADES} trades; shadow R/month above F1 '
                                    'and max DD not above F1 -> candidate (the user decides)', 'months': round(months, 2),
                            'systems': promo}
        books = state.get('shadows') or {}
        out['open'] = {'F1': (state.get('trade') or {}).get('side'),
                       **{p: ((books.get(p) or {}).get('trade') or {}).get('side') for p in SHADOW_POLICIES}}
        out['trades'] = out['trades'][-60:][::-1]
        return out
    finally:
        connection.close()
