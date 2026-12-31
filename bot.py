import os, io, json, requests
import xml.etree.ElementTree as ET
import pandas as pd
import yfinance as yf
import matplotlib
from PIL import Image, ImageDraw, ImageFont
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


FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")


# بروکر کاربر معمولاً کمی بالاتر از اسپات xaus.com است (امشب حدود ۰٫۶ تا ۳ دلار؛ میانه ۱٫۵)
BROKER_DIFF = 1.5


PRICE = {}  # آخرین نتیجه دریافت قیمت اسپات، برای عیب‌یابی


def spot_offset(code, futures_price):
    """اختلاف اسپات و فیوچرز؛ اگر قیمت تازه در دسترس نباشد None"""
    if code != "XAUUSD":
        return 0.0
    try:
        j = requests.get("https://xaus.com/api/v1/spot", timeout=15).json()
        PRICE.update(time=str(pd.Timestamp.now(tz="UTC")), futures=round(futures_price, 2),
                     spot=j.get("spot_usd_oz"), status=j["data_state"]["status"],
                     as_of=j.get("price_as_of"), error=None)
        if j["data_state"]["status"] != "fresh" or j.get("stale"):
            return None
        off = float(j["spot_usd_oz"]) + BROKER_DIFF - futures_price
        # اختلاف خیلی بزرگ یعنی داده خراب است
        return off if abs(off) < 0.03 * futures_price else None
    except Exception as e:
        print("spot", type(e).__name__)
        PRICE.update(time=str(pd.Timestamp.now(tz="UTC")), error=type(e).__name__)
        return None


def spot_candles(interval, size):
    """کندل‌های اسپات XAU/USD؛ بدون کلید یا در صورت خطا None"""
    key = os.environ.get("TWELVEDATA_API_KEY")
    if not key:
        return None
    try:
        j = requests.get("https://api.twelvedata.com/time_series",
                         params={"symbol": "XAU/USD", "interval": interval,
                                 "outputsize": size, "timezone": "UTC"},
                         headers={"Authorization": f"apikey {key}"}, timeout=20).json()
        d = pd.DataFrame(j["values"]).set_index("datetime")
        d.index = pd.to_datetime(d.index, utc=True)
        d = d.rename(columns=str.capitalize)[["Open", "High", "Low", "Close"]].astype(float)
        return d.sort_index()
    except Exception as e:
        print("candles", type(e).__name__)
        return None


def clean(d):
    """سقف/کف خراب داده (مثل صفر) با بدنه همان کندل جایگزین می‌شود"""
    d = d.copy()
    bad_open = ~((d["Open"] > 0.8 * d["Close"]) & (d["Open"] < 1.2 * d["Close"]))
    d.loc[bad_open, "Open"] = d.loc[bad_open, "Close"]
    body = d[["Open", "Close"]]
    bad_low = ~((d["Low"] > 0.8 * d["Close"]) & (d["Low"] <= body.min(axis=1)))
    bad_high = ~((d["High"] < 1.2 * d["Close"]) & (d["High"] >= body.max(axis=1)))
    d.loc[bad_low, "Low"] = body.min(axis=1)[bad_low]
    d.loc[bad_high, "High"] = body.max(axis=1)[bad_high]
    return d


OHLC = ["Open", "High", "Low", "Close"]
SOURCE = {}  # منبع کندل ۱۵ دقیقه‌ای آخرین دریافت، برای عیب‌یابی


def futures_15m(symbol):
    """کندل ۱۵ دقیقه‌ای؛ اگر یاهو خالی داد، مسیرهای جایگزین امتحان می‌شود"""
    tries = [(symbol, "5d", "15m"), (symbol, "1mo", "15m"), (symbol, "5d", "5m")]
    if symbol == "GC=F":
        tries += [("MGC=F", "5d", "15m"), ("MGC=F", "5d", "5m")]  # میکرو طلا، همان قیمت
    best = None
    for sym, period, interval in tries:
        try:
            d = yf.Ticker(sym).history(period=period, interval=interval)
            d = clean(d[OHLC].dropna())
            if interval == "5m" and len(d):
                d = d.resample("15min").agg(
                    {"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
            if len(d) < 50:
                continue
        except Exception as e:
            print("candles", sym, interval, type(e).__name__)
            continue
        if best is None or d.index[-1] > best.index[-1]:
            best = d
            SOURCE["src"] = f"{sym} {period} {interval}"
        if pd.Timestamp.now(tz=d.index.tz) - d.index[-1] <= pd.Timedelta("45min"):
            break
    if best is None:
        raise RuntimeError("no 15m data")
    return best


def fix_today(h, symbol):
    """کندل روزانه امروز گاهی ناقص است؛ سقف و کف آن از کندل‌های ۱۵ دقیقه‌ای ساخته می‌شود"""
    try:
        m = futures_15m(symbol)
        m = m[m.index.date == h.index[-1].date()]
        if len(m):
            last = h.index[-1]
            h.loc[last, "Open"] = m["Open"].iloc[0]
            h.loc[last, "High"] = max(m["High"].max(), h.loc[last, "Close"])
            h.loc[last, "Low"] = min(m["Low"].min(), h.loc[last, "Close"])
    except Exception as e:
        print("today", type(e).__name__)
    return h


def card_image(c, title):
    """کارت دو زبانه به صورت تصویر؛ دکمه‌ها زیر آن می‌آیند"""
    def font(size, bold=False):
        name = "Vazirmatn-Bold.ttf" if bold else "Vazirmatn-Regular.ttf"
        return ImageFont.truetype(os.path.join(FONTS, name), size)

    img = Image.new("RGB", (1080, 860), "#e8e8e8")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((30, 30, 1050, 830), radius=44, outline="#c9c9c9", width=3)
    R, L, ink, grey = 1000, 80, "#111111", "#555555"

    def fa_text(y, text, f, fill=ink):
        d.text((R, y), text, font=f, fill=fill, anchor="rm", direction="rtl")

    def en_text(y, text, f, fill=ink):
        d.text((L, y), text, font=f, fill=fill, anchor="lm", direction="ltr")

    en = {"سیگنال": "Signal", "نمونه سیگنال فرضی": "Sample signal"}.get(title, "Get ready")
    fa_title = "آماده‌باش" if en == "Get ready" else title
    fa_text(110, f"{fa_title} — {c['code']}", font(50, True))
    en_text(185, f"{en} — {c['code']}", font(44, True))
    if c.get("sample"):
        notes = ("اعداد فقط نمایشی‌اند و سیگنال واقعی نیستند.", "Sample numbers only, not a real signal.")
    elif en == "Get ready":
        notes = ("هنوز قطعی نیست؛ منتظر سیگنال بمانید.", "Not confirmed yet. Wait for the signal.")
    else:
        notes = ("معامله خودکار باز نمی‌شود؛ قیمت بروکر را بررسی کنید.", "No auto-trading. Check your broker price.")
    if c.get("futures"):
        notes = ("قیمت اسپات در دسترس نبود؛ عددها فیوچرزند.", "Futures prices (no spot). Use distances only.")
    fa_text(275, notes[0], font(34), grey)
    en_text(335, notes[1], font(32), grey)

    buy = c["side"] == 1
    color = "#3a7a49" if buy else "#9c3f3b"
    d.rounded_rectangle((L, 395, R, 485), radius=20, fill=color)
    d.text((540, 440), "BUY" if buy else "SELL", font=font(46, True), fill="white", anchor="mm")
    d.text((R - 30, 440), "خرید" if buy else "فروش", font=font(42, True), fill="white",
           anchor="rm", direction="rtl")

    rows = [("ورود", "Entry", c["price"]), ("حد ضرر", "Stop Loss", c["sl"]),
            ("حد سود", "Take Profit", c["tp"])]
    for i, (label, eng, value) in enumerate(rows):
        y = 560 + i * 95
        fa_text(y, label, font(42))
        en_text(y, eng, font(38))
        d.text((560, y), fa(value), font=font(52, True), fill=ink, anchor="mm")
        if i < 2:
            d.line((L, y + 47, R, y + 47), fill="#d2d2d2", width=2)

    f = io.BytesIO()
    img.save(f, format="PNG")
    return f.getvalue()


def card_caption(c):
    return "" if c["lot"] == LOT else f"حجم / Lot: {c['lot']}"


def upload(method, png, field, data):
    r = requests.post(f"{API}/{method}", data=data, files={field: ("card.png", png)}, timeout=30)
    if not r.ok:
        raise RuntimeError(f"telegram error {r.status_code}")


def send_card(state, title, code, side, price, sl, tp, sample=False, futures=False):
    state["card_no"] = state.get("card_no", 0) + 1
    cid = str(state["card_no"])
    c = {"title": title, "code": code, "side": side, "price": price,
         "sl": sl, "tp": tp, "lot": LOT, "sample": sample, "futures": futures}
    cards = state.setdefault("cards", {})
    cards[cid] = c
    for old in list(cards)[:-30]:
        del cards[old]
    upload("sendPhoto", card_image(c, title), "photo",
           {"chat_id": CHAT, "reply_markup": json.dumps(keyboard(cid, side))})
    return (f"{title} — {code} {'BUY' if side == 1 else 'SELL'}\n"
            f"Entry: {fa(price)} | SL: {fa(sl)} | TP: {fa(tp)}")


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
        api("editMessageCaption", **msg, caption=card_caption(c),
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


def early(state, code, s, live, atr, spot=False):
    """آماده‌باش: کندل هنوز بسته نشده ولی شرط سیگنال برقرار است"""
    x = state.get(s, {})
    side = ema_side(live["Close"])
    candle = str(live.index[-1])
    if x.get("k") or not side or side == x.get("last") or state.get("warn") == candle:
        return
    price = float(live["Close"].iloc[-1])
    sl, tp = price - side * 1.5 * atr, price + side * 3 * atr
    off = 0.0 if spot else spot_offset(code, price)
    adj = off or 0.0
    send_card(state, "آماده‌باش (هنوز قطعی نیست)", code, side, price + adj, sl + adj, tp + adj,
              futures=off is None)
    state["warn"] = candle


def signal(state, name, code, s):
    d = spot_candles("15min", 500) if code == "XAUUSD" else None
    spot = d is not None
    if not spot:
        d = futures_15m(s)
    now = pd.Timestamp.now(tz=d.index.tz)
    live = d
    d = d[d.index + pd.Timedelta("15min") <= now]
    ok = len(d) >= 50 and now - d.index[-1] <= pd.Timedelta("60min")
    # برای عیب‌یابی: آخرین کندلی که برای سیگنال دیده شده
    state["signal_check"] = {"candles": len(d), "last": str(d.index[-1]) if len(d) else None,
                             "status": "ok" if ok else "old_data",
                             "source": "spot" if spot else SOURCE.get("src")}
    if not ok:
        return
    price = float(d["Close"].iloc[-1])
    atr = float((d["High"] - d["Low"]).tail(14).mean())
    side = ema_side(d["Close"])
    x = state.get(s, {})
    seen = str(d.index[-1])
    if x.get("k") and x.get("spot", False) != spot:
        if not spot:  # معامله باز با اسپات ثبت شده؛ با داده فیوچرز بررسی نمی‌شود
            return
        move = x.get("off", 0.0)
        x.update(sl=x["sl"] + move, tp=x["tp"] + move, off=0.0, spot=True)
    if x.get("k"):
        k, sl, tp = x["k"], x["sl"], x["tp"]
        why = None
        adj = x.get("off", 0.0)
        for _, row in d[d.index > pd.Timestamp(x["seen"])].iterrows():
            if (row["Low"] <= sl) if k == 1 else (row["High"] >= sl):
                why = f"حد ضرر خورد ({sl + adj:,.2f})"
            elif (row["High"] >= tp) if k == 1 else (row["Low"] <= tp):
                why = f"حد سود خورد ({tp + adj:,.2f})"
            if why:
                break
        if not why and side == -k:
            now_price = float(live["Close"].iloc[-1])
            off = 0.0 if spot else spot_offset(code, now_price)
            why = f"روند برگشت، خروج ({now_price + (adj if off is None else off):,.2f})"
        if why:
            text = f"{name}: ⛔ خروج\n{why}\nاگر معامله باز است، بررسی و خودتان ببندید."
            send(text)
            log(state, text)
            state[s] = {"last": side}
        else:
            x.update(seen=seen, last=side)
            state[s] = x
    elif side and side != x.get("last"):
        # ورود با قیمت لحظه ارسال، نه بسته شدن کندل قبلی
        price = float(live["Close"].iloc[-1])
        sl, tp = price - side * 1.5 * atr, price + side * 3 * atr
        word = "خرید 🟢" if side == 1 else "فروش 🔴"
        off = 0.0 if spot else spot_offset(code, price)
        adj = off or 0.0
        text = send_card(state, "سیگنال", code, side, price + adj, sl + adj, tp + adj,
                         futures=off is None)
        log(state, text)
        state[s] = {"k": side, "sl": sl, "tp": tp, "seen": seen, "last": side, "off": adj, "spot": spot}
    else:
        state[s] = {"last": side}
    if len(live) > len(d):
        early(state, code, s, live, atr, spot)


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
    h = spot_candles("1day", 260) if code == "XAUUSD" else None
    spot = h is not None
    if not spot:
        h = clean(yf.Ticker(s).history(period="1y")[["Open", "High", "Low", "Close"]].dropna())
        h = fix_today(h, s)
    off = 0.0 if spot else spot_offset(code, float(h["Close"].iloc[-1]))
    if off:
        h = h + off
    source = ("" if code != "XAUUSD" else "\nمنبع قیمت و تحلیل: اسپات" if spot else
              "\nمنبع قیمت: فیوچرز (اسپات در دسترس نبود)" if off is None else "\nمنبع قیمت: اسپات")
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
            f"RSI: {rsi.iloc[-1]:.0f}\n"
            f"\n🔴 مقاومت (سقفی که قیمت سخت از آن رد می‌شود)\n"
            f"امروز: {v['High'].iloc[-1]:,.2f}\n۲۰ روزه: {high:,.2f}\n"
            f"\n🟢 حمایت (کفی که قیمت سخت از آن پایین‌تر می‌رود)\n"
            f"امروز: {v['Low'].iloc[-1]:,.2f}\n۲۰ روزه: {low:,.2f}\n{source}")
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
        try:
            signal(state, name, code, s)
        except Exception as e:
            print(name, type(e).__name__)
            state["signal_check"] = {"status": "error", "error": type(e).__name__,
                                     "line": e.__traceback__.tb_next.tb_lineno if e.__traceback__.tb_next
                                     else e.__traceback__.tb_lineno}
    now = pd.Timestamp.now(tz="UTC").timestamp()
    if MANUAL or now - state.get("report", 0) >= REPORT_EVERY:
        for name, code, s in ASSETS:
            safe(name, report, name, code, s)
        for title, query in NEWS.items():
            safe(title, news, title, query)
        state["report"] = now
    if PRICE:
        state["price_check"] = PRICE
    with open("state.json", "w") as f:
        json.dump(state, f, ensure_ascii=False)


main()
