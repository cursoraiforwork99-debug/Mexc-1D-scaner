# MEXC Scanner — Futures 1D Alerts

Ye app MEXC futures ke coins ko sirf **1D (daily) candle** par check karti hai aur saaf alerts deti hai. Mobile ke liye bani hai, Roman Urdu mein hai.

## Kya alerts milte hain?

1. **3 Touch** — Trendline ki teesri wick touch. Line sab se bahar wali bari wick tips par baithi hoti hai; jis line ke paar ek bhi wick nikli ho, wo reject ho jati hai.
2. **3ra Touch Break** — Jis line ke 2 touch pehle ban chuke hon aur teesri dafa candle usay tod kar band (close) ho jaye.
3. **Doji + Green** — Ek doji candle ke baad agli 1D candle green close ho.

Sirf **band (closed) candle** par signal banta hai. Jo candle abhi ban rahi hai, wo shamil nahi hoti.

Har alert par tap karo to saaf chart khulta hai: sirf candles, ek trendline, aur wick tips par 1-2-3 ke nishan. Koi extra indicator nahi.

## Kaise chalta hai?

- `scanner.py` MEXC ki public API se sab USDT futures coins ki 1D candles lata hai aur signals dhoondhta hai. Koi API key nahi chahiye.
- GitHub Actions roz **00:20 UTC** (1D candle band hone ke baad) aur **12:20 UTC** par khud scan chalata hai, `alerts.json` update karta hai aur GitHub Pages par app deploy kar deta hai.
- `index.html` wohi `alerts.json` parh kar alerts dikhata hai. App khulte hi alerts tayyar milte hain, scan ka intezaar nahi karna parta.

## App ka link

GitHub Pages on hone ke baad link is tarha ka hoga:

```
https://<tumhara-github-username>.github.io/mexc-futures-1d-scanner/
```

Mobile Chrome mein ye link khol kar **⋮ menu → Add to Home screen** kar lo. Naam "MEXC Scanner" aur apna icon lagega, bilkul app ki tarha.

## Manual scan kaise karoon?

GitHub repo mein **Actions** tab kholo → **"MEXC 1D Scan aur Pages Deploy"** workflow chuno → **Run workflow** dabao. Kuch minute mein naye alerts app par aa jayenge.

Apne computer par test karna ho to:

```bash
SCAN_LIMIT=300 python3 scanner.py   # sirf top 300 coins
python3 scanner.py                  # sab coins
```

## Rules (short mein)

- Trendline touches hamesha **wick** par, body par nahi.
- Touch sirf bari swing wicks par banta hai, choti wick par nahi.
- Line ke paar wick nikli to line reject — ghalat chart nahi dikhega.
- Alerts kam lekin saaf honge. Quality, quantity se pehle.

Ye sirf scanner hai, financial advice nahi. Trade apni tehqeeq se karo.

Website: https://cursoraiforwork99-debug.github.io/Mexc-1D-scaner/
