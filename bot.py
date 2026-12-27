import os, io, json, requests
import xml.etree.ElementTree as ET
import pandas as pd
import yfinance as yf
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# ===== تنظیمات =====
LOT = 0.01
REPORT_EVERY = 3500          # گزارش ساعتی (ثانیه)
ORDER_TICKETS = True         # برگه سفارش؛ اجرا با خود شما
ASSETS = [("طلا XAUUSD", "XAUUSD", "GC=F"), ("بیت‌کوین", "BTCUSD", "BTC-USD"),
          ("شاخص دلار", "DXY", "DX-Y.NYB")]
NEWS = {"طلا": "قیمت جهانی طلا", "دلار و فارکس": "فارکس دلار یورو",
        "ارز دیجیتال": "بیت‌کوین ارز دیجیتال", "نفت": "قیمت جهانی نفت",
        "بورس آمریکا": "بورس آمریکا", "اقتصاد": "فدرال رزرو نرخ بهره تورم"}
API = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}"
CHAT = os.environ["TELEGRAM_CHAT_ID"]
MANUAL = os.environ.get("EVENT") == "workflow_dispatch"


def send(text):
    r = requests.post(f"{API}/sendMessage", data={"chat_id": CHAT, "text": text[:4000]}, timeout=20)
    if not r.ok:
        raise RuntimeError(f"telegram error {r.status_code}")


def log(state, text):
    journal = state.setdefault("journal", [])
    journal.append({"time": str(pd.Timestamp.now(tz="UTC")), "text": text})
    del journal[:-500]


def ema_side(c):
    fast = c.ewm(span=20).mean().iloc[-1]
    slow = c.ewm(span=50).mean().iloc[-1]
    return 1 if c.iloc[-1] > fast > slow else -1 if c.iloc[-1] < fast < slow else 0


def signal(state, name, code, s):
    d = yf.Ticker(s).history(period="5d", interval="15m").dropna()
    now = pd.Timestamp.now(tz=d.index.tz)
    d = d[d.index + pd.Timedelta("15min") <= now]
    if len(d) < 50 or now - d.index[-1] > pd.Timedelta("60min"):
        return
    price = float(d["Close"].iloc[-1])
    atr = float((d["High"] - d["Low"]).tail(14).mean())
    side = ema_side(d["Close"])
    x = state.get(s, {})
    seen = str(d.index[-1])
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
            text = f"{name}: ⛔ خروج\n{why}\nاگر معامله باز است، بررسی و خودتان ببندید."
            send(text)
            log(state, text)
            state[s] = {"last": side}
        else:
            x.update(seen=seen, last=side)
            state[s] = x
    elif side and side != x.get("last"):
        sl, tp = price - side * 1.5 * atr, price + side * 3 * atr
        word = "BUY خرید 🟢" if side == 1 else "SELL فروش 🔴"
        text = f"{name}: {word}\nورود: {price:,.2f}\nSL: {sl:,.2f}\nTP: {tp:,.2f}"
        if ORDER_TICKETS and code != "DXY":
            text += (f"\n\n📋 برگه سفارش (خودتان اجرا کنید)\nنماد: {code}\nحجم: {LOT}\n"
                     f"دکمه: {word.split()[0]}\nفاصله SL: {abs(price-sl):,.2f}\n"
                     f"فاصله TP: {abs(tp-price):,.2f}\nاول قیمت بروکر را بررسی کنید.")
        send(text)
        log(state, text)
        state[s] = {"k": side, "sl": sl, "tp": tp, "seen": seen, "last": side}
    else:
        state[s] = {"last": side}


def report(name, code, s):
    c = yf.Ticker(s).history(period="6mo")["Close"].dropna()
    diff = c.diff()
    gain = diff.clip(lower=0).rolling(14).mean()
    loss = -diff.clip(upper=0).rolling(14).mean()
    rsi = 100 * gain / (gain + loss)
    ema20, ema50 = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    low, high = c.tail(20).min(), c.tail(20).max()
    trend = {1: "صعودی 📈", -1: "نزولی 📉", 0: "خنثی ➖"}[ema_side(c)]
    text = (f"📊 {name}\nقیمت: {c.iloc[-1]:,.2f}\nروند روزانه: {trend}\n"
            f"RSI: {rsi.iloc[-1]:.0f}\nحمایت: {low:,.2f}\nمقاومت: {high:,.2f}")
    fig, (a, b) = plt.subplots(2, 1, figsize=(8, 8), sharex=True,
                               gridspec_kw={"height_ratios": [3, 1]})
    a.plot(c, label="Price")
    a.plot(ema20, label="EMA20")
    a.plot(ema50, label="EMA50")
    a.axhline(low, color="green", ls="--", label="Support")
    a.axhline(high, color="red", ls="--", label="Resistance")
    a.set_title(f"{code} daily")
    a.legend()
    b.plot(rsi, color="purple")
    b.axhline(70, color="red", ls=":")
    b.axhline(30, color="green", ls=":")
    b.set_title("RSI 14")
    fig.autofmt_xdate()
    f = io.BytesIO()
    fig.savefig(f, format="png", dpi=110)
    plt.close(fig)
    r = requests.post(f"{API}/sendPhoto", data={"chat_id": CHAT, "caption": text},
                      files={"photo": ("chart.png", f.getvalue())}, timeout=30)
    if not r.ok:
        raise RuntimeError(f"telegram error {r.status_code}")


def news(title, query):
    r = requests.get("https://news.google.com/rss/search",
                     params={"q": query + " when:1d", "hl": "fa", "gl": "IR", "ceid": "IR:fa"},
                     timeout=20)
    items = ET.fromstring(r.content).findall(".//item")[:3]
    if items:
        send(f"📰 {title}\n\n" + "\n\n".join("• " + i.findtext("title") for i in items))


def safe(label, fn, *args):
    try:
        fn(*args)
    except Exception as e:
        print(label, type(e).__name__)


def main():
    try:
        with open("state.json") as f:
            state = json.load(f)
    except (FileNotFoundError, ValueError):
        state = {}
    if MANUAL:
        send("ربات وصل شد ✅")
    for name, code, s in ASSETS:
        safe(name, signal, state, name, code, s)
    now = pd.Timestamp.now(tz="UTC").timestamp()
    if MANUAL or now - state.get("report", 0) >= REPORT_EVERY:
        for name, code, s in ASSETS:
            safe(name, report, name, code, s)
        for title, query in NEWS.items():
            safe(title, news, title, query)
        state["report"] = now
    with open("state.json", "w") as f:
        json.dump(state, f, ensure_ascii=False)


main()
