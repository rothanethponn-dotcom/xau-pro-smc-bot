#!/usr/bin/env python3
"""
XAU Pro SMC — 24/7 Cloud Alert Bot (M5 Normal + M15 Strict A+)
Pure Python (stdlib only) for GitHub Actions — 0$/month, zero local PC needed.
"""
import datetime
import json
import math
import os
import sys
import urllib.parse
import urllib.request

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
LOCAL_TG_CONFIG = r"C:\Users\RVC\.gemini\antigravity\brain\926dc17c-e900-42bd-a0bb-f7854b268cc9\scratch\tg_config.json"

# --- Config ---
def get_tg_creds():
    token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if (not token or not chat_id) and os.path.exists(LOCAL_TG_CONFIG):
        with open(LOCAL_TG_CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            token = token or cfg.get("token", "")
            chat_id = chat_id or str(cfg.get("chat_id", ""))
    return token, chat_id


def send_telegram(html_text: str) -> bool:
    token, chat_id = get_tg_creds()
    if not token or not chat_id:
        print("WARN: Missing TG_BOT_TOKEN or TG_CHAT_ID; skipping send.")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        resp = json.loads(r.read().decode("utf-8"))
        return bool(resp.get("ok"))


WORKER_SYNC_URL = "https://xau-pro-tg-ai.rothanethponn.workers.dev/sync-signal"


def sync_to_worker(payload: dict) -> bool:
    """Sync OPEN signals and TP1/TP2/BE/SL updates to Cloudflare Worker KV ledger."""
    try:
        token, _ = get_tg_creds()
        if not token:
            return False
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            WORKER_SYNC_URL,
            data=data,
            headers={
                "Content-Type": "application/json",
                "x-sync-key": token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            resp = json.loads(r.read().decode("utf-8"))
            return bool(resp.get("ok"))
    except Exception as e:
        print(f"WARN: Worker sync failed (non-fatal): {e}")
        return False


# --- Market Data (TwelveData Spot XAU/USD if key provided, else Yahoo GC=F) ---
def fetch_yahoo(interval: str, range_str: str):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval={interval}&range={range_str}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    res = data["chart"]["result"][0]
    ts = res.get("timestamp", [])
    q = res["indicators"]["quote"][0]
    bars = []
    for i, t in enumerate(ts):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        bars.append({"t": int(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c)})
    return bars


def fetch_twelvedata(interval: str, outputsize: int = 300):
    key = os.environ.get("TWELVEDATA_API_KEY", "").strip()
    if not key:
        return None
    iv_map = {"5m": "5min", "15m": "15min", "60m": "1h", "4h": "4h"}
    url = (
        f"https://api.twelvedata.com/time_series?symbol=XAU/USD"
        f"&interval={iv_map[interval]}&outputsize={outputsize}&apikey={key}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    if "values" not in data:
        return None
    bars = []
    for row in reversed(data["values"]):
        dt = datetime.datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=datetime.timezone.utc
        )
        bars.append({
            "t": int(dt.timestamp()),
            "o": float(row["open"]),
            "h": float(row["high"]),
            "l": float(row["low"]),
            "c": float(row["close"]),
        })
    return bars


def resample_4h(bars_1h):
    grouped = {}
    for b in bars_1h:
        bucket = (b["t"] // 14400) * 14400
        if bucket not in grouped:
            grouped[bucket] = {"t": bucket, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
        else:
            g = grouped[bucket]
            g["h"] = max(g["h"], b["h"])
            g["l"] = min(g["l"], b["l"])
            g["c"] = b["c"]
    return [grouped[k] for k in sorted(grouped.keys())]


def fetch_spot_oanda_and_dxy():
    spot, dxy_str = None, "N/A"
    try:
        body = json.dumps({
            "symbols": {"tickers": ["OANDA:XAUUSD", "TVC:DXY"]},
            "columns": ["close", "change"],
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://scanner.tradingview.com/cfd/scan",
            data=body,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            rows = json.loads(r.read().decode("utf-8")).get("data", [])
        for row in rows:
            if row.get("s") == "OANDA:XAUUSD" and row["d"][0] is not None:
                spot = float(row["d"][0])
            elif row.get("s") == "TVC:DXY" and row["d"][0] is not None:
                chg = float(row["d"][1]) if row["d"][1] is not None else 0.0
                sign = "+" if chg >= 0 else ""
                icon = "🟢 UP" if chg > 0.05 else ("🔴 DOWN" if chg < -0.05 else "⚪ FLAT")
                dxy_str = f"{float(row['d'][0]):.3f} ({sign}{chg:.2f}% {icon})"
    except Exception:
        pass
    if spot is None:
        try:
            req = urllib.request.Request(
                "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.loads(r.read().decode("utf-8"))
            spot = float(d[0]["spreadProfilePrices"][0]["bid"])
        except Exception:
            pass
    return spot, dxy_str


def has_imminent_usd_red_news(window_mins: int = 30):
    try:
        req = urllib.request.Request(
            "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            events = json.loads(r.read().decode("utf-8"))
        now_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()
        for e in events:
            if e.get("country") == "USD" and e.get("impact") == "High" and e.get("date"):
                ev_dt = datetime.datetime.fromisoformat(e["date"])
                diff_m = (ev_dt.timestamp() - now_ts) / 60.0
                if -window_mins <= diff_m <= window_mins:
                    return True, e.get("title", "USD High Impact News")
    except Exception:
        pass
    return False, None


def apply_basis_offset(bars, offset: float):
    if abs(offset) < 0.01:
        return bars
    return [
        {
            "t": b["t"],
            "o": round(b["o"] + offset, 2),
            "h": round(b["h"] + offset, 2),
            "l": round(b["l"] + offset, 2),
            "c": round(b["c"] + offset, 2),
        }
        for b in bars
    ]


def load_all_timeframes():
    source = "OANDA:XAUUSD Spot"
    spot, dxy_str = fetch_spot_oanda_and_dxy()
    if os.environ.get("TWELVEDATA_API_KEY", "").strip():
        b5 = fetch_twelvedata("5m", 300)
        b15 = fetch_twelvedata("15m", 300)
        b1h = fetch_twelvedata("60m", 300)
        b4h = fetch_twelvedata("4h", 250)
        if b5 and b15 and b1h and b4h:
            return {"5m": b5, "15m": b15, "1h": b1h, "4h": b4h}, "Spot XAU/USD", dxy_str
    b5 = fetch_yahoo("5m", "5d")
    b15 = fetch_yahoo("15m", "1mo")
    b1h = fetch_yahoo("60m", "3mo")
    if spot is not None and b5:
        offset = spot - b5[-1]["c"]
        b5 = apply_basis_offset(b5, offset)
        b15 = apply_basis_offset(b15, offset)
        b1h = apply_basis_offset(b1h, offset)
    else:
        source = "COMEX Gold (GC=F)"
    b4h = resample_4h(b1h)
    return {"5m": b5, "15m": b15, "1h": b1h, "4h": b4h}, source, dxy_str


# --- Indicators (Pine Script v6 compatible math) ---
def ema(values, length):
    if len(values) < length:
        return [None] * len(values)
    out = [None] * (length - 1)
    sma = sum(values[:length]) / length
    out.append(sma)
    k = 2.0 / (length + 1)
    prev = sma
    for v in values[length:]:
        prev = v * k + prev * (1.0 - k)
        out.append(prev)
    return out


def rma(values, length):
    if len(values) < length:
        return [None] * len(values)
    out = [None] * (length - 1)
    first = sum(values[:length]) / length
    out.append(first)
    prev = first
    for v in values[length:]:
        prev = (prev * (length - 1) + v) / length
        out.append(prev)
    return out


def calc_rsi(closes, length=14):
    if len(closes) <= length:
        return [None] * len(closes)
    gains, losses = [0.0], [0.0]
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    ag = rma(gains[1:], length)
    al = rma(losses[1:], length)
    out = [None]
    for g, l in zip(ag, al):
        if g is None or l is None:
            out.append(None)
        elif l == 0:
            out.append(100.0)
        else:
            rs = g / l
            out.append(100.0 - (100.0 / (1.0 + rs)))
    return out


def calc_atr_adx(bars, length=14):
    n = len(bars)
    tr, plus_dm, minus_dm = [0.0], [0.0], [0.0]
    for i in range(1, n):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        ph, pl = bars[i - 1]["h"], bars[i - 1]["l"]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
        up = h - ph
        dn = pl - l
        plus_dm.append(up if (up > dn and up > 0) else 0.0)
        minus_dm.append(dn if (dn > up and dn > 0) else 0.0)
    atr_s = [None] + rma(tr[1:], length)
    p_s = [None] + rma(plus_dm[1:], length)
    m_s = [None] + rma(minus_dm[1:], length)
    dx = []
    for a, p, m in zip(atr_s, p_s, m_s):
        if a is None or a == 0 or p is None or m is None:
            dx.append(0.0)
            continue
        pdi = 100.0 * p / a
        mdi = 100.0 * m / a
        s = pdi + mdi
        dx.append(100.0 * abs(pdi - mdi) / s if s > 0 else 0.0)
    adx_s = rma(dx, length)
    return atr_s, adx_s


def trend_label(bars):
    closes = [b["c"] for b in bars]
    e21 = ema(closes, 21)[-1]
    e50 = ema(closes, 50)[-1]
    e200 = ema(closes, 200)[-1]
    rsi_v = calc_rsi(closes, 14)[-1]
    c = closes[-1]
    if None in (e21, e50, e200, rsi_v):
        return "WAIT", "⚪ WAIT ⏸", 50.0
    if e21 > e50 and c > e200:
        return "BULL", "🟢 BULL 📈", rsi_v
    if e21 < e50 and c < e200:
        return "BEAR", "🔴 BEAR 📉", rsi_v
    return "WAIT", "⚪ WAIT ⏸", rsi_v


def in_killzone(ts_utc: int) -> bool:
    dt = datetime.datetime.fromtimestamp(ts_utc, datetime.timezone.utc)
    # London + NY Killzone: 07:00 - 19:00 UTC (14:00 - 02:00 KH)
    return 7 <= dt.hour < 19


def compute_liquidity_levels(bars_15m, bars_1h):
    """Compute Asian Session High/Low (00:00..07:00 UTC) and Previous Day High/Low (PDH/PDL)."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    yest_str = (now_utc - datetime.timedelta(days=1)).strftime("%Y-%m-%d")

    asia_bars = [
        b for b in (bars_15m or [])
        if datetime.datetime.fromtimestamp(b["t"], datetime.timezone.utc).strftime("%Y-%m-%d") == today_str
        and 0 <= datetime.datetime.fromtimestamp(b["t"], datetime.timezone.utc).hour < 7
    ]
    asia_high = max((b["h"] for b in asia_bars), default=None)
    asia_low = min((b["l"] for b in asia_bars), default=None)

    yest_bars = [
        b for b in (bars_1h or [])
        if datetime.datetime.fromtimestamp(b["t"], datetime.timezone.utc).strftime("%Y-%m-%d") == yest_str
    ]
    pdh = max((b["h"] for b in yest_bars), default=None)
    pdl = min((b["l"] for b in yest_bars), default=None)
    return {"asia_high": asia_high, "asia_low": asia_low, "pdh": pdh, "pdl": pdl}


def evaluate_signal(bars, htf_1h, htf_4h, mode: str, idx: int = -2, liq=None):
    """
    Evaluate signal on closed bar `idx` (default -2 = latest completed bar).
    mode: "Normal" or "Strict"
    """
    if len(bars) < 220:
        return None
    closes = [b["c"] for b in bars]
    e21 = ema(closes, 21)
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    atr, adx = calc_atr_adx(bars, 14)

    i = len(bars) + idx if idx < 0 else idx
    if i < 210:
        return None
    b = bars[i]
    if None in (e21[i], e50[i], e200[i], rsi[i], atr[i], adx[i]):
        return None

    # 1. Killzone
    if not in_killzone(b["t"]):
        return None

    # 2. ADX >= 20
    if adx[i] < 20.0:
        return None

    # 3. Anti-chasing pullback: within 1.2 * ATR of EMA 21
    dist_ema21 = abs(b["c"] - e21[i])
    if dist_ema21 > 1.2 * atr[i]:
        return None

    # 4. SMC trigger (BOS / Liquidity Sweep / OB-FVG retest within last 10 bars)
    recent_high = max(x["h"] for x in bars[i - 12 : i - 2])
    recent_low = min(x["l"] for x in bars[i - 12 : i - 2])
    bull_bos = b["c"] > recent_high and bars[i - 1]["c"] <= recent_high
    bear_bos = b["c"] < recent_low and bars[i - 1]["c"] >= recent_low
    bull_sweep = b["l"] < min(x["l"] for x in bars[i - 8 : i]) and b["c"] > b["o"]
    bear_sweep = b["h"] > max(x["h"] for x in bars[i - 8 : i]) and b["c"] < b["o"]
    # Pullback rejection candle at EMA21/50 zone (OB/FVG retest)
    bull_retest = b["l"] <= e21[i] * 1.0005 and b["c"] > e21[i] and b["c"] > b["o"]
    bear_retest = b["h"] >= e21[i] * 0.9995 and b["c"] < e21[i] and b["c"] < b["o"]

    # Institutional Liquidity Sweep of Asian High/Low or PDH/PDL
    inst_bull_tags = []
    inst_bear_tags = []
    if liq:
        for lbl, lvl in (("Asia Low", liq.get("asia_low")), ("PDL", liq.get("pdl"))):
            if lvl is not None and b["l"] < lvl < b["c"] and b["c"] > b["o"]:
                inst_bull_tags.append(f"{lbl} ({lvl:.1f})")
        for lbl, lvl in (("Asia High", liq.get("asia_high")), ("PDH", liq.get("pdh"))):
            if lvl is not None and b["h"] > lvl > b["c"] and b["c"] < b["o"]:
                inst_bear_tags.append(f"{lbl} ({lvl:.1f})")

    bull_smc = bull_bos or bull_sweep or bull_retest or bool(inst_bull_tags)
    bear_smc = bear_bos or bear_sweep or bear_retest or bool(inst_bear_tags)

    # 5. HTF alignment
    if mode == "Strict":
        htf_bull_ok = (htf_1h == "BULL" and htf_4h == "BULL")
        htf_bear_ok = (htf_1h == "BEAR" and htf_4h == "BEAR")
    else:  # Normal
        htf_bull_ok = True
        htf_bear_ok = True

    # 6. Core EMA + RSI conditions
    bull_cond = (
        e21[i] > e50[i]
        and b["c"] > e200[i]
        and 50.0 <= rsi[i] <= 70.0
        and bull_smc
        and htf_bull_ok
    )
    bear_cond = (
        e21[i] < e50[i]
        and b["c"] < e200[i]
        and 30.0 <= rsi[i] <= 50.0
        and bear_smc
        and htf_bear_ok
    )

    if not bull_cond and not bear_cond:
        return None

    side = "BUY" if bull_cond else "SELL"
    entry = b["c"]
    a = atr[i]
    if side == "BUY":
        raw_sl = min(x["l"] for x in bars[i - 8 : i + 1]) - 0.15 * a
        risk = max(1.0 * a, min(3.0 * a, entry - raw_sl))
        sl = entry - risk
        tp1 = entry + risk
        tp2 = entry + 2.0 * risk
    else:
        raw_sl = max(x["h"] for x in bars[i - 8 : i + 1]) + 0.15 * a
        risk = max(1.0 * a, min(3.0 * a, raw_sl - entry))
        sl = entry + risk
        tp1 = entry - risk
        tp2 = entry - 2.0 * risk

    return {
        "side": side,
        "bar_t": b["t"],
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "adx": round(adx[i], 1),
        "rsi": round(rsi[i], 1),
        "atr": round(a, 2),
        "tp1_hit": False,
        "status": "OPEN",
    }


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "last_bar": {"M5": 0, "M15": 0},
        "active": {"M5": None, "M15": None},
        "history": [],
    }


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def kh_time_str(ts_utc=None):
    if ts_utc is None:
        dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    else:
        dt = datetime.datetime.fromtimestamp(ts_utc, datetime.timezone.utc) + datetime.timedelta(hours=7)
    return dt.strftime("%Y-%m-%d %H:%M")


def check_active_trade(tf_name, trade, latest_bar, state):
    if not trade or trade.get("status") != "OPEN":
        return None
    h, l = latest_bar["h"], latest_bar["l"]
    side = trade["side"]
    msg = None

    if side == "BUY":
        if not trade["tp1_hit"] and l <= trade["sl"]:
            trade["status"] = "SL"
            msg = f"❌ <b>{tf_name} BUY — ប៉ះ SL</b> ({trade['sl']:.2f})"
        elif trade["tp1_hit"] and l <= trade["entry"]:
            trade["status"] = "BE"
            msg = f"🟡 <b>{tf_name} BUY — បិទ Breakeven (BE ✓)</b> ({trade['entry']:.2f})"
        elif h >= trade["tp2"]:
            trade["status"] = "FULL_TP"
            msg = f"🎯 <b>{tf_name} BUY — FULL TP2! (+2R)</b> ({trade['tp2']:.2f})"
        elif not trade["tp1_hit"] and h >= trade["tp1"]:
            trade["tp1_hit"] = True
            msg = (
                f"✅ <b>{tf_name} BUY — ប៉ះ TP1 (1:1)!</b> ({trade['tp1']:.2f})\n"
                f"🛡 មេបិទ 50% ហើយរុញ SL មក <b>BE ({trade['entry']:.2f})</b>"
            )
    else:
        if not trade["tp1_hit"] and h >= trade["sl"]:
            trade["status"] = "SL"
            msg = f"❌ <b>{tf_name} SELL — ប៉ះ SL</b> ({trade['sl']:.2f})"
        elif trade["tp1_hit"] and h >= trade["entry"]:
            trade["status"] = "BE"
            msg = f"🟡 <b>{tf_name} SELL — បិទ Breakeven (BE ✓)</b> ({trade['entry']:.2f})"
        elif l <= trade["tp2"]:
            trade["status"] = "FULL_TP"
            msg = f"🎯 <b>{tf_name} SELL — FULL TP2! (+2R)</b> ({trade['tp2']:.2f})"
        elif not trade["tp1_hit"] and l <= trade["tp1"]:
            trade["tp1_hit"] = True
            msg = (
                f"✅ <b>{tf_name} SELL — ប៉ះ TP1 (1:1)!</b> ({trade['tp1']:.2f})\n"
                f"🛡 មេបិទ 50% ហើយរុញ SL មក <b>BE ({trade['entry']:.2f})</b>"
            )

    if trade["status"] in ("FULL_TP", "BE", "SL"):
        state["history"].append({
            "tf": tf_name,
            "side": side,
            "result": trade["status"],
            "closed_t": latest_bar["t"],
        })
        state["history"] = state["history"][-200:]
        state["active"][tf_name] = None
    return msg


def format_signal_card(tf_name, mode_label, sig, trends, source, dxy_str="N/A"):
    icon = "🟢 BUY 📈" if sig["side"] == "BUY" else "🔴 SELL 📉"
    return (
        f"🚨 <b>XAUUSD ALERT — {tf_name} ({mode_label})</b>\n"
        f"😎 <i>កំពូលអ្នកត្រេត Cloud 24/7</i>\n\n"
        f"📌 Signal: <b>{icon}</b>\n"
        f"🎯 Entry: <code>{sig['entry']:.2f}</code>\n"
        f"🛑 SL: <code>{sig['sl']:.2f}</code>\n"
        f"✅ TP1 (1:1 • BE): <code>{sig['tp1']:.2f}</code>\n"
        f"🏆 TP2 (1:2): <code>{sig['tp2']:.2f}</code>\n\n"
        f"📊 M5: {trends['M5']} | M15: {trends['M15']}\n"
        f"📊 1H: {trends['1H']} | 4H: {trends['4H']}\n"
        f"💵 DXY: <b>{dxy_str}</b>\n"
        f"⚡ ADX: <b>{sig['adx']}</b> | RSI: <b>{sig['rsi']}</b>\n"
        f"🕒 {kh_time_str(sig['bar_t'])} (KH) • {source}\n\n"
        f"⚠️ <i>ចូល 1 trade ម្ដង • បិទ 50% + BE នៅ TP1</i>"
    )


def run_summary(kind: str, state, price: float, trends: dict):
    now_t = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    window = 86400 if kind == "daily" else 86400 * 6
    rows = [h for h in state.get("history", []) if h.get("closed_t", 0) >= now_t - window]
    f_cnt = sum(1 for r in rows if r["result"] == "FULL_TP")
    b_cnt = sum(1 for r in rows if r["result"] == "BE")
    l_cnt = sum(1 for r in rows if r["result"] == "SL")
    tot = len(rows)
    wr = f"{((f_cnt + b_cnt) / tot * 100):.1f}%" if tot > 0 else "N/A"
    title = "📊 សរុប 24 ម៉ោង (Daily)" if kind == "daily" else "📊 សរុបប្រចាំសប្តាហ៍ (Mon–Fri)"
    msg = (
        f"😎 <b>កំពូលអ្នកត្រេត — {title}</b>\n\n"
        f"💰 Gold: <code>{price:.2f}</code>\n"
        f"📈 M5: {trends['M5']} | M15: {trends['M15']}\n"
        f"📈 1H: {trends['1H']} | 4H: {trends['4H']}\n\n"
        f"🎯 Signals: <b>{tot}</b>\n"
        f"✅ Full TP: <b>{f_cnt}</b> | 🟡 BE: <b>{b_cnt}</b> | ❌ SL: <b>{l_cnt}</b>\n"
        f"🏆 Winrate (TP1+): <b>{wr}</b>\n"
        f"🕒 {kh_time_str()} (KH)"
    )
    send_telegram(msg)
    print(f"SUMMARY_SENT ({kind}): total={tot}")


def main():
    args = sys.argv[1:]
    tfs, source, dxy_str = load_all_timeframes()
    m5_t, m5_lbl, _ = trend_label(tfs["5m"])
    m15_t, m15_lbl, _ = trend_label(tfs["15m"])
    h1_t, h1_lbl, _ = trend_label(tfs["1h"])
    h4_t, h4_lbl, _ = trend_label(tfs["4h"])
    trends = {"M5": m5_lbl, "M15": m15_lbl, "1H": h1_lbl, "4H": h4_lbl}
    price = tfs["5m"][-1]["c"]
    state = load_state()

    if "--status" in args:
        news_block, news_title = has_imminent_usd_red_news(30)
        print(f"OK | {source} | Price={price:.2f} | DXY={dxy_str} | M5={m5_t} M15={m15_t} 1H={h1_t} 4H={h4_t} | RedNews={news_title}")
        return

    if "--summary" in args:
        idx = args.index("--summary")
        kind = args[idx + 1] if idx + 1 < len(args) else "daily"
        run_summary(kind, state, price, trends)
        return

    # 1. Check active trades TP1 / TP2 / SL
    for tf_name, bars in (("M5", tfs["5m"]), ("M15", tfs["15m"])):
        active_ref = state["active"].get(tf_name)
        upd = check_active_trade(tf_name, active_ref, bars[-1], state)
        if upd:
            send_telegram(f"😎 <b>កំពូលអ្នកត្រេត — Update</b>\n{upd}\n🕒 {kh_time_str()} (KH)")
            print(f"TRADE_UPDATE {tf_name}: {upd}")
            if active_ref:
                st = "TP1_HIT" if (active_ref.get("status") == "OPEN" and active_ref.get("tp1_hit")) else active_ref.get("status", "CLOSED")
                sync_to_worker({
                    "event": "UPDATE",
                    "tf": tf_name,
                    "side": active_ref.get("side"),
                    "entry": active_ref.get("entry"),
                    "status": st,
                })

    # 2. Skip new entries if USD High-Impact Red Folder News is within +/-30 mins
    news_block, news_title = has_imminent_usd_red_news(30)
    if news_block:
        save_state(state)
        print(f"NEWS_BLOCKED | {news_title} | {source} {price:.2f}")
        return

    # 3. Auto-signal alerts disabled per Boss request (On-Demand via Telegram AI only!)
    AUTO_SIGNAL_ALERTS = False
    alerts_sent = 0
    if AUTO_SIGNAL_ALERTS:
        liq = compute_liquidity_levels(tfs["15m"], tfs["1h"])
        now_utc = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        checks = [
            ("M5", "Normal", tfs["5m"], "Normal", 6 * 60),
            ("M15", "Strict A+", tfs["15m"], "Strict", 16 * 60),
        ]
        for tf_name, mode_lbl, bars, mode, max_age_sec in checks:
            # Never spam an overlapping signal if a trade is already active on this TF
            if state["active"].get(tf_name) and state["active"][tf_name].get("status") == "OPEN":
                continue
            sig = evaluate_signal(bars, h1_t, h4_t, mode, idx=-2, liq=liq)
            if not sig or sig["bar_t"] <= state["last_bar"].get(tf_name, 0):
                continue
            # Anti-stale check: bar close must be fresh AND live price still near entry (<= 0.8x ATR)
            bar_close_t = sig["bar_t"] + (300 if tf_name == "M5" else 900)
            age_sec = now_utc - bar_close_t
            price_drift = abs(price - sig["entry"])
            if age_sec > max_age_sec or price_drift > 0.8 * sig.get("atr", 5.0):
                print(f"SKIP_STALE {tf_name}: age={age_sec}s drift={price_drift:.2f}")
                continue

            state["last_bar"][tf_name] = sig["bar_t"]
            state["active"][tf_name] = sig
            card = format_signal_card(tf_name, mode_lbl, sig, trends, source, dxy_str)
            send_telegram(card)
            sync_to_worker({
                "event": "OPEN",
                "tf": tf_name,
                "bar_t": sig["bar_t"],
                "side": sig["side"],
                "entry": sig["entry"],
                "sl": sig["sl"],
                "tp1": sig["tp1"],
                "tp2": sig["tp2"],
            })
            alerts_sent += 1
            print(f"ALERT_SENT {tf_name}: {sig['side']} @ {sig['entry']}")

    save_state(state)
    print(f"CHECK_DONE | {source} {price:.2f} | DXY={dxy_str} | M5={m5_t} M15={m15_t} 1H={h1_t} 4H={h4_t} | alerts={alerts_sent}")


if __name__ == "__main__":
    main()
