"""Validate the wire contract before changing any persistent trading state."""
import math
import time

PERIODS = {"H4": 14400, "H1": 3600, "M15": 900, "M5": 300}
# A quote up to 15 s "in the future" is accepted: the VPS clock drifted 7.85 s ahead of the broker once
# (14-16 Dec 2026) and every quote was rejected. The skew is recorded by data_feed.feed_health.
CLOCK_TOLERANCE_SECONDS = 15


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("NON_FINITE_NUMBER")
    return float(value)


def validate(payload, now=None):
    now = time.time() if now is None else now
    if payload.get("schema_version") != 2 or payload.get("symbol") != "XAUUSD":
        raise ValueError("UNSUPPORTED_FEED")
    quote = payload["quote"]
    stamp, bid, ask = (number(quote[key]) for key in ("time", "bid", "ask"))
    if not -CLOCK_TOLERANCE_SECONDS <= now - stamp <= 30 or not 0 < bid <= ask:
        raise ValueError("STALE_OR_INVALID_QUOTE")
    if payload.get("bar_clock") != "UTC":
        raise ValueError("BAR_CLOCK_MUST_BE_UTC")
    histories = payload["candles"]
    for tf, period in PERIODS.items():
        bars = histories[tf]
        if not isinstance(bars, list) or not 60 <= len(bars) <= 500:
            raise ValueError("INSUFFICIENT_HISTORY:" + tf)
        previous = None
        for bar in bars:
            stamp_bar = number(bar["time"])
            o, h, l, c, v = (number(bar[k]) for k in ("open", "high", "low", "close", "volume"))
            if min(o, h, l, c) <= 0 or v < 0 or not l <= min(o, c) <= max(o, c) <= h:
                raise ValueError("INVALID_CANDLE:" + tf)
            if stamp_bar + period > stamp + 1 or (previous is not None and stamp_bar <= previous):
                raise ValueError("OPEN_OR_UNORDERED_CANDLE:" + tf)
            previous = stamp_bar
    check_fresh_history(histories, stamp)
    return payload


def check_fresh_history(histories, stamp):
    """V3 (project 9187): history must be fresh, but time in which the market was closed does not count.
    M5: the open-market time since its last bar ended must not exceed one period + 30 s.
    H4/H1/M15: stale only if a period that has already closed contains M5 bars (= the market traded in it) but the
    bar is missing from that timeframe. Before V3 the rule was plain clock time, so every morning after the 18:00 ET
    reopen (and for hours after weekends/holidays) all quotes were rejected until a fresh H1/H4 bar had closed."""
    from core.market_hours import expected_feed_seconds
    m5 = histories["M5"]
    m5_end = number(m5[-1]["time"]) + PERIODS["M5"]
    if stamp - m5_end > PERIODS["M5"] + 30 and expected_feed_seconds(m5_end, stamp) > PERIODS["M5"] + 30:
        raise ValueError("STALE_HISTORY:M5")
    m5_starts = [number(bar["time"]) for bar in m5]
    for tf in ("M15", "H1", "H4"):
        period = PERIODS[tf]
        last_end = number(histories[tf][-1]["time"]) + period
        if stamp < last_end + period + 30:
            continue                                   # the next bar of this timeframe may not have closed yet
        if any(last_end <= t < last_end + period for t in m5_starts):
            raise ValueError("STALE_HISTORY:" + tf)
