import math
from datetime import datetime, timedelta

import requests
from flask import Flask, jsonify, request

app = Flask(__name__)

RISK_FREE_RATE = 0.065  # 6.5% India 10Y G-Sec proxy
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


def calc_cagr(points, years):
    if len(points) < 2:
        return None
    end_date, end_val = points[-1]
    if end_val <= 0:
        return None

    if years is None:
        start_date, start_val = points[0]
        actual_years = (end_date - start_date).days / 365.25
        if actual_years < 0.25 or start_val <= 0:
            return None
        return round(((end_val / start_val) ** (1 / actual_years) - 1) * 100, 2)

    target_date = end_date - timedelta(days=int(years * 365.25))
    start_val = None
    for d, v in points:
        if d <= target_date:
            start_val = v
        else:
            break
    if start_val is None or start_val <= 0:
        return None
    return round(((end_val / start_val) ** (1 / years) - 1) * 100, 2)


def calc_risk_metrics(points):
    if len(points) < 30:
        return None, None, None
    prices = [v for _, v in points]
    rets = [(prices[i] - prices[i - 1]) / prices[i - 1] for i in range(1, len(prices)) if prices[i - 1] > 0]
    if len(rets) < 2:
        return None, None, None

    mean_ret = sum(rets) / len(rets)
    variance = sum((r - mean_ret) ** 2 for r in rets) / (len(rets) - 1)
    std_daily = math.sqrt(variance)

    vol = std_daily * math.sqrt(252)
    ann_ret = mean_ret * 252
    sharpe = (ann_ret - RISK_FREE_RATE) / vol if vol > 0 else None

    peak = prices[0]
    max_dd = 0.0
    for p in prices:
        if p > peak:
            peak = p
        if peak > 0:
            dd = (p - peak) / peak
            if dd < max_dd:
                max_dd = dd

    return (
        round(vol * 100, 2),
        round(sharpe, 2) if sharpe is not None else None,
        round(max_dd * 100, 2),
    )


def calc_technicals(points):
    """Pure Python RSI(14), SMA 50, SMA 200, and 90-day Support/Resistance."""
    prices = [v for _, v in points]
    n = len(prices)
    if n < 15:
        return {"rsi14": None, "sma50": None, "sma200": None, "support": None, "resistance": None}

    # RSI 14
    gains, losses = [], []
    for i in range(n - 14, n):
        diff = prices[i] - prices[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / 14
    avg_loss = sum(losses) / 14
    if avg_loss == 0:
        rsi14 = 100.0
    else:
        rs = avg_gain / avg_loss
        rsi14 = round(100 - (100 / (1 + rs)), 2)

    sma50 = round(sum(prices[-50:]) / 50, 2) if n >= 50 else None
    sma200 = round(sum(prices[-200:]) / 200, 2) if n >= 200 else None

    recent = prices[-90:] if n >= 90 else prices
    support = round(min(recent), 2)
    resistance = round(max(recent), 2)

    return {
        "rsi14": rsi14,
        "sma50": sma50,
        "sma200": sma200,
        "support": support,
        "resistance": resistance,
    }


def downsample_chart_with_ma(points, max_points=80):
    if not points:
        return [], [], [], []
    prices = [v for _, v in points]
    n = len(points)

    # Precompute rolling SMA50 and SMA200
    sma50_full = [None] * n
    sma200_full = [None] * n
    run50 = 0.0
    run200 = 0.0
    for i, p in enumerate(prices):
        run50 += p
        if i >= 50:
            run50 -= prices[i - 50]
        if i >= 49:
            sma50_full[i] = round(run50 / 50, 2)

        run200 += p
        if i >= 200:
            run200 -= prices[i - 200]
        if i >= 199:
            sma200_full[i] = round(run200 / 200, 2)

    step = max(1, n // max_points)
    idxs = list(range(0, n, step))
    if idxs[-1] != n - 1:
        idxs.append(n - 1)

    labels = [points[i][0].strftime("%b %Y") for i in idxs]
    values = [round(points[i][1], 2) for i in idxs]
    s50 = [sma50_full[i] for i in idxs]
    s200 = [sma200_full[i] for i in idxs]
    return labels, values, s50, s200


def fetch_latest_price(inst_type, symbol):
    try:
        if inst_type == "mf":
            r = requests.get(f"https://api.mfapi.in/mf/{symbol}/latest", timeout=6)
            if r.ok:
                data = r.json().get("data") or []
                if data:
                    return round(float(data[0]["nav"]), 2)
        else:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                params={"range": "5d", "interval": "1d"},
                headers=HEADERS,
                timeout=6,
            )
            if r.ok:
                res = (r.json().get("chart", {}).get("result") or [None])[0]
                if res:
                    p = res.get("meta", {}).get("regularMarketPrice")
                    if p:
                        return round(float(p), 2)
    except Exception:
        pass
    return None


@app.route("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])

    results = []
    try:
        r = requests.get(
            "https://query2.finance.yahoo.com/v1/finance/search",
            params={"q": q, "quotesCount": 12, "newsCount": 0},
            headers=HEADERS,
            timeout=6,
        )
        if r.ok:
            for item in r.json().get("quotes", []):
                sym = item.get("symbol", "")
                exch = item.get("exchange", "")
                if sym.endswith((".NS", ".BO")) or sym.startswith(("^NSE", "^BSE")) or exch in ("NSI", "BSE"):
                    results.append({
                        "type": "stock",
                        "symbol": sym,
                        "name": item.get("longname") or item.get("shortname") or sym,
                        "sub": f"{item.get('quoteType', 'EQUITY')} • {exch or 'NSE/BSE'}",
                    })
    except Exception:
        pass

    if not any(r["type"] == "stock" for r in results) and " " not in q:
        candidate = q.upper() if q.upper().endswith((".NS", ".BO")) else f"{q.upper()}.NS"
        results.append({
            "type": "stock",
            "symbol": candidate,
            "name": f"Try direct NSE ticker: {candidate}",
            "sub": "Direct Lookup • NSE",
        })

    try:
        resp = requests.get(f"https://api.mfapi.in/mf/search?q={q}", timeout=6)
        if resp.ok:
            for mf in resp.json()[:8]:
                results.append({
                    "type": "mf",
                    "symbol": str(mf["schemeCode"]),
                    "name": mf["schemeName"],
                    "sub": f"Mutual Fund • Code {mf['schemeCode']}",
                })
    except Exception:
        pass

    return jsonify(results[:15])


@app.route("/api/prices", methods=["POST"])
def api_prices():
    items = request.json or []
    out = {}
    for it in items[:25]:
        sym = str(it.get("symbol", "")).strip()
        typ = it.get("type", "stock")
        if sym:
            p = fetch_latest_price(typ, sym)
            if p is not None:
                out[sym] = p
    return jsonify(out)


@app.route("/api/instrument")
def api_instrument():
    inst_type = request.args.get("type", "stock")
    symbol = request.args.get("symbol", "").strip()
    if not symbol:
        return jsonify({"error": "Missing symbol"}), 400

    try:
        if inst_type == "mf":
            resp = requests.get(f"https://api.mfapi.in/mf/{symbol}", timeout=10)
            if not resp.ok:
                return jsonify({"error": "Mutual fund not found"}), 404
            payload = resp.json()
            meta = payload.get("meta", {})
            data = payload.get("data", [])
            if not data:
                return jsonify({"error": "No NAV history available"}), 404

            points = []
            for row in data:
                try:
                    d = datetime.strptime(row["date"], "%d-%m-%Y")
                    v = float(row["nav"])
                    if v > 0:
                        points.append((d, v))
                except Exception:
                    continue

            points.sort(key=lambda x: x[0])
            if not points:
                return jsonify({"error": "Invalid NAV data"}), 404

            cutoff_1y = points[-1][0] - timedelta(days=365)
            last_1y = [v for d, v in points if d >= cutoff_1y] or [points[-1][1]]
            vol, sharpe, max_dd = calc_risk_metrics(points)
            tech = calc_technicals(points)
            labels, values, s50, s200 = downsample_chart_with_ma(points)

            return jsonify({
                "type": "mf",
                "symbol": symbol,
                "name": meta.get("scheme_name", symbol),
                "category": meta.get("scheme_category", "Mutual Fund"),
                "fundHouse": meta.get("fund_house", "N/A"),
                "price": round(points[-1][1], 2),
                "priceLabel": "Latest NAV",
                "asOf": points[-1][0].strftime("%d %b %Y"),
                "high52": round(max(last_1y), 2),
                "low52": round(min(last_1y), 2),
                "cagr1y": calc_cagr(points, 1),
                "cagr3y": calc_cagr(points, 3),
                "cagr5y": calc_cagr(points, 5),
                "cagrMax": calc_cagr(points, None),
                "volatility": vol,
                "sharpe": sharpe,
                "maxDrawdown": max_dd,
                "tech": tech,
                "chartLabels": labels,
                "chartValues": values,
                "chartSma50": s50,
                "chartSma200": s200,
            })

        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={"range": "max", "interval": "1d"},
            headers=HEADERS,
            timeout=10,
        )
        if not r.ok:
            return jsonify({"error": f"No market data found for {symbol}"}), 404

        res_list = r.json().get("chart", {}).get("result") or []
        if not res_list:
            return jsonify({"error": f"No market data found for {symbol}"}), 404

        res0 = res_list[0]
        meta = res0.get("meta", {})
        timestamps = res0.get("timestamp") or []
        closes = (res0.get("indicators", {}).get("quote") or [{}])[0].get("close") or []

        points = [(datetime.fromtimestamp(ts), float(c)) for ts, c in zip(timestamps, closes) if c is not None and c > 0]
        if not points:
            return jsonify({"error": f"No price history for {symbol}"}), 404

        cutoff_1y = points[-1][0] - timedelta(days=365)
        last_1y = [v for d, v in points if d >= cutoff_1y] or [points[-1][1]]
        vol, sharpe, max_dd = calc_risk_metrics(points)
        tech = calc_technicals(points)
        labels, values, s50, s200 = downsample_chart_with_ma(points)

        price = meta.get("regularMarketPrice") or points[-1][1]
        high52 = meta.get("fiftyTwoWeekHigh") or max(last_1y)
        low52 = meta.get("fiftyTwoWeekLow") or min(last_1y)

        return jsonify({
            "type": "stock",
            "symbol": symbol,
            "name": meta.get("longName") or meta.get("shortName") or symbol,
            "category": meta.get("instrumentType", "Equity"),
            "fundHouse": meta.get("exchangeName", "NSE/BSE"),
            "price": round(float(price), 2),
            "priceLabel": "Live/Last Price",
            "asOf": points[-1][0].strftime("%d %b %Y"),
            "high52": round(float(high52), 2),
            "low52": round(float(low52), 2),
            "cagr1y": calc_cagr(points, 1),
            "cagr3y": calc_cagr(points, 3),
            "cagr5y": calc_cagr(points, 5),
            "cagrMax": calc_cagr(points, None),
            "volatility": vol,
            "sharpe": sharpe,
            "maxDrawdown": max_dd,
            "tech": tech,
            "chartLabels": labels,
            "chartValues": values,
            "chartSma50": s50,
            "chartSma200": s200,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/")
def index():
    return HTML_PAGE


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>FinPulse India — Live Market Predictor & Portfolio</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script>tailwind.config = { darkMode: 'class' }</script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/jspdf@2.5.1/dist/jspdf.umd.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/jspdf-autotable@3.8.2/dist/jspdf.plugin.autotable.min.js"></script>
</head>
<body class="bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100 min-h-screen font-sans transition-colors">
  <div class="max-w-7xl mx-auto px-4 py-5 space-y-5">
    <!-- Top Header & Tabs -->
    <div class="flex flex-wrap items-center justify-between gap-4 border-b border-slate-300 dark:border-slate-800 pb-4">
      <div>
        <h1 class="text-2xl font-bold text-emerald-600 dark:text-emerald-400">FinPulse India <span class="text-xs bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 px-2 py-0.5 rounded ml-1">PRO LIVE</span></h1>
        <p class="text-xs text-slate-500 dark:text-slate-400">NSE/BSE Stocks, ETFs & Mutual Funds • Technicals • Portfolio • Watchlist • PDF Export</p>
      </div>
      <div class="flex items-center gap-2 flex-wrap">
        <button onclick="switchTab('predictor')" id="tab-predictor" class="nav-tab px-3.5 py-2 text-xs font-semibold rounded-lg bg-emerald-600 text-white">Predictor & Technicals</button>
        <button onclick="switchTab('portfolio')" id="tab-portfolio" class="nav-tab px-3.5 py-2 text-xs font-semibold rounded-lg bg-slate-200 dark:bg-slate-800">Portfolio Tracker</button>
        <button onclick="switchTab('watchlist')" id="tab-watchlist" class="nav-tab px-3.5 py-2 text-xs font-semibold rounded-lg bg-slate-200 dark:bg-slate-800">Watchlist (<span id="wlCount">0</span>)</button>
        <button onclick="toggleTheme()" class="px-3 py-2 text-xs rounded-lg bg-slate-200 dark:bg-slate-800 hover:opacity-80" title="Toggle Dark/Light Mode">🌓</button>
      </div>
    </div>

    <!-- ==================== TAB 1: PREDICTOR & TECHNICALS ==================== -->
    <div id="view-predictor" class="space-y-6">
      <!-- Quick Chips + Search -->
      <div class="space-y-3">
        <div class="flex gap-2 flex-wrap">
          <button onclick="loadInstrument('stock','RELIANCE.NS')" class="px-3 py-1 text-xs bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 hover:border-emerald-500 rounded-lg">RELIANCE.NS</button>
          <button onclick="loadInstrument('stock','TATAGOLD.NS')" class="px-3 py-1 text-xs bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 hover:border-emerald-500 rounded-lg">TATAGOLD.NS</button>
          <button onclick="loadInstrument('stock','TATSILV.NS')" class="px-3 py-1 text-xs bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 hover:border-emerald-500 rounded-lg">TATSILV.NS</button>
          <button onclick="loadInstrument('stock','^NSEI')" class="px-3 py-1 text-xs bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 hover:border-emerald-500 rounded-lg">NIFTY 50</button>
          <button onclick="loadInstrument('mf','122639')" class="px-3 py-1 text-xs bg-white dark:bg-slate-800 border border-slate-300 dark:border-slate-700 hover:border-emerald-500 rounded-lg">Parag Parikh Flexi Cap</button>
        </div>
        <div class="relative">
          <input id="searchInput" type="text" placeholder="Search NSE/BSE stock, ETF, index, or Indian Mutual Fund (e.g., HDFCBANK, TATAGOLD, Motilal Oswal Flexi)..."
            class="w-full bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 focus:border-emerald-500 rounded-xl px-4 py-3 text-sm outline-none" />
          <div id="searchDropdown" class="hidden absolute z-30 w-full mt-1 bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-xl shadow-2xl max-h-80 overflow-y-auto"></div>
        </div>
      </div>

      <!-- Instrument Details + Technical Indicators Card -->
      <div id="instCard" class="hidden bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-5 shadow-sm">
        <div class="flex flex-wrap justify-between items-start gap-4">
          <div>
            <div class="flex items-center gap-2">
              <span id="instBadge" class="text-xs font-semibold px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-700 dark:text-emerald-300">STOCK</span>
              <span id="instSymbol" class="text-xs text-slate-500 dark:text-slate-400 font-mono"></span>
            </div>
            <h2 id="instName" class="text-xl font-bold mt-1"></h2>
            <p id="instMeta" class="text-xs text-slate-500 dark:text-slate-400"></p>
          </div>
          <div class="text-right">
            <div id="instPrice" class="text-2xl font-bold text-emerald-600 dark:text-emerald-400"></div>
            <div id="instAsOf" class="text-xs text-slate-500 dark:text-slate-400"></div>
            <div class="mt-2 flex gap-2 justify-end flex-wrap">
              <button onclick="addToWatchlist()" class="px-3 py-1 text-xs bg-amber-600 hover:bg-amber-500 text-white rounded-lg font-medium">★ Watchlist</button>
              <button onclick="prefillPortfolio()" class="px-3 py-1 text-xs bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg font-medium">+ Buy to Portfolio</button>
              <button onclick="pinCurrent()" class="px-3 py-1 text-xs bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg font-medium">+ Compare</button>
            </div>
          </div>
        </div>

        <!-- Clickable CAGR Pills -->
        <div>
          <div class="text-xs text-slate-500 dark:text-slate-400 mb-2">Historical CAGR (click any pill to load into calculator):</div>
          <div id="cagrPills" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
        </div>

        <!-- Technical Indicators Strip -->
        <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
            <div class="text-slate-500 dark:text-slate-400">RSI (14-Day)</div>
            <div id="tRsi" class="font-bold text-sm mt-1">—</div>
          </div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
            <div class="text-slate-500 dark:text-slate-400">50-Day MA</div>
            <div id="tSma50" class="font-bold text-sm mt-1 text-sky-500">—</div>
          </div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
            <div class="text-slate-500 dark:text-slate-400">200-Day MA</div>
            <div id="tSma200" class="font-bold text-sm mt-1 text-amber-500">—</div>
          </div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
            <div class="text-slate-500 dark:text-slate-400">90D Support</div>
            <div id="tSup" class="font-bold text-sm mt-1 text-emerald-500">—</div>
          </div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
            <div class="text-slate-500 dark:text-slate-400">90D Resistance</div>
            <div id="tRes" class="font-bold text-sm mt-1 text-rose-500">—</div>
          </div>
        </div>

        <!-- Risk Metrics + Historical Chart with MA Overlays -->
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div class="grid grid-cols-2 gap-3 text-xs">
            <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">52W Low / High</div><div id="m52w" class="font-semibold mt-1"></div></div>
            <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">Volatility (Std Dev)</div><div id="mVol" class="font-semibold mt-1"></div></div>
            <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">Sharpe Ratio</div><div id="mSharpe" class="font-semibold mt-1"></div></div>
            <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">Max Drawdown</div><div id="mDd" class="font-semibold mt-1 text-rose-500"></div></div>
          </div>
          <div class="lg:col-span-2 bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800 h-56">
            <canvas id="histChart"></canvas>
          </div>
        </div>
      </div>

      <!-- Calculator Section -->
      <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div class="lg:col-span-4 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-4">
          <div class="flex flex-wrap gap-1.5">
            <button onclick="setMode('sip')" id="btn-sip" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-emerald-600 text-white font-semibold">SIP</button>
            <button onclick="setMode('stepup')" id="btn-stepup" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-200 dark:bg-slate-800">Step-Up SIP</button>
            <button onclick="setMode('lumpsum')" id="btn-lumpsum" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-200 dark:bg-slate-800">Lumpsum</button>
            <button onclick="setMode('swp')" id="btn-swp" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-200 dark:bg-slate-800">SWP</button>
            <button onclick="setMode('goal')" id="btn-goal" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-200 dark:bg-slate-800">Goal</button>
          </div>
          <div class="space-y-3 text-sm">
            <div>
              <label id="amtLabel" class="text-xs text-slate-500 dark:text-slate-400">Monthly SIP Amount (₹)</label>
              <input id="amount" type="number" value="10000" oninput="calculate()" class="w-full mt-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
            </div>
            <div id="stepupWrap" class="hidden">
              <label class="text-xs text-slate-500 dark:text-slate-400">Annual Step-Up (%)</label>
              <input id="stepupPct" type="number" value="10" oninput="calculate()" class="w-full mt-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
            </div>
            <div id="swpWrap" class="hidden">
              <label class="text-xs text-slate-500 dark:text-slate-400">Monthly Withdrawal (₹)</label>
              <input id="swpWithdraw" type="number" value="15000" oninput="calculate()" class="w-full mt-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
            </div>
            <div>
              <label class="text-xs text-slate-500 dark:text-slate-400 flex justify-between"><span>Expected Return (CAGR %)</span><span id="rateVal" class="text-emerald-600 dark:text-emerald-400 font-semibold">12%</span></label>
              <input id="rate" type="range" min="1" max="35" step="0.1" value="12" oninput="calculate()" class="w-full accent-emerald-500" />
            </div>
            <div>
              <label class="text-xs text-slate-500 dark:text-slate-400 flex justify-between"><span>Time Horizon (Years)</span><span id="yearsVal" class="text-emerald-600 dark:text-emerald-400 font-semibold">10 Yrs</span></label>
              <input id="years" type="range" min="1" max="40" value="10" oninput="calculate()" class="w-full accent-emerald-500" />
            </div>
            <div class="grid grid-cols-2 gap-3 pt-2 border-t border-slate-200 dark:border-slate-800">
              <div>
                <label class="text-xs text-slate-500 dark:text-slate-400">Inflation (%)</label>
                <input id="inflation" type="number" value="6" step="0.5" oninput="calculate()" class="w-full mt-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1.5 text-xs" />
              </div>
              <div>
                <label class="text-xs text-slate-500 dark:text-slate-400">Tax Rule (FY 26-27)</label>
                <select id="tax
