import os, json, requests
import pandas as pd
import yfinance as yf

def send(text):
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
        data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text}, timeout=20)
    if not r.ok:
        raise RuntimeError(f"telegram error {r.status_code}")

try:
    state = json.load(open("state.json"))
except FileNotFoundError:
    state = {}

if os.environ.get("EVENT") == "workflow_dispatch":
    send("ربات وصل شد ✅")

for name, s in {"طلا": "GC=F", "شاخص دلار": "DX-Y.NYB", "بیت‌کوین": "BTC-USD"}.items():
    try:
        d = yf.Ticker(s).history(period="5d", interval="15m").dropna()
        now = pd.Timestamp.now(tz=d.index.tz)
        d = d[d.index + pd.Timedelta("15min") <= now]
        if len(d) < 50 or now - d.index[-1] > pd.Timedelta("60min"):
            continue
        c = d["Close"]
        price = float(c.iloc[-1])
        fast = c.ewm(span=20).mean().iloc[-1]
        slow = c.ewm(span=50).mean().iloc[-1]
        atr = float((d["High"] - d["Low"]).tail(14).mean())
        side = 1 if price > fast > slow else -1 if price < fast < slow else 0
        x = state.get(s, {})
        if x.get("k"):
            k, sl, tp = x["k"], x["sl"], x["tp"]
            why = None
            for _, row in d[d.index > pd.Timestamp(x["seen"])].iterrows():
                if (row["Low"] <= sl) if k == 1 else (row["High"] >= sl):
                    why = f"حد ضرر خورد ({sl:,.2f})"
                elif (row["High"] >= tp) if k == 1 else (row["Low"] <= tp):
                    why = f"حد سود خورد ({tp:,.2f})"
                if why:
                    break
            if not why and side == -k:
                why = f"روند برگشت، خروج ({price:,.2f})"
            if why:
                send(f"{name}: ⛔ {why}")
                x = {"last": side}
            else:
                x.update(seen=str(d.index[-1]), last=side)
        elif side and side != x.get("last"):
            sl, tp = price - side*1.5*atr, price + side*3*atr
            send(f"{name}: {'خرید 🟢 BUY' if side == 1 else 'فروش 🔴 SELL'}\n"
                 f"حجم: 0.01\nورود: {price:,.2f}\nSL: {sl:,.2f}\nTP: {tp:,.2f}")
            x = {"k": side, "sl": sl, "tp": tp, "seen": str(d.index[-1]), "last": side}
        else:
            x = {"last": side}
        state[s] = x
    except Exception as e:
        print(name, type(e).__name__)

json.dump(state, open("state.json", "w"))
