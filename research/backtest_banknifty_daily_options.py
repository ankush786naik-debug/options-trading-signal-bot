"""Research-only daily BANKNIFTY option-premium backtest.

Signal: BANKNIFTY underlying reference close vs 20/50-session moving averages.
Trade: nearest-expiry liquid ATM/ITM CE in uptrend or PE in downtrend.
Entry: next session option open; exit on premium stop/target, max holding days,
or expiry. Daily OHLC cannot determine intraday event order, so if SL and target
are both touched on one day, the conservative stop-first assumption is used.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import numpy as np
import pandas as pd

def load_data(path):
    d = pd.read_csv(path)
    d["date"] = pd.to_datetime(d["date"], errors="coerce").dt.normalize()
    d["expiry"] = pd.to_datetime(d["expiry"], errors="coerce").dt.normalize()
    for c in ["strike","open","high","low","close","underlying_close","volume","lot_size"]:
        if c in d: d[c] = pd.to_numeric(d[c], errors="coerce")
    d["option_type"] = d["option_type"].astype(str).str.upper()
    d = d.dropna(subset=["date","expiry","strike","open","high","low","close","underlying_close"])
    return d.sort_values(["date","expiry","strike"]).reset_index(drop=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--input",default="data/backtest/daily_options/BANKNIFTY_options_daily.csv")
    p.add_argument("--stop-loss",type=float,default=25.0)
    p.add_argument("--target",type=float,default=40.0)
    p.add_argument("--max-hold-days",type=int,default=5)
    p.add_argument("--capital",type=float,default=100000.0)
    p.add_argument("--risk-per-trade",type=float,default=0.01)
    p.add_argument("--out-dir",default="research/backtest_results/daily")
    a=p.parse_args()
    d=load_data(a.input)
    if d.empty: raise SystemExit("No valid option rows.")
    underlying=d.groupby("date")["underlying_close"].median().sort_index().to_frame()
    underlying["sma20"]=underlying["underlying_close"].rolling(20,min_periods=20).mean()
    underlying["sma50"]=underlying["underlying_close"].rolling(50,min_periods=50).mean()
    underlying["signal"]=np.where((underlying["underlying_close"]>underlying["sma20"])&(underlying["sma20"]>underlying["sma50"]),1,
                           np.where((underlying["underlying_close"]<underlying["sma20"])&(underlying["sma20"]<underlying["sma50"]),-1,0))
    dates=list(underlying.index)
    bydate={dt:g for dt,g in d.groupby("date")}
    trades=[]
    i=50
    while i < len(dates)-1:
        signal_date=dates[i]
        side=int(underlying.loc[signal_date,"signal"])
        if side==0: i+=1; continue
        entry_date=dates[i+1]
        spot=float(underlying.loc[signal_date,"underlying_close"])
        g=bydate.get(entry_date,pd.DataFrame())
        typ="CE" if side==1 else "PE"
        eligible=g[(g["option_type"]==typ)&(g["expiry"]>=entry_date)&(g["volume"]>0)].copy()
        eligible=eligible[(eligible["strike"]<=spot) if side==1 else (eligible["strike"]>=spot)]
        if eligible.empty: i+=1; continue
        eligible["expiry_days"]=(eligible["expiry"]-entry_date).dt.days
        eligible["distance"]=(eligible["strike"]-spot).abs()
        contract=eligible.sort_values(["expiry_days","distance","volume"],ascending=[True,True,False]).iloc[0]
        entry=float(contract["open"])
        if not np.isfinite(entry) or entry<=0: i+=1; continue
        stop=entry*(1-a.stop_loss/100); target=entry*(1+a.target/100)
        exit_price=None; exit_date=None; reason=None
        key=(contract["expiry"],float(contract["strike"]),typ)
        for future_date in dates[i+1:min(i+1+a.max_hold_days,len(dates))]:
            rows=bydate.get(future_date,pd.DataFrame())
            match=rows[(rows["expiry"]==key[0])&(rows["strike"]==key[1])&(rows["option_type"]==key[2])]
            if match.empty: continue
            bar=match.iloc[0]
            if float(bar["low"])<=stop:
                exit_price=stop; reason="STOP"; exit_date=future_date; break
            if float(bar["high"])>=target:
                exit_price=target; reason="TARGET"; exit_date=future_date; break
            if future_date>=key[0]:
                exit_price=float(bar["close"]); reason="EXPIRY"; exit_date=future_date; break
            exit_price=float(bar["close"]); exit_date=future_date; reason="TIME"
        if exit_price is None: i+=1; continue
        lot=float(contract.get("lot_size",1) or 1)
        pnl=(exit_price-entry)*lot
        risk_per_unit=max(entry-stop,0.01)
        qty_lots=max(1,int((a.capital*a.risk_per_trade)/(risk_per_unit*lot))) if lot>0 else 1
        trades.append({"signal_date":signal_date,"entry_date":entry_date,"exit_date":exit_date,
            "side":"CALL" if side==1 else "PUT","expiry":key[0],"strike":key[1],"lot_size":lot,
            "entry_premium":entry,"exit_premium":exit_price,"exit_reason":reason,
            "lots":qty_lots,"pnl_per_lot":round(pnl,2),"net_pnl":round(pnl*qty_lots,2),
            "return_pct":round((exit_price-entry)/entry*100,2)})
        # one position at a time; advance past exit date
        i=max(i+1, next((j+1 for j,x in enumerate(dates) if x==exit_date),i+1))
    t=pd.DataFrame(trades)
    out=Path(a.out_dir); out.mkdir(parents=True,exist_ok=True)
    t.to_csv(out/"BANKNIFTY_daily_options_trades.csv",index=False)
    if t.empty:
        summary={"trades":0,"win_rate_pct":0,"net_pnl":0,"profit_factor":0,"max_drawdown":0}
    else:
        wins=t.loc[t.net_pnl>0,"net_pnl"].sum(); losses=-t.loc[t.net_pnl<0,"net_pnl"].sum()
        equity=t.net_pnl.cumsum(); dd=equity-equity.cummax()
        summary={"trades":len(t),"win_rate_pct":round((t.net_pnl>0).mean()*100,2),
            "net_pnl":round(t.net_pnl.sum(),2),"profit_factor":round(wins/losses,3) if losses else 999,
            "avg_return_pct":round(t.return_pct.mean(),2),"max_drawdown":round(dd.min(),2)}
    pd.DataFrame([summary]).to_csv(out/"BANKNIFTY_daily_options_summary.csv",index=False)
    print("SUMMARY",summary)
    print(f"Saved results under {out}")

if __name__=="__main__": main()
