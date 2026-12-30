"""آزمایش قانون‌های سیگنال روی داده گذشته طلا؛ نتیجه به تلگرام فرستاده می‌شود"""
import os, requests
import pandas as pd
import yfinance as yf

COST = 0.3  # هزینه تقریبی هر معامله (اسپرد و لغزش) به دلار


def prepare(d):
    c = d["Close"]
    d = d.copy()
    fast, slow = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    d["side"] = 0
    d.loc[(c > fast) & (fast > slow), "side"] = 1
    d.loc[(c < fast) & (fast < slow), "side"] = -1
    d["atr"] = (d["High"] - d["Low"]).rolling(14).mean()
    diff = c.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    down = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi"] = 100 * up / (up + down)
    # روند یک‌ساعته: فقط از ساعت‌های کامل‌شده (بدون نگاه به آینده)
    h = c.resample("1h").last().dropna()
    trend = (h.ewm(span=20).mean() > h.ewm(span=50).mean()).map({True: 1, False: -1})
    trend.index = trend.index + pd.Timedelta("1h")
    d["htf"] = trend.reindex(d.index + pd.Timedelta("15min"), method="ffill").values
    return d


def run(d, sl_mult=1.5, tp_mult=3.0, use_htf=False, use_rsi=False):
    trades, pos, last = [], None, 0
    for t, r in d.iloc[50:].iterrows():
        side, price = int(r["side"]), float(r["Close"])
        if pos:
            k, sl, tp, entry = pos
            out = None
            if (r["Low"] <= sl) if k == 1 else (r["High"] >= sl):
                out = sl
            elif (r["High"] >= tp) if k == 1 else (r["Low"] <= tp):
                out = tp
            elif side == -k:
                out = price
            if out is not None:
                trades.append((t, (out - entry) * k - COST))
                pos = None
        elif side and side != last:
            ok = not (use_htf and r["htf"] != side)
            if use_rsi and ((side == 1 and r["rsi"] > 70) or (side == -1 and r["rsi"] < 30)):
                ok = False
            if ok:
                pos = (side, price - side * sl_mult * r["atr"], price + side * tp_mult * r["atr"], price)
        last = side
    return trades


def stats(trades):
    if not trades:
        return "بدون معامله"
    p = [x for _, x in trades]
    win = 100 * sum(x > 0 for x in p) / len(p)
    return f"{len(p)} معامله | برد {win:.0f}% | جمع {sum(p):+.1f}$"


VARIANTS = [
    ("A) قانون فعلی", {}),
    ("B) فیلتر روند یک‌ساعته", {"use_htf": True}),
    ("C) روند یک‌ساعته + RSI", {"use_htf": True, "use_rsi": True}),
    ("D) روند یک‌ساعته + حد سود نزدیک‌تر", {"use_htf": True, "tp_mult": 1.5}),
]


def report(d):
    d = prepare(d)
    mid = d.index[len(d) // 2]
    lines = [f"🧪 آزمایش طلا، کندل ۱۵ دقیقه\n{d.index[0]:%Y-%m-%d} تا {d.index[-1]:%Y-%m-%d}",
             "داده فیوچرز؛ برای هر اونس (حجم ۰٫۰۱)"]
    for name, kw in VARIANTS:
        tr = run(d, **kw)
        lines.append(f"\n{name}\nکل: {stats(tr)}\n"
                     f"نیمه اول: {stats([x for x in tr if x[0] < mid])}\n"
                     f"نیمه دوم: {stats([x for x in tr if x[0] >= mid])}")
    lines.append("\nنتیجه گذشته، آینده را تضمین نمی‌کند.")
    return "\n".join(lines)


if __name__ == "__main__":
    data = yf.Ticker("GC=F").history(period="60d", interval="15m").dropna()
    text = report(data)
    print(text)
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[:4000]}, timeout=20)
    if not r.ok:
        raise SystemExit(f"telegram error {r.status_code}")
