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
ASSETS = [("طلا XAUUSD", "XAUUSD", "GC=F")]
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


LOTS = [0.01, 0.02, 0.05]
FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa(v):
    return f"{v:,.2f}".removesuffix(".00")


def api(method, **data):
    r = requests.post(f"{API}/{method}", json=data, timeout=20)
    if not r.ok:
        raise RuntimeError(f"telegram error {r.status_code}")
    return r.json().get("result")


def keyboard(cid, side):
    word, en = ("خرید", "Buy") if side == 1 else ("فروش", "Sell")
    b = lambda text, act, **kw: {"text": text, "callback_data": f"{act}:{cid}", **kw}
    # تلگرام در چیدمان، دکمه اول را سمت چپ می‌گذارد
    return {"inline_keyboard": [
        [b("رد | Reject", "no", style="danger"), b(f"تأیید {word} | {en}", "ok", style="success")],
        [b("تحلیل | Analyze", "re"), b("حجم | Lot", "lot")]]}


def card_text(c, title):
    note = ("اعداد زیر صرفاً برای نمایش هستند و سیگنال واقعی محسوب نمی‌شوند.\n"
            "Sample only, not a real signal." if c.get("sample")
            else "معامله خودکار باز نمی‌شود؛ قیمت بروکر را بررسی کنید.\n"
                 "No auto-trading. Check your broker price.")
    en = {"سیگنال": "Signal", "نمونه سیگنال فرضی": "Sample signal"}.get(title, "Get ready")
    side = "خرید / BUY 🟢" if c["side"] == 1 else "فروش / SELL 🔴"
    lot = "" if c["lot"] == LOT else f"\nحجم / Lot: {c['lot']}"
    return (f"<b>{title} — {c['code']}</b>\n<b>{en}</b>\n{side}\n\n<i>{note}</i>\n\n"
            f"ورود / Entry: {fa(c['price'])}\n"
            f"حد ضرر / Stop Loss: {fa(c['sl'])}\n"
            f"حد سود / Take Profit: {fa(c['tp'])}{lot}")


def send_card(state, title, code, side, price, sl, tp, sample=False):
    state["card_no"] = state.get("card_no", 0) + 1
    cid = str(state["card_no"])
    c = {"title": title, "code": code, "side": side, "price": price,
         "sl": sl, "tp": tp, "lot": LOT, "sample": sample}
    cards = state.setdefault("cards", {})
    cards[cid] = c
    for old in list(cards)[:-30]:
        del cards[old]
    text = card_text(c, title)
    api("sendMessage", chat_id=CHAT, text=text, parse_mode="HTML",
        reply_markup=keyboard(cid, side))
    return text


def handle_buttons(state):
    """دکمه‌هایی که از اجرای قبلی تا حالا زده شده‌اند"""
    updates = api("getUpdates", offset=state.get("offset", 0), timeout=0,
                  allowed_updates=["callback_query"])
    for u in updates:
        state["offset"] = u["update_id"] + 1
        q = u.get("callback_query")
        if not q or str(q.get("message", {}).get("chat", {}).get("id")) != str(CHAT):
            continue
        safe("button", button, state, q)


def button(state, q):
    try:
        api("answerCallbackQuery", callback_query_id=q["id"])
    except RuntimeError:
        pass  # مهلت پاسخ تلگرام گذشته است
    act, _, cid = q.get("data", "").partition(":")
    c = state.get("cards", {}).get(cid)
    if not c:
        return
    msg = {"chat_id": CHAT, "message_id": q["message"]["message_id"]}
    if act == "lot":
        c["lot"] = LOTS[(LOTS.index(c["lot"]) + 1) % len(LOTS)] if c["lot"] in LOTS else LOTS[0]
        api("editMessageText", **msg, text=card_text(c, c["title"]), parse_mode="HTML",
            reply_markup=keyboard(cid, c["side"]))
    elif act in ("ok", "no"):
        api("editMessageReplyMarkup", **msg, reply_markup={"inline_keyboard": []})
        if c.get("sample"):
            send("این فقط نمونه است؛ معامله‌ای باز نکنید.")
            return
        if act == "ok":
            word = "BUY" if c["side"] == 1 else "SELL"
            send(f"✅ تأیید شد — خودتان باز کنید\n\n{c['code']} {word}\nحجم: {c['lot']}\n"
                 f"ورود: {c['price']:,.2f}\nحد ضرر: {c['sl']:,.2f}\nحد سود: {c['tp']:,.2f}\n\n"
                 "⚠️ ممکن است قیمت از زمان سیگنال تغییر کرده باشد.")
        else:
            send("❌ معامله رد شد.")
        log(state, f"{c['code']}: {act} ({c['lot']})")
    elif act == "re":
        for name, code, s in ASSETS:
            safe(name, report, name, code, s)


def ema_side(c):
    fast = c.ewm(span=20).mean().iloc[-1]
    slow = c.ewm(span=50).mean().iloc[-1]
    return 1 if c.iloc[-1] > fast > slow else -1 if c.iloc[-1] < fast < slow else 0


def early(state, code, s, live, atr):
    """آماده‌باش: کندل هنوز بسته نشده ولی شرط سیگنال برقرار است"""
    x = state.get(s, {})
    side = ema_side(live["Close"])
    candle = str(live.index[-1])
    if x.get("k") or not side or side == x.get("last") or state.get("warn") == candle:
        return
    price = float(live["Close"].iloc[-1])
    sl, tp = price - side * 1.5 * atr, price + side * 3 * atr
    send_card(state, "آماده‌باش (هنوز قطعی نیست)", code, side, price, sl, tp)
    state["warn"] = candle


def signal(state, name, code, s):
    d = yf.Ticker(s).history(period="5d", interval="15m").dropna()
    now = pd.Timestamp.now(tz=d.index.tz)
    live = d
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
        word = "خرید 🟢" if side == 1 else "فروش 🔴"
        text = send_card(state, "سیگنال", code, side, price, sl, tp)
        log(state, text)
        state[s] = {"k": side, "sl": sl, "tp": tp, "seen": seen, "last": side}
    else:
        state[s] = {"last": side}
    if len(live) > len(d):
        early(state, code, s, live, atr)


def trendline(ax, values, kind, color, label, w=4):
    pts = [i for i in range(w, len(values) - w)
           if values[i] == (min if kind == "low" else max)(values[i - w:i + w + 1])]
    if len(pts) < 2:
        return
    i, j = pts[-2], pts[-1]
    slope = (values[j] - values[i]) / (j - i)
    end = len(values) - 1
    ax.plot([i, end], [values[i], values[i] + slope * (end - i)], color=color, lw=2, label=label)
    ax.scatter([i, j], [values[i], values[j]], color=color, s=30, zorder=5)


def report(name, code, s):
    h = yf.Ticker(s).history(period="1y")[["Open", "High", "Low", "Close"]].dropna()
    c = h["Close"]
    diff = c.diff()
    gain = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 * gain / (gain + loss)
    ema20, ema50 = c.ewm(span=20).mean(), c.ewm(span=50).mean()
    n = min(90, len(h))
    v = h.tail(n)
    low, high = v["Low"].tail(20).min(), v["High"].tail(20).max()
    trend = {1: "صعودی 📈", -1: "نزولی 📉", 0: "خنثی ➖"}[ema_side(c)]
    text = (f"📊 {name}\nقیمت: {c.iloc[-1]:,.2f}\nروند روزانه: {trend}\n"
            f"RSI: {rsi.iloc[-1]:.0f}\nحمایت: {low:,.2f}\nمقاومت: {high:,.2f}")
    with plt.style.context("dark_background"):
        fig, (a, b) = plt.subplots(2, 1, figsize=(10, 8), sharex=True,
                                   gridspec_kw={"height_ratios": [3, 1]})
        x = list(range(n))
        colors = ["#26a69a" if cl >= op else "#ef5350" for op, cl in zip(v["Open"], v["Close"])]
        a.vlines(x, v["Low"], v["High"], color=colors, lw=1)
        a.bar(x, (v["Close"] - v["Open"]).abs(), bottom=v[["Open", "Close"]].min(axis=1),
              color=colors, width=0.7)
        a.plot(x, ema20.tail(n).values, color="#ffb300", lw=1.2, label="EMA20")
        a.plot(x, ema50.tail(n).values, color="#42a5f5", lw=1.2, label="EMA50")
        trendline(a, list(v["Low"]), "low", "#00e676", "Trend (lows)")
        trendline(a, list(v["High"]), "high", "#ff4081", "Trend (highs)")
        a.axhline(low, color="#00e676", ls="--", lw=0.8, label=f"Support {low:,.0f}")
        a.axhline(high, color="#ff4081", ls="--", lw=0.8, label=f"Resistance {high:,.0f}")
        pad = (v["High"].max() - v["Low"].min()) * 0.06
        a.set_ylim(v["Low"].min() - pad, v["High"].max() + pad)
        a.set_title(f"{code} - Daily - {c.iloc[-1]:,.2f}", fontweight="bold")
        a.yaxis.tick_right()
        a.grid(alpha=0.2)
        a.legend(loc="upper left", fontsize=8)
        b.plot(x, rsi.tail(n).values, color="#ba68c8")
        b.axhline(70, color="#ef5350", ls=":")
        b.axhline(30, color="#26a69a", ls=":")
        b.set_ylim(0, 100)
        b.set_title("RSI 14", fontsize=10)
        b.yaxis.tick_right()
        b.grid(alpha=0.2)
        step = max(n // 6, 1)
        b.set_xticks(x[::step], [d.strftime("%d %b") for d in v.index[::step]])
        fig.tight_layout()
        f = io.BytesIO()
        fig.savefig(f, format="png", dpi=130)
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
    safe("buttons", handle_buttons, state)
    if MANUAL:
        safe("sample", send_card, state, "نمونه سیگنال فرضی", "XAUUSD", 1, 2650, 2645, 2660, True)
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
