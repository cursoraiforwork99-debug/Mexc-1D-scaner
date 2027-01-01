#!/usr/bin/env python3
"""
MEXC Futures Scanner (1D + 4H Trade)
- 1D: sirf band (closed) 1D candle par signals, sab coins.
- 4H Trade: top liquid coins, band 4H candles, wohi outer-wick trendline
  rules + doji/green, phir confluence score (EMA trend, 1D alignment,
  volume, RSI, risk). Sirf score >= TRADE_MIN_SCORE walay setups.
  Ye score hai, jeet ki guarantee nahi.
- Trendline: sab se bahar wali bari wick tips par baithi line.
  Jis line ke paar ek bhi wick 0.15% se zyada nikli ho, wo reject.
Output: alerts.json
Env: SCAN_LIMIT (0 = sab coins, warna top N liquidity ke hisab se)
"""
import json
import os
import sys
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

BASES = ["https://api.mexc.com", "https://contract.mexc.com"]
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}

PIVOT_WINDOW = 7          # pivot = +-7 candles mein sab se ooncha/neeche
MIN_TOUCH_GAP = 5         # touches ke darmiyan kam az kam din
CROSS_TOL = 0.0015        # wick line ke paar 0.15% se zyada = line reject
TOUCH_TOL = 0.0035        # touch mana jayega agar wick line ke 0.35% andar ho
MAX_LOOKBACK = 190        # pehla touch is se purana nahi
CHART_CANDLES = 120

# 4H Trade settings
TRADE_TOP_N = 400         # sirf top liquid coins par 4H scan
TRADE_MIN_SCORE = 55      # 55+ confluence score setup (guarantee nahi)
TRADE_PIVOT_WINDOW = 5
TRADE_MIN_GAP = 4         # touches ke darmiyan kam az kam 4 candles (16 ghantay)
TRADE_MAX_LOOKBACK = 180  # ~30 din
TRADE_MAX_SLOPE = 0.015   # har 4H candle par zyada se zyada 1.5% slope
RISK_MIN_PCT = 0.3
RISK_MAX_PCT = 8.0


def fetch_json(path, retries=3, timeout=9):
    """path '/api/v1/...' — pehle api.mexc.com, phir contract.mexc.com try karta hai."""
    last = None
    for base in BASES:
        for attempt in range(retries):
            try:
                req = urllib.request.Request(base + path, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    payload = json.loads(r.read().decode("utf-8"))
                if payload.get("success") is False:
                    raise RuntimeError(f"MEXC success=false code={payload.get('code')}")
                return payload
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.6 * (attempt + 1))
    raise last


PRICES = {}
CONTRACT_SIZES = {}


def get_symbols(limit):
    data = fetch_json("/api/v1/contract/ticker")
    rows = [r for r in data.get("data", []) if str(r.get("symbol", "")).endswith("_USDT")]
    rows.sort(key=lambda r: float(r.get("amount24") or 0), reverse=True)
    for r in rows:
        try:
            PRICES[r["symbol"]] = float(r.get("lastPrice"))
        except (TypeError, ValueError):
            pass
    symbols = [r["symbol"] for r in rows]
    return symbols[:limit] if limit > 0 else symbols


def get_candles(symbol, interval="Day1", days=225):
    start = int(time.time()) - days * 86400
    url = f"/api/v1/contract/kline/{symbol}?interval={interval}&start={start}"
    data = fetch_json(url).get("data") or {}
    times = data.get("time") or []
    vols = data.get("vol") or []
    candles = []
    for i, t in enumerate(times):
        try:
            candles.append({
                "t": int(t),
                "o": float(data["open"][i]),
                "h": float(data["high"][i]),
                "l": float(data["low"][i]),
                "c": float(data["close"][i]),
                "v": float(vols[i]) if i < len(vols) and vols[i] is not None else 0.0,
            })
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    # Sirf band candles: jo candle abhi ban rahi hai wo shamil nahi
    now_ts = int(time.time())
    if interval == "Hour4":
        current_start = now_ts - (now_ts % (4 * 3600))
    else:
        now = datetime.now(timezone.utc)
        current_start = int(datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp())
    closed = [c for c in candles if c["t"] < current_start]
    closed.sort(key=lambda c: c["t"])
    return closed


LIQ_INTERVALS = [("Min1", 60), ("Min5", 300), ("Min15", 900),
                 ("Min60", 3600), ("Hour4", 14400), ("Day1", 86400)]


def get_liq_candles(symbol):
    """Liquidity chart ke liye har timeframe ki aakhri 36 candles
    (band + ban rahi candle), [t,o,h,l,c] format mein. Fail = khaali."""
    out = {}
    for interval, secs in LIQ_INTERVALS:
        try:
            start = int(time.time()) - secs * 50
            url = f"/api/v1/contract/kline/{symbol}?interval={interval}&start={start}"
            data = fetch_json(url, retries=2, timeout=9).get("data") or {}
            times = data.get("time") or []
            rows = []
            for i, t in enumerate(times):
                try:
                    rows.append([int(t), rnd(float(data["open"][i])),
                                 rnd(float(data["high"][i])),
                                 rnd(float(data["low"][i])),
                                 rnd(float(data["close"][i]))])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue
            rows.sort(key=lambda r: r[0])
            out[interval] = [r for r in rows if r[1] and r[4]][-36:]
        except Exception as e:  # noqa: BLE001
            print(f"liq candles fail {symbol} {interval}: {e}", file=sys.stderr)
            out[interval] = []
    return out


def pivots(candles, side, window=PIVOT_WINDOW, min_gap=MIN_TOUCH_GAP):
    """Major swing pivots. side='high' resistance, 'low' support."""
    n = len(candles)
    out = []
    for i in range(window, n - window):
        window_c = candles[i - window:i + window + 1]
        if side == "high":
            v = candles[i]["h"]
            if v >= max(c["h"] for c in window_c) and v > candles[i - 1]["h"] and v >= candles[i + 1]["h"]:
                out.append((i, v))
        else:
            v = candles[i]["l"]
            if v <= min(c["l"] for c in window_c) and v < candles[i - 1]["l"] and v <= candles[i + 1]["l"]:
                out.append((i, v))
    # Qareebi duplicate pivots hatao: 5 din ke andar sirf sab se extreme rakho
    cleaned = []
    for i, v in out:
        if cleaned and i - cleaned[-1][0] < min_gap:
            prev_i, prev_v = cleaned[-1]
            if (side == "high" and v > prev_v) or (side == "low" and v < prev_v):
                cleaned[-1] = (i, v)
            continue
        cleaned.append((i, v))
    return cleaned


def line_at(x1, y1, x2, y2, x):
    if x2 == x1:
        return y1
    return y1 + (y2 - y1) * (x - x1) / (x2 - x1)


def envelope_ok(candles, side, x1, y1, x2, y2, upto):
    """x1 se upto tak koi wick line ke paar CROSS_TOL se zyada na nikli ho."""
    for i in range(x1, upto + 1):
        lv = line_at(x1, y1, x2, y2, i)
        if lv <= 0:
            return False
        if side == "high" and candles[i]["h"] > lv * (1 + CROSS_TOL):
            return False
        if side == "low" and candles[i]["l"] < lv * (1 - CROSS_TOL):
            return False
    return True


def count_pivot_touches(piv, x1, y1, x2, y2, before):
    """before se pehle line ko touch karne walay major pivots."""
    touches = []
    for (i, v) in piv:
        if i >= before:
            break
        lv = line_at(x1, y1, x2, y2, i)
        if lv > 0 and abs(v - lv) / lv <= TOUCH_TOL:
            touches.append((i, v))
    return touches


def trendline_alerts(candles, pivot_window=PIVOT_WINDOW, min_gap=MIN_TOUCH_GAP,
                     max_lookback=MAX_LOOKBACK, max_slope=0.03, major_lookback=7):
    """Best touch aur best break alert (har type ka ek) wapas karta hai."""
    n = len(candles)
    sig = n - 1
    if n < 60:
        return []
    results = {}  # (type, side) -> (score, alert_dict_partial)

    for side in ("high", "low"):
        piv = [p for p in pivots(candles, side, pivot_window, min_gap) if sig - p[0] <= max_lookback and sig - p[0] >= min_gap]
        if len(piv) < 2:
            continue
        sig_candle = candles[sig]
        # Signal candle khud bhi numayan ho (pichli 7 candles se extreme)
        prev7 = candles[sig - major_lookback:sig]
        sig_major = (
            sig_candle["h"] >= max(c["h"] for c in prev7)
            if side == "high"
            else sig_candle["l"] <= min(c["l"] for c in prev7)
        )

        for a in range(len(piv)):
            for b in range(a + 1, len(piv)):
                x1, y1 = piv[a]
                x2, y2 = piv[b]
                if x2 - x1 < min_gap or sig - x2 < min_gap:
                    continue
                # Line ki slope hadd se zyada tez na ho (rozana ~3% se zyada nahi)
                if y1 <= 0 or abs(y2 / y1 - 1) / max(x2 - x1, 1) > max_slope:
                    continue
                lv_sig = line_at(x1, y1, x2, y2, sig)
                if lv_sig <= 0:
                    continue
                # Envelope: pehle touch se signal se pehli candle tak koi wick paar nahi
                if not envelope_ok(candles, side, x1, y1, x2, y2, sig - 1):
                    continue
                # Prior major touches exactly 2 hon (teesra touch/break signal hai)
                prior = count_pivot_touches(piv, x1, y1, x2, y2, sig)
                # prior mein x1,x2 ke ilawa koi aur touch ho to ye exact 3rd nahi
                prior_idx = [i for i, _ in prior]
                if prior_idx != [x1, x2]:
                    continue

                span = sig - x1
                base_score = min(span, 150) / 150 * 55 + max(0, 30 - (sig - x2)) / 30 * 20

                # --- Alert B: 3ra Touch Break (close line ke paar) ---
                if side == "high":
                    broke = sig_candle["c"] > lv_sig and candles[sig - 1]["c"] <= line_at(x1, y1, x2, y2, sig - 1) * (1 + CROSS_TOL)
                    break_pct = (sig_candle["c"] / lv_sig - 1) * 100
                    wick_tip = sig_candle["h"]
                else:
                    broke = sig_candle["c"] < lv_sig and candles[sig - 1]["c"] >= line_at(x1, y1, x2, y2, sig - 1) * (1 - CROSS_TOL)
                    break_pct = (1 - sig_candle["c"] / lv_sig) * 100
                    wick_tip = sig_candle["l"]
                if broke and 0 < break_pct <= 25:
                    score = base_score + min(break_pct, 10) / 10 * 25
                    key = ("break", side)
                    if key not in results or score > results[key][0]:
                        results[key] = (score, {
                            "type": "break",
                            "side": "resistance" if side == "high" else "support",
                            "detail": f"{break_pct:.2f}% break",
                            "strength": round(min(score, 100)),
                            "_quality": min(break_pct, 3) / 3,
                            "_touches": [(x1, y1), (x2, y2), (sig, wick_tip)],
                            "_line": (x1, y1, sig, lv_sig),
                        })
                    continue

                # --- Alert A: 3 Touch (wick touch, close wapas andar) ---
                if not sig_major:
                    continue
                if side == "high":
                    touched = abs(sig_candle["h"] - lv_sig) / lv_sig <= TOUCH_TOL
                    inside = sig_candle["c"] < lv_sig
                    wick_tip = sig_candle["h"]
                else:
                    touched = abs(sig_candle["l"] - lv_sig) / lv_sig <= TOUCH_TOL
                    inside = sig_candle["c"] > lv_sig
                    wick_tip = sig_candle["l"]
                if touched and inside:
                    exact = 1 - abs(wick_tip - lv_sig) / lv_sig / TOUCH_TOL
                    score = base_score + exact * 25
                    key = ("touch", side)
                    if key not in results or score > results[key][0]:
                        results[key] = (score, {
                            "type": "touch",
                            "side": "resistance" if side == "high" else "support",
                            "detail": "3ra touch " + ("resistance" if side == "high" else "support") + " par",
                            "strength": round(min(score, 100)),
                            "_quality": exact,
                            "_touches": [(x1, y1), (x2, y2), (sig, wick_tip)],
                            "_line": (x1, y1, sig, lv_sig),
                        })
    return [v[1] for v in results.values()]


def doji_alert(candles):
    n = len(candles)
    if n < 20:
        return None
    prev, sig = candles[-2], candles[-1]
    rng = prev["h"] - prev["l"]
    if rng <= 0:
        return None
    body = abs(prev["c"] - prev["o"])
    if body > 0.10 * rng:
        return None
    # ATR14 (prev se pehle ki 14 candles)
    trs = []
    for i in range(n - 16, n - 2):
        c, p = candles[i], candles[i - 1]
        trs.append(max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])))
    atr = sum(trs) / len(trs) if trs else 0
    if atr <= 0 or rng < 0.5 * atr:
        return None
    if not (sig["c"] > sig["o"]):
        return None
    green_body = (sig["c"] - sig["o"]) / sig["o"] * 100 if sig["o"] else 0
    strength = round(min(45 + min(green_body, 10) / 10 * 40 + (1 - body / rng) * 15, 100))
    return {
        "type": "doji",
        "side": None,
        "detail": "Parson doji (" + datetime.fromtimestamp(prev["t"], tz=timezone.utc).strftime("%d %b") + ") -> kal green close (" + datetime.fromtimestamp(sig["t"], tz=timezone.utc).strftime("%d %b") + ") -> aaj nayi candle",
        "strength": strength,
        "_quality": min(green_body, 5) / 5,
        "_touches": [],
        "_line": None,
    }


def ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


def rsi14(candles):
    closes = [c["c"] for c in candles]
    if len(closes) < 15:
        return None
    gains, losses = [], []
    for i in range(len(closes) - 14, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g, avg_l = sum(gains) / 14, sum(losses) / 14
    if avg_l == 0:
        return 100.0
    return 100 - 100 / (1 + avg_g / avg_l)


def atr14(candles):
    if len(candles) < 15:
        return None
    trs = []
    for i in range(len(candles) - 14, len(candles)):
        c, p = candles[i], candles[i - 1]
        trs.append(max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])))
    return sum(trs) / len(trs)


def trend_points(candles, direction):
    """EMA20/50 trend direction ke saath hai to 20, aadha hai to 10, warna 0."""
    closes = [c["c"] for c in candles]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    if e20 is None or e50 is None:
        return 0
    price = closes[-1]
    if direction == "LONG":
        if price > e20 > e50:
            return 20
        if price > e20 or e20 > e50:
            return 10
    else:
        if price < e20 < e50:
            return 20
        if price < e20 or e20 < e50:
            return 10
    return 0


def trade_candidates(symbol, candles4h, candles1d):
    """4H candidates with confluence score + entry/SL/TP. Threshold yahan nahi lagta."""
    if len(candles4h) < 80:
        return []
    partials = trendline_alerts(
        candles4h, pivot_window=TRADE_PIVOT_WINDOW, min_gap=TRADE_MIN_GAP,
        max_lookback=TRADE_MAX_LOOKBACK, max_slope=TRADE_MAX_SLOPE, major_lookback=5)
    d = doji_alert(candles4h)
    if d:
        partials.append(d)
    if not partials:
        return []

    sig = candles4h[-1]
    entry = sig["c"]
    atr = atr14(candles4h) or (sig["h"] - sig["l"]) or entry * 0.01
    rsi = rsi14(candles4h)
    vols = [c.get("v", 0) for c in candles4h[-21:-1] if c.get("v", 0) > 0]
    avg_vol = sum(vols) / len(vols) if vols else 0
    vol_ratio = (sig.get("v", 0) / avg_vol) if avg_vol > 0 else 0

    out = []
    for p in partials:
        touches = p["_touches"]
        line = p["_line"]
        if p["type"] == "break":
            direction = "LONG" if p["side"] == "resistance" else "SHORT"
        elif p["type"] == "touch":
            direction = "SHORT" if p["side"] == "resistance" else "LONG"
        else:  # doji + green
            direction = "LONG"

        # SL: wick / line ke paar, ATR buffer ke saath
        buf = 0.3 * atr
        line_at_sig = line[3] if line else None
        if direction == "LONG":
            if p["type"] == "break" and line_at_sig:
                sl = line_at_sig - buf
            elif p["type"] == "doji":
                sl = min(sig["l"], candles4h[-2]["l"]) - buf
            else:
                sl = sig["l"] - buf
            risk = entry - sl
        else:
            if p["type"] == "break" and line_at_sig:
                sl = line_at_sig + buf
            else:
                sl = sig["h"] + buf
            risk = sl - entry
        if risk <= 0 or entry <= 0:
            continue
        risk_pct = risk / entry * 100
        if risk_pct < RISK_MIN_PCT or risk_pct > RISK_MAX_PCT:
            continue
        if direction == "LONG":
            tp1, tp2 = entry + 1.5 * risk, entry + 2.5 * risk
        else:
            tp1, tp2 = entry - 1.5 * risk, entry - 2.5 * risk
            if tp2 <= 0:
                continue

        reasons = []
        # Signal quality 30 tak: saaf break / exact touch / mazboot green close
        score = 18 + 12 * p.get("_quality", 0.5)
        reasons.append({"break": "4H trendline break", "touch": "4H trendline 3ra touch",
                        "doji": "4H doji ke baad green close"}[p["type"]])

        pts4 = trend_points(candles4h, direction)
        score += pts4
        if pts4 == 20:
            reasons.append("4H EMA trend saath hai")
        elif pts4 == 10:
            reasons.append("4H EMA aadha saath hai")

        pts1 = trend_points(candles1d, direction) if candles1d else 0
        score += pts1 * 0.75  # 1D alignment zyada se zyada 15
        if pts1 == 20:
            reasons.append("1D trend bhi saath hai")
        elif pts1 == 10:
            reasons.append("1D trend aadha saath hai")

        if vol_ratio >= 1.5:
            score += 10
            reasons.append(f"Volume zyada hai ({vol_ratio:.1f}x)")
        elif vol_ratio >= 1.2:
            score += 7
            reasons.append(f"Volume acha hai ({vol_ratio:.1f}x)")
        elif vol_ratio >= 1.0:
            score += 4

        if rsi is not None:
            if direction == "LONG":
                if 50 <= rsi <= 70:
                    score += 10
                    reasons.append(f"RSI sahi zone mein hai ({rsi:.0f})")
                elif 45 <= rsi < 50 or 70 < rsi <= 75:
                    score += 6
            else:
                if 30 <= rsi <= 50:
                    score += 10
                    reasons.append(f"RSI sahi zone mein hai ({rsi:.0f})")
                elif 25 <= rsi < 30 or 50 < rsi <= 55:
                    score += 6

        # Signal candle ki bandish direction ke haq mein kitni mazboot hai (10 tak)
        rng = sig["h"] - sig["l"]
        if rng > 0:
            close_loc = (sig["c"] - sig["l"]) / rng
            conf = 10 * (close_loc if direction == "LONG" else 1 - close_loc)
            score += conf
            if conf >= 8:
                reasons.append("Signal candle mazboot band hui")

        if 0.8 <= risk_pct <= 3.0:
            score += 5
            reasons.append(f"Risk munasib hai ({risk_pct:.1f}%)")
        elif risk_pct <= 5.0:
            score += 3

        out.append({
            "partial": p, "direction": direction, "entry": entry, "sl": sl,
            "tp1": tp1, "tp2": tp2, "risk_pct": risk_pct,
            "score": round(min(score, 100)), "reasons": reasons,
            "rsi": round(rsi) if rsi is not None else None,
            "vol_ratio": round(vol_ratio, 2),
        })
    return out


def rnd(v):
    if v is None:
        return None
    if abs(v) >= 100:
        return round(v, 2)
    if abs(v) >= 1:
        return round(v, 4)
    return round(v, 8)


def make_alert(symbol, candles, p, tf):
    sig = candles[-1]
    prev = candles[-2]
    change_pct = (sig["c"] / prev["c"] - 1) * 100 if prev["c"] else 0
    if tf == "4H":
        date = datetime.fromtimestamp(sig["t"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    else:
        date = datetime.fromtimestamp(sig["t"], tz=timezone.utc).strftime("%Y-%m-%d")
    touches = p["_touches"]
    line = p["_line"]
    start = max(0, len(candles) - CHART_CANDLES)
    if touches:
        start = min(start, max(0, touches[0][0] - 3))
    chart = candles[start:]
    return {
        "symbol": symbol,
        "coin": symbol.replace("_USDT", ""),
        "type": p["type"],
        "side": p["side"],
        "tf": tf,
        "price": rnd(PRICES.get(symbol) or sig["c"]),
        "signal_close": rnd(sig["c"]),
        "contract_size": CONTRACT_SIZES.get(symbol, 1),
        "change_pct": round(change_pct, 2),
        "date": date,
        "detail": p["detail"],
        "strength": p["strength"],
        "touches": [{"i": i - start, "price": rnd(v)} for i, v in touches],
        "line": (
            {"x1": line[0] - start, "y1": rnd(line[1]), "x2": line[2] - start, "y2": rnd(line[3])}
            if line else None
        ),
        "candles": [
            {"t": c["t"], "o": rnd(c["o"]), "h": rnd(c["h"]), "l": rnd(c["l"]), "c": rnd(c["c"])}
            for c in chart
        ],
    }


def scan_coin(symbol, do_trade=False):
    candles = get_candles(symbol)
    if len(candles) < 10:
        # MEXC kabhi rate-limit par khaali data de deta hai — ek dafa araam se dobara
        time.sleep(2)
        candles = get_candles(symbol)
    if len(candles) < 10:
        raise RuntimeError(f"sirf {len(candles)} candles mileen")
    if len(candles) < 60:
        return symbol, [], [], []
    partials = trendline_alerts(candles)
    d = doji_alert(candles)
    if d:
        partials.append(d)
    alerts = [make_alert(symbol, candles, p, "1D") for p in partials]

    trades, cand_scores = [], []
    if do_trade:
        try:
            candles4h = get_candles(symbol, interval="Hour4", days=45)
            if len(candles4h) < 80:
                time.sleep(1)
                candles4h = get_candles(symbol, interval="Hour4", days=45)
            for cand in trade_candidates(symbol, candles4h, candles):
                cand_scores.append(cand["score"])
                if cand["score"] < TRADE_MIN_SCORE:
                    continue
                alert = make_alert(symbol, candles4h, cand["partial"], "4H")
                alert.update({
                    "type": "trade4h",
                    "signal_type": cand["partial"]["type"],
                    "direction": cand["direction"],
                    "score": cand["score"],
                    "strength": cand["score"],
                    "entry": rnd(cand["entry"]),
                    "sl": rnd(cand["sl"]),
                    "tp1": rnd(cand["tp1"]),
                    "tp2": rnd(cand["tp2"]),
                    "risk_pct": round(cand["risk_pct"], 2),
                    "reasons": cand["reasons"],
                    "rsi": cand["rsi"],
                    "vol_ratio": cand["vol_ratio"],
                    "detail": f"{cand['direction']} setup · score {cand['score']}/100",
                })
                trades.append(alert)
        except Exception as e:  # noqa: BLE001 - 4H fail ho to 1D alerts phir bhi aayen
            print(f"4H fail {symbol}: {e}", file=sys.stderr)
    return symbol, alerts, trades, cand_scores


def main():
    limit = int(os.environ.get("SCAN_LIMIT", "0") or 0)
    symbols = get_symbols(limit)
    try:
        req = urllib.request.Request("https://api.mexc.com/api/v1/contract/detail", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            for row in json.load(r).get("data", []):
                CONTRACT_SIZES[row["symbol"]] = float(row.get("contractSize") or 1)
    except Exception as e:
        print(f"contract sizes nahi mile: {e}", file=sys.stderr)
    trade_symbols = set(symbols[:TRADE_TOP_N])
    print(f"Scan shuru: {len(symbols)} coins (1D sab, 4H trade top {len(trade_symbols)})", flush=True)
    alerts, trades, cand_scores = [], [], []
    scanned = 0
    failed = 0
    failed_symbols = []

    def collect(fut):
        nonlocal scanned
        _, found, found_trades, scores = fut.result()
        scanned += 1
        alerts.extend(found)
        trades.extend(found_trades)
        cand_scores.extend(scores)

    with ThreadPoolExecutor(max_workers=18) as ex:
        futures = {ex.submit(scan_coin, s, s in trade_symbols): s for s in symbols}
        for fut in as_completed(futures):
            try:
                collect(fut)
            except Exception as e:  # noqa: BLE001
                failed_symbols.append(futures[fut])
                print(f"fail {futures[fut]}: {e}", file=sys.stderr)
    if failed_symbols:
        print(f"Doosri koshish: {len(failed_symbols)} coins araam se dobara", flush=True)
        time.sleep(2)
        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = {ex.submit(scan_coin, s, s in trade_symbols): s for s in failed_symbols}
            for fut in as_completed(futures):
                try:
                    collect(fut)
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    print(f"fail dobara {futures[fut]}: {e}", file=sys.stderr)
    alerts.sort(key=lambda a: a["strength"], reverse=True)
    trades.sort(key=lambda a: a["score"], reverse=True)
    # Liquidity chart candles: sirf alert/trade walay unique coins ke liye
    liq_symbols = sorted({a["symbol"] for a in alerts} | {t["symbol"] for t in trades})
    liq_map = {}
    if liq_symbols:
        print(f"Liquidity candles: {len(liq_symbols)} coins x 6 timeframe", flush=True)
        with ThreadPoolExecutor(max_workers=12) as ex:
            futures = {ex.submit(get_liq_candles, s): s for s in liq_symbols}
            for fut in as_completed(futures):
                try:
                    liq_map[futures[fut]] = fut.result()
                except Exception:  # noqa: BLE001
                    liq_map[futures[fut]] = {}
    for a in alerts + trades:
        a["liq_candles"] = liq_map.get(a["symbol"], {})
    signal_date = max((a["date"] for a in alerts), default=None)
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "signal_date": signal_date,
        "scanned": scanned,
        "failed": failed,
        "alerts": alerts,
        "trades4h": trades,
        "trade_min_score": TRADE_MIN_SCORE,
        "trade_scanned": len(trade_symbols),
    }
    with open("alerts.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    counts = {}
    for a in alerts:
        counts[a["type"]] = counts.get(a["type"], 0) + 1
    top_scores = sorted(cand_scores, reverse=True)[:10]
    print(f"Done: scanned={scanned} failed={failed} alerts={len(alerts)} {counts} "
          f"signal_date={signal_date}")
    print(f"4H Trade: candidates={len(cand_scores)} top_scores={top_scores} "
          f"threshold={TRADE_MIN_SCORE} trades={len(trades)} "
          f"{[(t['coin'], t['direction'], t['score']) for t in trades]}")


if __name__ == "__main__":
    main()
