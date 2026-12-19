"""Feed health seen by the VPS server: accepted / rejected MT5 payloads, quote age and clock skew.

Kept in memory and written to runtime/feed_health.json (at most every 10 s) so the Supabase worker can show on
the dashboard WHY quotes are not processed (e.g. STALE_OR_INVALID_QUOTE with a clock skew) even while
runtime/latest.json is not being updated. Never raises into the request path. No secrets."""
import json
import os
import threading
import time

_lock = threading.Lock()
_state = {'accepted': 0, 'rejected': 0, 'last_accept_utc': None, 'last_reject_utc': None, 'last_reject_reason': None,
          'last_quote_age_seconds': None, 'last_reject_quote_age_seconds': None, 'rejects_by_reason': {},
          'sender': None, 'server_started_utc': time.time()}
_written = [0.0]


def _age(payload):
    try:
        return round(time.time() - float(payload['quote']['time']), 2)
    except Exception:
        return None


def _sender(payload):
    s = payload.get('sender') if isinstance(payload, dict) else None
    return {k: s.get(k) for k in ('ea_version', 'age_seconds', 'warning', 'broker_offset_minutes', 'terminal_time',
                                  'gmt_time', 'not_sent_since', 'last_skip_reason') if k in s} if isinstance(s, dict) else None


def _write(runtime, force=False):
    now = time.time()
    if not force and now - _written[0] < 10:
        return
    _written[0] = now
    try:
        runtime.mkdir(exist_ok=True)
        tmp = runtime / 'feed_health.json.tmp'
        tmp.write_text(json.dumps(dict(_state, written_utc=now), allow_nan=False), encoding='utf-8')
        os.replace(tmp, runtime / 'feed_health.json')
    except Exception:
        pass


def record_accept(runtime, payload):
    try:
        with _lock:
            first = _state['accepted'] == 0
            _state['accepted'] += 1
            _state['last_accept_utc'] = time.time()
            _state['last_quote_age_seconds'] = _age(payload)
            _state['sender'] = _sender(payload)
            _write(runtime, force=first)
    except Exception:
        pass


def record_reject(runtime, payload, reason):
    try:
        with _lock:
            key = str(reason).split(':')[0][:40]
            _state['rejected'] += 1
            _state['rejects_by_reason'][key] = _state['rejects_by_reason'].get(key, 0) + 1
            fresh = _state['last_reject_reason'] != str(reason)[:80]
            _state['last_reject_utc'] = time.time()
            _state['last_reject_reason'] = str(reason)[:80]
            _state['last_reject_quote_age_seconds'] = _age(payload) if isinstance(payload, dict) else None
            if isinstance(payload, dict):
                _state['sender'] = _sender(payload) or _state['sender']
            _write(runtime, force=fresh)
    except Exception:
        pass


def summary():
    with _lock:
        return json.loads(json.dumps(_state))


def load(runtime, now=None):
    """For the Supabase worker: the last written file plus its age."""
    now = time.time() if now is None else now
    path = runtime / 'feed_health.json'
    if not path.exists():
        return {'status': 'NO_FEED_HEALTH_FILE'}
    data = json.loads(path.read_text(encoding='utf-8'))
    data['status'] = 'OK'
    data['file_age_seconds'] = round(now - data.get('written_utc', now), 1)
    return data
