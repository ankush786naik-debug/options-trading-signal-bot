import logging
import os
from time import sleep
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from config import UNDERLYINGS, validate_config, LOG_LEVEL
from upstox_client import UpstoxClient
from strategy import generate_signal
from option_selector import select_option
from risk_manager import calculate_trade
from telegram_bot import send_message, format_signal
from trade_manager import signal_exists, record_signal

IST = ZoneInfo("Asia/Kolkata")
SCAN_INTERVAL_SECONDS = 300
RUN_ONCE = os.getenv("RUN_ONCE", "false").strip().lower() == "true"

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(message)s"
)


def market_is_open():
    now = datetime.now(IST)
    return now.weekday() < 5 and time(9, 20) <= now.time() <= time(14, 45)


def parse_candle_time(candle):
    timestamp = datetime.fromisoformat(str(candle[0]).replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=IST)
    return timestamp.astimezone(IST)


def get_completed_candles(candles, interval):
    if not candles:
        return []

    now = datetime.now(IST)
    completed = []
    seen = set()

    for candle in candles:
        try:
            if not isinstance(candle, list) or len(candle) < 6:
                continue
            candle_time = parse_candle_time(candle)
            if candle_time + timedelta(minutes=interval) <= now:
                completed.append((candle_time, candle))
        except (ValueError, TypeError, IndexError):
            logging.warning("Skipping invalid candle timestamp")

    completed.sort(key=lambda item: item[0])
    result = []
    for candle_time, candle in completed:
        if candle_time not in seen:
            result.append(candle)
            seen.add(candle_time)
    return result


def candle_data_is_fresh(candles, interval):
    if not candles:
        return False
    try:
        latest_end = parse_candle_time(candles[-1]) + timedelta(minutes=interval)
        age = datetime.now(IST) - latest_end
        return timedelta(0) <= age <= timedelta(minutes=interval * 2)
    except (ValueError, TypeError, IndexError):
        return False


def scan_underlying(client, name, instrument_key):
    logging.info("Scanning %s", name)
    raw_5m = client.intraday_candles(instrument_key, 5)
    raw_15m = client.intraday_candles(instrument_key, 15)
    candles5 = get_completed_candles(raw_5m, 5)
    candles15 = get_completed_candles(raw_15m, 15)

    logging.info("%s candle counts: 5m=%d, 15m=%d", name, len(candles5), len(candles15))

    if len(candles5) < 50 or len(candles15) < 50:
        logging.info("%s: waiting for sufficient completed candles", name)
        return

    if not candle_data_is_fresh(candles5, 5) or not candle_data_is_fresh(candles15, 15):
        logging.info("%s: waiting for fresh 5m/15m candle data", name)
        return

    signal = generate_signal(name, candles5, candles15)
    if not signal:
        # Intentionally silent on Telegram when no setup exists.
        return

    expiry = client.get_nearest_expiry(instrument_key)
    chain = client.option_chain(instrument_key, expiry)
    option = select_option(chain, signal["side"])
    if not option:
        logging.info("%s: setup found but no liquid ATM/ITM option; no alert", name)
        return

    trade = calculate_trade(option)
    if not trade:
        logging.info("%s: setup found but option premium invalid; no alert", name)
        return

    final_signal = {**signal, **trade, "expiry": expiry}
    if signal_exists(trade["instrument_key"], signal["timestamp"]):
        logging.info("%s: duplicate signal for completed candle ignored", name)
        return

    # A fresh signal on a new completed 5m candle is eligible for an alert.
    message = format_signal(final_signal)
    logging.info("Sending actionable signal for %s", name)
    if send_message(message):
        record_signal(final_signal)
        logging.info("%s: signal sent and recorded", name)
    else:
        logging.warning("%s: Telegram delivery was not confirmed", name)


def run_scan_cycle(client):
    if not market_is_open():
        logging.info("Outside configured market window; no Telegram status message.")
        return

    logging.info("Starting 5-minute support/resistance scan cycle.")
    for name, instrument_key in UNDERLYINGS.items():
        try:
            scan_underlying(client, name, instrument_key)
        except Exception as error:
            # Errors stay in Actions logs; no repetitive Telegram error messages.
            logging.exception("Failed scanning %s: %s", name, type(error).__name__)


def main():
    validate_config()
    client = UpstoxClient()
    logging.info("OPTIONS SIGNAL BOT STARTED")
    logging.info("Monitoring NIFTY, BANKNIFTY and SENSEX.")
    logging.info("Scan interval: 5 minutes. Telegram sends actionable setups only.")

    if RUN_ONCE:
        run_scan_cycle(client)
        logging.info("RUN_ONCE=true: exiting after one scan cycle.")
        return

    while True:
        try:
            if datetime.now(IST).time() >= time(14, 45):
                logging.info("Market scan session finished for today.")
                break

            run_scan_cycle(client)

            if datetime.now(IST).time() >= time(14, 45):
                logging.info("Market scan session finished for today.")
                break

            now = datetime.now(IST)
            seconds_to_next = SCAN_INTERVAL_SECONDS - (
                (now.minute * 60 + now.second) % SCAN_INTERVAL_SECONDS
            )
            logging.info("Next scan at next 5-minute boundary in %s seconds.", seconds_to_next)
            sleep(seconds_to_next)
        except KeyboardInterrupt:
            logging.info("Bot stopped manually.")
            break
        except Exception:
            logging.exception("Unexpected scanner error; retrying after 5 minutes.")
            sleep(SCAN_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
