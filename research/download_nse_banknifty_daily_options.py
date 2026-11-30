"""Download NSE BANKNIFTY daily option OHLC from official F&O UDiFF bhavcopies.

The selected two-year window (starting Dec-2024) is fully in the UDiFF era.
Each trading-day archive is fetched from NSE; weekends/holidays/missing archives are skipped.
No broker token or paid subscription is required.
"""
from __future__ import annotations

import argparse
import io
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{day}_F_0000.csv.zip"
FALLBACK = "https://archives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{day}_F_0000.csv.zip"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Referer": "https://www.nseindia.com/",
}

RENAME = {
    "TradDt": "date", "BizDt": "date", "TckrSymb": "underlying_symbol",
    "FinInstrmTp": "instrument_type", "XpryDt": "expiry", "StrkPric": "strike",
    "OptnTp": "option_type", "OpnPric": "open", "HghPric": "high",
    "LwPric": "low", "ClsPric": "close", "UndrlygPric": "underlying_close",
    "SttlmPric": "settlement", "OpnIntrst": "open_interest",
    "ChngInOpnIntrst": "oi_change", "TtlTradgVol": "volume",
    "NewBrdLotQty": "lot_size", "FinInstrmId": "instrument_id",
}

def fetch_day(session: requests.Session, day: date) -> pd.DataFrame | None:
    stamp = day.strftime("%Y%m%d")
    for template in (URL, FALLBACK):
        try:
            response = session.get(template.format(day=stamp), timeout=(10, 35))
            if response.status_code == 404:
                continue
            if response.status_code in (403, 429):
                time.sleep(2)
                continue
            response.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
                if not names:
                    continue
                with zf.open(names[0]) as fh:
                    return pd.read_csv(fh, low_memory=False)
        except (requests.RequestException, zipfile.BadZipFile, pd.errors.ParserError) as exc:
            print(f"  {stamp}: {type(exc).__name__}: {exc}")
    return None

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lookback-days", type=int, default=730)
    parser.add_argument("--end-date", default=None, help="YYYY-MM-DD; defaults to yesterday")
    parser.add_argument("--out", default="data/backtest/daily_options/BANKNIFTY_options_daily.csv")
    args = parser.parse_args()
    if not 30 <= args.lookback_days <= 730:
        raise SystemExit("--lookback-days must be between 30 and 730")
    end = date.fromisoformat(args.end_date) if args.end_date else date.today() - timedelta(days=1)
    start = end - timedelta(days=args.lookback_days - 1)
    if start < date(2024, 7, 8):
        raise SystemExit("This UDiFF-only downloader supports dates from 2024-07-08 onward.")

    session = requests.Session()
    session.headers.update(HEADERS)
    pieces = []
    attempted = found = 0
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            attempted += 1
            raw = fetch_day(session, cursor)
            if raw is not None:
                raw.columns = [str(c).strip() for c in raw.columns]
                if {"TckrSymb", "OptnTp", "XpryDt", "StrkPric"}.issubset(raw.columns):
                    d = raw[
                        raw["TckrSymb"].astype(str).str.upper().eq("BANKNIFTY")
                        & raw["FinInstrmTp"].astype(str).str.upper().eq("IDO")
                        & raw["OptnTp"].astype(str).str.upper().isin(["CE", "PE"])
                    ].copy()
                    if not d.empty:
                        d["download_date"] = cursor.isoformat()
                        pieces.append(d)
                        found += 1
                        print(f"{cursor}: {len(d):,} BANKNIFTY option rows")
                    else:
                        print(f"{cursor}: archive found, no BANKNIFTY option rows")
                else:
                    print(f"{cursor}: unexpected bhavcopy columns; skipped")
            else:
                print(f"{cursor}: no archive (holiday/non-trading day or NSE unavailable)")
            time.sleep(0.12)
        cursor += timedelta(days=1)

    if not pieces:
        raise SystemExit("No NSE option bhavcopy data downloaded. Check NSE archive access and retry.")
    data = pd.concat(pieces, ignore_index=True)
    data = data.rename(columns=RENAME)
    required = ["date", "underlying_symbol", "instrument_type", "expiry", "strike",
                "option_type", "open", "high", "low", "close", "underlying_close", "volume"]
    missing = [c for c in required if c not in data.columns]
    if missing:
        raise SystemExit(f"Bhavcopy missing required fields after mapping: {missing}")
    data["date"] = pd.to_datetime(data["date"], errors="coerce")
    data["expiry"] = pd.to_datetime(data["expiry"], errors="coerce")
    for col in ["strike", "open", "high", "low", "close", "underlying_close", "volume", "lot_size", "open_interest"]:
        if col in data:
            data[col] = pd.to_numeric(data[col], errors="coerce")
    data = data.dropna(subset=["date", "expiry", "strike", "open", "high", "low", "close", "underlying_close"])
    data = data[(data["open"] > 0) & (data["close"] > 0) & (data["volume"] > 0)]
    keep = [c for c in ["date", "underlying_symbol", "instrument_type", "instrument_id", "expiry",
            "strike", "option_type", "open", "high", "low", "close", "underlying_close",
            "settlement", "open_interest", "oi_change", "volume", "lot_size"] if c in data.columns]
    data = data[keep].drop_duplicates(["date", "expiry", "strike", "option_type"]).sort_values(
        ["date", "expiry", "strike", "option_type"])
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    data.to_csv(out, index=False)
    print(f"\nSaved {len(data):,} rows from {found} archive dates ({attempted} weekdays checked).")
    print(f"Date range: {data['date'].min().date()} to {data['date'].max().date()}")
    print(f"Contracts: {data[['expiry','strike','option_type']].drop_duplicates().shape[0]:,}")
    print(f"Output: {out}")

if __name__ == "__main__":
    main()
