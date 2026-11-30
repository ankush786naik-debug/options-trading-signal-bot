import logging
import pandas as pd

from indicators import calculate_indicators

logger = logging.getLogger(__name__)

# Support/resistance settings for completed 5-minute candles.
PIVOT_LEFT = 3
PIVOT_RIGHT = 2
LEVEL_LOOKBACK = 100
LEVEL_ATR_TOLERANCE = 0.35
MAX_LEVEL_DISTANCE_ATR = 1.25


def _valid_number(value):
    try:
        return pd.notna(float(value))
    except (TypeError, ValueError):
        return False


def _confirmed_pivot_levels(df):
    """Return confirmed swing lows/highs only; the latest two bars cannot be pivots."""
    supports = []
    resistances = []
    if df is None or len(df) < PIVOT_LEFT + PIVOT_RIGHT + 5:
        return supports, resistances

    start = max(PIVOT_LEFT, len(df) - LEVEL_LOOKBACK - PIVOT_RIGHT)
    stop = len(df) - PIVOT_RIGHT

    for i in range(start, stop):
        low = float(df.iloc[i]["low"])
        high = float(df.iloc[i]["high"])
        left = df.iloc[i - PIVOT_LEFT:i]
        right = df.iloc[i + 1:i + PIVOT_RIGHT + 1]

        if len(left) != PIVOT_LEFT or len(right) != PIVOT_RIGHT:
            continue

        if low <= float(left["low"].min()) and low < float(right["low"].min()):
            supports.append((i, low))
        if high >= float(left["high"].max()) and high > float(right["high"].max()):
            resistances.append((i, high))

    return supports, resistances


def analyze_setup(fast_df, slow_df, name="INDEX"):
    """Trade confirmed 5m support/resistance rejections with 15m trend confirmation."""
    if fast_df is None or slow_df is None:
        return None
    if len(fast_df) < 50 or len(slow_df) < 50:
        return None

    fast = fast_df.iloc[-1]
    previous = fast_df.iloc[-2]
    slow = slow_df.iloc[-1]

    required = ["open", "high", "low", "close", "atr", "timestamp"]
    if not all(_valid_number(fast.get(field)) for field in required):
        return None
    if not all(_valid_number(slow.get(field)) for field in ["ema9", "ema21", "close"]):
        return None

    atr = float(fast["atr"])
    if atr <= 0:
        return None

    supports, resistances = _confirmed_pivot_levels(fast_df)
    if not supports and not resistances:
        logger.info("%s: no confirmed swing support/resistance levels", name)
        return None

    close = float(fast["close"])
    open_price = float(fast["open"])
    high = float(fast["high"])
    low = float(fast["low"])
    body = max(abs(close - open_price), atr * 0.02)
    tolerance = max(atr * LEVEL_ATR_TOLERANCE, 0.05)
    max_distance = atr * MAX_LEVEL_DISTANCE_ATR

    # Select the nearest recently confirmed level that price has actually tested.
    support_candidates = [
        (idx, level) for idx, level in supports
        if abs(low - level) <= max_distance and low <= level + tolerance
        and close > level
    ]
    resistance_candidates = [
        (idx, level) for idx, level in resistances
        if abs(high - level) <= max_distance and high >= level - tolerance
        and close < level
    ]

    support = max(support_candidates, key=lambda item: item[0])[1] if support_candidates else None
    resistance = max(resistance_candidates, key=lambda item: item[0])[1] if resistance_candidates else None

    bullish_rejection = (
        support is not None
        and close > open_price
        and close > float(previous["close"])
        and (min(open_price, close) - low) >= body * 0.35
        and float(slow["ema9"]) > float(slow["ema21"])
    )
    bearish_rejection = (
        resistance is not None
        and close < open_price
        and close < float(previous["close"])
        and (high - max(open_price, close)) >= body * 0.35
        and float(slow["ema9"]) < float(slow["ema21"])
    )

    if bullish_rejection == bearish_rejection:
        return None

    is_call = bullish_rejection
    side = "CALL" if is_call else "PUT"
    level = support if is_call else resistance
    invalidation = level - tolerance if is_call else level + tolerance
    risk = max(abs(close - invalidation), atr * 0.5)
    target = close + (2.0 * risk if is_call else -2.0 * risk)

    reasons = [
        f"Confirmed 5m {'support' if is_call else 'resistance'} rejection at {level:.2f}",
        "Completed 5m candle confirms bullish rejection" if is_call else "Completed 5m candle confirms bearish rejection",
        "15m EMA 9/21 trend confirms direction",
        f"Underlying invalidation: {invalidation:.2f}",
        f"Underlying 2R target: {target:.2f}",
    ]

    return {
        "symbol": name,
        "side": side,
        "score": 100,
        "reasons": reasons,
        "spot": close,
        "rsi": float(fast["rsi"]) if _valid_number(fast.get("rsi")) else 0.0,
        "adx": float(fast["adx"]) if _valid_number(fast.get("adx")) else 0.0,
        "vwap": float(fast["vwap"]) if _valid_number(fast.get("vwap")) else 0.0,
        "atr": atr,
        "underlying_stop": round(invalidation, 2),
        "underlying_target": round(target, 2),
        "support": round(support, 2) if support is not None else None,
        "resistance": round(resistance, 2) if resistance is not None else None,
        "higher_timeframe_trend": "Bullish" if is_call else "Bearish",
        "pullback_levels": ["Support" if is_call else "Resistance"],
        "timestamp": str(fast["timestamp"]),
    }


def generate_signal(name, candles5, candles15):
    fast_df = calculate_indicators(candles5)
    slow_df = calculate_indicators(candles15)
    signal = analyze_setup(fast_df, slow_df, name)

    if signal:
        logger.info(
            "%s VALID %s | spot=%.2f support=%s resistance=%s",
            name, signal["side"], signal["spot"],
            signal["support"], signal["resistance"]
        )
    else:
        logger.info("%s: no confirmed support/resistance trade setup", name)

    return signal
