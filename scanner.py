#!/usr/bin/env python3
"""
MEXC Futures 1D Scanner
- Sirf band (closed) 1D candle par signals.
- Trendline: sab se bahar wali bari wick tips par baithi line.
  Jis line ke paar ek bhi wick 0.15% se zyada nikli ho, wo reject.
- Doji ke baad green 1D close.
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


def fetch_json(path, retries=3, timeout=12):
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


def get_candles(symbol):
    start = int(time.time()) - 225 * 86400
    url = f"/api/v1/contract/kline/{symbol}?interval=Day1&start={start}"
    data = fetch_json(url).get("data") or {}
    times = data.get("time") or []
    candles = []
    for i, t in enumerate(times):
        try:
            candles.append({
                "t": int(t),
                "o": float(data["open"][i]),
                "h": float(data["high"][i]),
                "l": float(data["low"][i]),
                "c": float(data["close"][i]),
            })
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    # Sirf band candles: aaj ke UTC din se pehle wali
    now = datetime.now(timezone.utc)
    today_start = int(datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp())
    closed = [c for c in candles if c["t"] < today_start]
    closed.sort(key=lambda c: c["t"])
    return closed


def pivots(candles, side):
    """Major swing pivots. side='high' resistance, 'low' support."""
    n = len(candles)
    out = []
    for i in range(PIVOT_WINDOW, n - PIVOT_WINDOW):
        window = candles[i - PIVOT_WINDOW:i + PIVOT_WINDOW + 1]
        if side == "high":
            v = candles[i]["h"]
            if v >= max(c["h"] for c in window) and v > candles[i - 1]["h"] and v >= candles[i + 1]["h"]:
                out.append((i, v))
        else:
            v = candles[i]["l"]
            if v <= min(c["l"] for c in window) and v < candles[i - 1]["l"] and v <= candles[i + 1]["l"]:
                out.append((i, v))
    # Qareebi duplicate pivots hatao: 5 din ke andar sirf sab se extreme rakho
    cleaned = []
    for i, v in out:
        if cleaned and i - cleaned[-1][0] < MIN_TOUCH_GAP:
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


def trendline_alerts(candles):
    """Best touch aur best break alert (har type ka ek) wapas karta hai."""
    n = len(candles)
    sig = n - 1
    if n < 60:
        return []
    results = {}  # (type, side) -> (score, alert_dict_partial)

    for side in ("high", "low"):
        piv = [p for p in pivots(candles, side) if sig - p[0] <= MAX_LOOKBACK and sig - p[0] >= MIN_TOUCH_GAP]
        if len(piv) < 2:
            continue
        sig_candle = candles[sig]
        # Signal candle khud bhi numayan ho (pichli 7 candles se extreme)
        prev7 = candles[sig - 7:sig]
        sig_major = (
            sig_candle["h"] >= max(c["h"] for c in prev7)
            if side == "high"
            else sig_candle["l"] <= min(c["l"] for c in prev7)
        )

        for a in range(len(piv)):
            for b in range(a + 1, len(piv)):
                x1, y1 = piv[a]
                x2, y2 = piv[b]
                if x2 - x1 < MIN_TOUCH_GAP or sig - x2 < MIN_TOUCH_GAP:
                    continue
                # Line ki slope hadd se zyada tez na ho (rozana ~3% se zyada nahi)
                if y1 <= 0 or abs(y2 / y1 - 1) / max(x2 - x1, 1) > 0.03:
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
        "detail": "Doji ke baad green close",
        "strength": strength,
        "_touches": [],
        "_line": None,
    }


def rnd(v):
    if v is None:
        return None
    if abs(v) >= 100:
        return round(v, 2)
    if abs(v) >= 1:
        return round(v, 4)
    return round(v, 8)


def scan_coin(symbol):
    candles = get_candles(symbol)
    if len(candles) < 10:
        # MEXC kabhi rate-limit par khaali data de deta hai — ek dafa araam se dobara
        time.sleep(2)
        candles = get_candles(symbol)
    if len(candles) < 10:
        raise RuntimeError(f"sirf {len(candles)} candles mileen")
    if len(candles) < 60:
        return symbol, []
    sig = candles[-1]
    prev = candles[-2]
    change_pct = (sig["c"] / prev["c"] - 1) * 100 if prev["c"] else 0
    date = datetime.fromtimestamp(sig["t"], tz=timezone.utc).strftime("%Y-%m-%d")
    coin = symbol.replace("_USDT", "")

    partials = trendline_alerts(candles)
    d = doji_alert(candles)
    if d:
        partials.append(d)

    alerts = []
    for p in partials:
        touches = p.pop("_touches")
        line = p.pop("_line")
        # Chart window: aakhri 120 candles, lekin pehla touch lazmi andar ho
        start = max(0, len(candles) - CHART_CANDLES)
        if touches:
            start = min(start, max(0, touches[0][0] - 3))
        chart = candles[start:]
        alert = {
            "symbol": symbol,
            "coin": coin,
            "type": p["type"],
            "side": p["side"],
            "price": rnd(PRICES.get(symbol) or sig["c"]),
            "signal_close": rnd(sig["c"]),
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
        alerts.append(alert)
    return symbol, alerts


def main():
    limit = int(os.environ.get("SCAN_LIMIT", "0") or 0)
    symbols = get_symbols(limit)
    print(f"Scan shuru: {len(symbols)} coins", flush=True)
    alerts = []
    scanned = 0
    failed = 0
    failed_symbols = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        futures = {ex.submit(scan_coin, s): s for s in symbols}
        for fut in as_completed(futures):
            try:
                _, found = fut.result()
                scanned += 1
                alerts.extend(found)
            except Exception as e:  # noqa: BLE001
                failed_symbols.append(futures[fut])
                print(f"fail {futures[fut]}: {e}", file=sys.stderr)
    if failed_symbols:
        print(f"Doosri koshish: {len(failed_symbols)} coins araam se dobara", flush=True)
        time.sleep(5)
        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = {ex.submit(scan_coin, s): s for s in failed_symbols}
            for fut in as_completed(futures):
                try:
                    _, found = fut.result()
                    scanned += 1
                    alerts.extend(found)
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    print(f"fail dobara {futures[fut]}: {e}", file=sys.stderr)
    alerts.sort(key=lambda a: a["strength"], reverse=True)
    signal_date = max((a["date"] for a in alerts), default=None)
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "signal_date": signal_date,
        "scanned": scanned,
        "failed": failed,
        "alerts": alerts,
    }
    with open("alerts.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    counts = {}
    for a in alerts:
        counts[a["type"]] = counts.get(a["type"], 0) + 1
    print(f"Done: scanned={scanned} failed={failed} alerts={len(alerts)} {counts} signal_date={signal_date}")


if __name__ == "__main__":
    main()
