import json
import math
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from flask import Flask, jsonify, request

app = Flask(__name__)

RISK_FREE_RATE = 0.065  # 6.5% India 10Y G-Sec proxy
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


def http_get_json(url, params=None, timeout=10):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
    prices = [v for _, v in points]
    n = len(prices)
    if n < 15:
        return {"rsi14": None, "sma50": None, "sma200": None, "support": None, "resistance": None}

    gains, losses = [], []
    for i in range(n - 14, n):
        diff = prices[i] - prices[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / 14
    avg_loss = sum(losses) / 14
    rsi14 = 100.0 if avg_loss == 0 else round(100 - (100 / (1 + (avg_gain / avg_loss))), 2)

    sma50 = round(sum(prices[-50:]) / 50, 2) if n >= 50 else None
    sma200 = round(sum(prices[-200:]) / 200, 2) if n >= 200 else None

    recent = prices[-90:] if n >= 90 else prices
    return {
        "rsi14": rsi14,
        "sma50": sma50,
        "sma200": sma200,
        "support": round(min(recent), 2),
        "resistance": round(max(recent), 2),
    }


def downsample_chart_with_ma(points, max_points=80):
    if not points:
        return [], [], [], []
    prices = [v for _, v in points]
    n = len(points)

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
            payload = http_get_json(f"https://api.mfapi.in/mf/{symbol}/latest", timeout=6)
            data = payload.get("data") or []
            if data:
                return round(float(data[0]["nav"]), 2)
        else:
            payload = http_get_json(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}",
                params={"range": "5d", "interval": "1d"},
                timeout=6,
            )
            res = (payload.get("chart", {}).get("result") or [None])[0]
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
        data = http_get_json(
            "https://query2.finance.yahoo.com/v1/finance/search",
            params={"q": q, "quotesCount": 12, "newsCount": 0},
            timeout=6,
        )
        for item in data.get("quotes", []):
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
        mfs = http_get_json("https://api.mfapi.in/mf/search", params={"q": q}, timeout=6)
        for mf in mfs[:8]:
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
            payload = http_get_json(f"https://api.mfapi.in/mf/{urllib.parse.quote(symbol)}", timeout=10)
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

        payload = http_get_json(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}",
            params={"range": "max", "interval": "1d"},
            timeout=10,
        )
        res_list = payload.get("chart", {}).get("result") or []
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

from flask import Response

@app.route("/icon.svg")
def pwa_icon():
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
      <rect width="512" height="512" rx="110" fill="#0f172a"/>
      <path d="M96 352 L192 256 L264 312 L416 144" fill="none" stroke="#10b981" stroke-width="36" stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="416" cy="144" r="24" fill="#10b981"/>
      <text x="256" y="445" font-family="sans-serif" font-size="64" font-weight="bold" fill="#e2e8f0" text-anchor="middle">FP</text>
    </svg>"""
    return Response(svg, mimetype="image/svg+xml")


@app.route("/manifest.json")
def pwa_manifest():
    manifest = {
        "name": "FinPulse India",
        "short_name": "FinPulse",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#020617",
        "theme_color": "#059669",
        "icons": [
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}
        ],
    }
    return Response(json.dumps(manifest), mimetype="application/manifest+json")


@app.route("/sw.js")
def pwa_sw():
    sw = """self.addEventListener('install', (e) => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(clients.claim()));
self.addEventListener('fetch', (e) => e.respondWith(fetch(e.request)));"""
    return Response(sw, mimetype="application/javascript")
@app.route("/")
def index():
    return HTML_PAGE


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>FinPulse India — Live Market Predictor & Portfolio</title>
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" href="/icon.svg" type="image/svg+xml" />
  <meta name="theme-color" content="#059669" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script>tailwind.config = { darkMode: 'class' }</script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/jspdf@2.5.1/dist/jspdf.umd.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/jspdf-autotable@3.8.2/dist/jspdf.plugin.autotable.min.js"></script>
</head>
<body class="bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100 min-h-screen font-sans transition-colors">
  <div class="max-w-7xl mx-auto px-4 py-5 space-y-5">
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

    <!-- TAB 1: PREDICTOR & TECHNICALS -->
    <div id="view-predictor" class="space-y-6">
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

        <div>
          <div class="text-xs text-slate-500 dark:text-slate-400 mb-2">Historical CAGR (click any pill to load into calculator):</div>
          <div id="cagrPills" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
        </div>

        <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">RSI (14-Day)</div><div id="tRsi" class="font-bold text-sm mt-1">—</div></div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">50-Day MA</div><div id="tSma50" class="font-bold text-sm mt-1 text-sky-500">—</div></div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">200-Day MA</div><div id="tSma200" class="font-bold text-sm mt-1 text-amber-500">—</div></div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">90D Support</div><div id="tSup" class="font-bold text-sm mt-1 text-emerald-500">—</div></div>
          <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">90D Resistance</div><div id="tRes" class="font-bold text-sm mt-1 text-rose-500">—</div></div>
        </div>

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
                <select id="taxType" onchange="calculate()" class="w-full mt-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1.5 text-xs">
                  <option value="equity">Equity LTCG (12.5% > ₹1.25L)</option>
                  <option value="gold">Gold/Silver ETF (12.5%)</option>
                  <option value="debt">Debt / Slab (30%)</option>
                  <option value="none">No Tax / Exempt</option>
                </select>
              </div>
            </div>
          </div>
        </div>

        <div class="lg:col-span-8 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-5">
          <div id="summaryCards" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
          <div id="scenarioRow" class="grid grid-cols-3 gap-3 text-center text-xs"></div>
          <div class="bg-slate-50 dark:bg-slate-950 p-4 rounded-xl border border-slate-200 dark:border-slate-800 h-72">
            <canvas id="projChart"></canvas>
          </div>
        </div>
      </div>

      <div id="compareSection" class="hidden bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-4">
        <div class="flex justify-between items-center">
          <h3 class="font-bold text-indigo-600 dark:text-indigo-400">Side-by-Side Comparison</h3>
          <button onclick="clearCompare()" class="text-xs text-rose-500 hover:underline">Clear All</button>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-xs text-left border-collapse">
            <thead class="text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
              <tr><th class="py-2">Instrument</th><th>Price/NAV</th><th>1Y CAGR</th><th>3Y CAGR</th><th>5Y CAGR</th><th>RSI(14)</th><th>Sharpe</th><th>Projected</th></tr>
            </thead>
            <tbody id="compareBody" class="divide-y divide-slate-200 dark:divide-slate-800"></tbody>
          </table>
        </div>
      </div>

      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-3">
        <div class="flex flex-wrap justify-between items-center gap-2">
          <h3 class="font-bold">Year-by-Year Breakdown</h3>
          <div class="flex gap-2">
            <button onclick="exportCSV()" class="px-3 py-1.5 text-xs bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg font-medium">Export CSV</button>
            <button onclick="exportPDF()" class="px-3 py-1.5 text-xs bg-rose-600 hover:bg-rose-500 text-white rounded-lg font-medium">Export PDF</button>
          </div>
        </div>
        <div class="overflow-x-auto max-h-80 overflow-y-auto">
          <table class="w-full text-xs text-left border-collapse">
            <thead class="text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800 sticky top-0 bg-white dark:bg-slate-900">
              <tr><th class="py-2">Year</th><th>Total Invested</th><th>Est. Gains</th><th>Nominal Value</th><th>Inflation-Adjusted</th></tr>
            </thead>
            <tbody id="tableBody" class="divide-y divide-slate-200 dark:divide-slate-800"></tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- TAB 2: PORTFOLIO TRACKER -->
    <div id="view-portfolio" class="hidden space-y-6">
      <div class="flex flex-wrap justify-between items-center gap-3">
        <div>
          <h2 class="text-xl font-bold">My Portfolio Tracker</h2>
          <p class="text-xs text-slate-500 dark:text-slate-400">Saved privately in your browser • Multi-buy weighted average price • Live P&L</p>
        </div>
        <button onclick="refreshPortfolioPrices()" id="btnRefreshPort" class="px-4 py-2 text-xs bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg font-semibold">↻ Refresh Live Prices</button>
      </div>
      <div id="portSummary" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5">
        <h3 class="text-sm font-bold mb-3">Add Buy Transaction (Adding an existing symbol auto-updates its Average Buy Price)</h3>
        <div class="grid grid-cols-1 sm:grid-cols-6 gap-3 text-xs">
          <select id="pType" class="bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2">
            <option value="stock">Stock / ETF</option>
            <option value="mf">Mutual Fund</option>
          </select>
          <input id="pSymbol" type="text" placeholder="Symbol (e.g. TATAGOLD.NS or 122639)" class="bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
          <input id="pName" type="text" placeholder="Name (optional)" class="bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
          <input id="pQty" type="number" step="any" placeholder="Qty / Units" class="bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
          <input id="pPrice" type="number" step="any" placeholder="Buy Price / NAV (₹)" class="bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-2" />
          <button onclick="addHolding()" class="bg-indigo-600 hover:bg-indigo-500 text-white font-semibold rounded-lg px-4 py-2">+ Add Buy</button>
        </div>
      </div>
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-3">
        <h3 class="font-bold text-emerald-600 dark:text-emerald-400">Stocks & ETFs Holdings</h3>
        <div class="overflow-x-auto">
          <table class="w-full text-xs text-left border-collapse">
            <thead class="text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
              <tr><th class="py-2">Symbol / Name</th><th>Qty</th><th>Avg Buy</th><th>Live Price</th><th>Invested</th><th>Current Val</th><th>P&L</th><th></th></tr>
            </thead>
            <tbody id="portStockBody" class="divide-y divide-slate-200 dark:divide-slate-800"></tbody>
          </table>
        </div>
      </div>
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-3">
        <h3 class="font-bold text-indigo-600 dark:text-indigo-400">Mutual Funds Holdings</h3>
        <div class="overflow-x-auto">
          <table class="w-full text-xs text-left border-collapse">
            <thead class="text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
              <tr><th class="py-2">Scheme Code / Name</th><th>Units</th><th>Avg NAV</th><th>Latest NAV</th><th>Invested</th><th>Current Val</th><th>P&L</th><th></th></tr>
            </thead>
            <tbody id="portMfBody" class="divide-y divide-slate-200 dark:divide-slate-800"></tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- TAB 3: WATCHLIST -->
    <div id="view-watchlist" class="hidden space-y-5">
      <div class="flex flex-wrap justify-between items-center gap-3">
        <div>
          <h2 class="text-xl font-bold">My Watchlist</h2>
          <p class="text-xs text-slate-500 dark:text-slate-400">Track your favorite NSE/BSE stocks, ETFs & Mutual Funds</p>
        </div>
        <button onclick="refreshWatchlistPrices()" id="btnRefreshWl" class="px-4 py-2 text-xs bg-amber-600 hover:bg-amber-500 text-white rounded-lg font-semibold">↻ Refresh Watchlist</button>
      </div>
      <div id="watchlistGrid" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4"></div>
    </div>
  </div>

<script>
let mode = 'sip', currentInst = null, pinned = [], histChart = null, projChart = null, yearlyRows = [];
let portfolio = JSON.parse(localStorage.getItem('finpulse_portfolio') || '[]');
let watchlist = JSON.parse(localStorage.getItem('finpulse_watchlist') || '[]');

const fmtINR = (n) => {
  if (n === null || n === undefined || isNaN(n)) return '—';
  const abs = Math.abs(n), sign = n < 0 ? '-' : '';
  if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2)} Cr`;
  if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
  return `${sign}₹${Math.round(abs).toLocaleString('en-IN')}`;
};

function toggleTheme() { document.documentElement.classList.toggle('dark'); }

function switchTab(tab) {
  ['predictor', 'portfolio', 'watchlist'].forEach(t => {
    document.getElementById(`view-${t}`).classList.toggle('hidden', t !== tab);
    document.getElementById(`tab-${t}`).className = t === tab
      ? 'nav-tab px-3.5 py-2 text-xs font-semibold rounded-lg bg-emerald-600 text-white'
      : 'nav-tab px-3.5 py-2 text-xs font-semibold rounded-lg bg-slate-200 dark:bg-slate-800';
  });
  if (tab === 'portfolio') renderPortfolio();
  if (tab === 'watchlist') renderWatchlist();
}

let timer;
document.getElementById('searchInput').addEventListener('input', (e) => {
  clearTimeout(timer);
  const q = e.target.value.trim(), dd = document.getElementById('searchDropdown');
  if (q.length < 2) { dd.classList.add('hidden'); return; }
  timer = setTimeout(async () => {
    dd.innerHTML = '<div class="p-3 text-xs text-slate-400">Searching live NSE/BSE & MFapi...</div>';
    dd.classList.remove('hidden');
    const res = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
    const items = await res.json();
    if (!items.length) { dd.innerHTML = '<div class="p-3 text-xs text-slate-400">No matches found.</div>'; return; }
    dd.innerHTML = items.map(it => `
      <div onclick="loadInstrument('${it.type}','${it.symbol}')" class="px-4 py-2.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer border-b border-slate-200 dark:border-slate-800/60 flex justify-between items-center">
        <div><div class="text-sm font-medium">${it.name}</div><div class="text-xs text-slate-500 dark:text-slate-400">${it.sub}</div></div>
        <span class="text-xs font-mono text-emerald-600 dark:text-emerald-400">${it.symbol}</span>
      </div>`).join('');
  }, 350);
});

async function loadInstrument(type, symbol) {
  switchTab('predictor');
  document.getElementById('searchDropdown').classList.add('hidden');
  document.getElementById('instCard').classList.remove('hidden');
  document.getElementById('instName').textContent = `Loading live data for ${symbol}...`;

  const res = await fetch(`/api/instrument?type=${type}&symbol=${encodeURIComponent(symbol)}`);
  const d = await res.json();
  if (d.error) { document.getElementById('instName').textContent = `Error: ${d.error}`; return; }
  currentInst = d;

  document.getElementById('instBadge').textContent = d.type === 'mf' ? 'MUTUAL FUND' : 'NSE / BSE';
  document.getElementById('instSymbol').textContent = d.symbol;
  document.getElementById('instName').textContent = d.name;
  document.getElementById('instMeta').textContent = `${d.category} • ${d.fundHouse}`;
  document.getElementById('instPrice').textContent = `₹${d.price.toLocaleString('en-IN')}`;
  document.getElementById('instAsOf').textContent = `${d.priceLabel} as of ${d.asOf}`;

  const t = d.tech || {};
  let rsiTxt = 'N/A';
  if (t.rsi14 !== null && t.rsi14 !== undefined) {
    const tag = t.rsi14 >= 70 ? '<span class="text-rose-500">(Overbought)</span>' : t.rsi14 <= 30 ? '<span class="text-emerald-500">(Oversold)</span>' : '<span class="text-slate-400">(Neutral)</span>';
    rsiTxt = `${t.rsi14} ${tag}`;
  }
  document.getElementById('tRsi').innerHTML = rsiTxt;
  document.getElementById('tSma50').textContent = t.sma50 ? `₹${t.sma50}` : 'N/A';
  document.getElementById('tSma200').textContent = t.sma200 ? `₹${t.sma200}` : 'N/A';
  document.getElementById('tSup').textContent = t.support ? `₹${t.support}` : 'N/A';
  document.getElementById('tRes').textContent = t.resistance ? `₹${t.resistance}` : 'N/A';

  document.getElementById('m52w').textContent = `₹${d.low52} — ₹${d.high52}`;
  document.getElementById('mVol').textContent = d.volatility ? `${d.volatility}%` : 'N/A';
  document.getElementById('mSharpe').textContent = d.sharpe ?? 'N/A';
  document.getElementById('mDd').textContent = d.maxDrawdown ? `${d.maxDrawdown}%` : 'N/A';

  const pills = [['1Y CAGR', d.cagr1y], ['3Y CAGR', d.cagr3y], ['5Y CAGR', d.cagr5y], ['Max CAGR', d.cagrMax]];
  document.getElementById('cagrPills').innerHTML = pills.map(([lbl, val]) => `
    <button ${val !== null ? `onclick="applyRate(${val})"` : 'disabled'}
      class="bg-slate-50 dark:bg-slate-950 hover:border-emerald-500 border border-slate-200 dark:border-slate-800 rounded-xl p-2.5 text-left transition">
      <div class="text-xs text-slate-500 dark:text-slate-400">${lbl}</div>
      <div class="text-base font-bold ${val >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}">${val !== null ? val + '%' : 'N/A'}</div>
    </button>`).join('');

  const best = d.cagr5y ?? d.cagr3y ?? d.cagrMax ?? d.cagr1y;
  if (best && best > 0) applyRate(Math.min(35, Math.max(1, best)));

  if (histChart) histChart.destroy();
  histChart = new Chart(document.getElementById('histChart'), {
    type: 'line',
    data: {
      labels: d.chartLabels,
      datasets: [
        { label: 'Price / NAV', data: d.chartValues, borderColor: '#10b981', backgroundColor: 'rgba(16,185,129,0.08)', fill: true, pointRadius: 0, tension: 0.2 },
        { label: '50-DMA', data: d.chartSma50, borderColor: '#0ea5e9', borderWidth: 1.5, pointRadius: 0, tension: 0.2 },
        { label: '200-DMA', data: d.chartSma200, borderColor: '#f59e0b', borderWidth: 1.5, pointRadius: 0, tension: 0.2 }
      ]
    },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { color: '#94a3b8', boxWidth: 10, font: { size: 10 } } } }, scales: { x: { ticks: { color: '#94a3b8', maxTicksLimit: 6 } }, y: { ticks: { color: '#94a3b8' } } } }
  });
}

function applyRate(r) { document.getElementById('rate').value = Math.min(35, Math.max(1, r)); calculate(); }

function setMode(m) {
  mode = m;
  document.querySelectorAll('.mode-btn').forEach(b => b.className = 'mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-200 dark:bg-slate-800');
  document.getElementById(`btn-${m}`).className = 'mode-btn px-3 py-1.5 text-xs rounded-lg bg-emerald-600 text-white font-semibold';
  document.getElementById('stepupWrap').classList.toggle('hidden', m !== 'stepup');
  document.getElementById('swpWrap').classList.toggle('hidden', m !== 'swp');
  const labels = { sip: 'Monthly SIP Amount (₹)', stepup: 'Starting Monthly SIP (₹)', lumpsum: 'Lumpsum Investment (₹)', swp: 'Initial Corpus (₹)', goal: 'Target Goal Corpus (₹)' };
  document.getElementById('amtLabel').textContent = labels[m];
  calculate();
}

function simulate(rPct, yrs) {
  const amt = parseFloat(document.getElementById('amount').value) || 0;
  const stepPct = (parseFloat(document.getElementById('stepupPct').value) || 0) / 100;
  const swpW = parseFloat(document.getElementById('swpWithdraw').value) || 0;
  const inf = (parseFloat(document.getElementById('inflation').value) || 0) / 100;
  const mr = Math.pow(1 + rPct / 100, 1 / 12) - 1;

  let rows = [], invested = 0, bal = 0;
  if (mode === 'goal') {
    const n = yrs * 12;
    const reqSip = mr > 0 ? amt / (((Math.pow(1 + mr, n) - 1) / mr) * (1 + mr)) : amt / n;
    const reqLump = amt / Math.pow(1 + rPct / 100, yrs);
    for (let y = 1; y <= yrs; y++) {
      for (let m = 0; m < 12; m++) { invested += reqSip; bal = (bal + reqSip) * (1 + mr); }
      rows.push({ year: y, invested, value: bal, real: bal / Math.pow(1 + inf, y) });
    }
    return { rows, invested, final: bal, reqSip, reqLump };
  }
  if (mode === 'lumpsum') {
    invested = amt; bal = amt;
    for (let y = 1; y <= yrs; y++) { bal *= (1 + rPct / 100); rows.push({ year: y, invested, value: bal, real: bal / Math.pow(1 + inf, y) }); }
    return { rows, invested, final: bal };
  }
  if (mode === 'swp') {
    invested = amt; bal = amt; let withdrawn = 0;
    for (let y = 1; y <= yrs; y++) {
      for (let m = 0; m < 12; m++) { bal = bal * (1 + mr) - swpW; if (bal < 0) bal = 0; else withdrawn += swpW; }
      rows.push({ year: y, invested: withdrawn, value: bal, real: bal / Math.pow(1 + inf, y) });
    }
    return { rows, invested: withdrawn, final: bal };
  }
  let curSip = amt;
  for (let y = 1; y <= yrs; y++) {
    for (let m = 0; m < 12; m++) { invested += curSip; bal = (bal + curSip) * (1 + mr); }
    rows.push({ year: y, invested, value: bal, real: bal / Math.pow(1 + inf, y) });
    if (mode === 'stepup') curSip *= (1 + stepPct);
  }
  return { rows, invested, final: bal };
}

function calcTax(gain, yrs) {
  if (gain <= 0) return 0;
  const t = document.getElementById('taxType').value;
  if (t === 'none') return 0;
  if (t === 'equity') return yrs >= 1 ? Math.max(0, gain - 125000) * 0.125 : gain * 0.20;
  if (t === 'gold') return yrs >= 1 ? gain * 0.125 : gain * 0.30;
  return gain * 0.30;
}

function calculate() {
  const r = parseFloat(document.getElementById('rate').value);
  const yrs = parseInt(document.getElementById('years').value);
  document.getElementById('rateVal').textContent = `${r.toFixed(1)}%`;
  document.getElementById('yearsVal').textContent = `${yrs} Yrs`;

  const base = simulate(r, yrs), cons = simulate(Math.max(1, r - 3), yrs), opt = simulate(r + 3, yrs);
  yearlyRows = base.rows;

  const gain = mode === 'swp' ? (base.final + base.invested - (parseFloat(document.getElementById('amount').value) || 0)) : (base.final - base.invested);
  const tax = calcTax(gain, yrs), postTax = base.final - tax, realFinal = base.rows[base.rows.length - 1]?.real || 0;

  const cards = mode === 'goal'
    ? [['Req. Monthly SIP', fmtINR(base.reqSip), 'text-emerald-600 dark:text-emerald-400'], ['Or Req. Lumpsum', fmtINR(base.reqLump), 'text-indigo-500'], ['Total Invested', fmtINR(base.invested), ''], ['Real Value Today', fmtINR(realFinal), 'text-amber-500']]
    : [[mode === 'swp' ? 'Total Withdrawn' : 'Total Invested', fmtINR(base.invested), ''], ['Projected Value', fmtINR(base.final), 'text-emerald-600 dark:text-emerald-400'], ['Post-Tax Value', fmtINR(postTax), 'text-indigo-500'], ['Inflation-Adjusted', fmtINR(realFinal), 'text-amber-500']];

  document.getElementById('summaryCards').innerHTML = cards.map(([l, v, c]) => `
    <div class="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-xs text-slate-500 dark:text-slate-400">${l}</div><div class="text-lg font-bold mt-1 ${c}">${v}</div></div>`).join('');

  document.getElementById('scenarioRow').innerHTML = `
    <div class="bg-slate-50 dark:bg-slate-950 p-2.5 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">Conservative (${Math.max(1, r-3).toFixed(1)}%)</div><div class="font-bold text-rose-500 mt-0.5">${fmtINR(cons.final)}</div></div>
    <div class="bg-slate-50 dark:bg-slate-950 p-2.5 rounded-xl border border-emerald-500/50"><div class="text-slate-500 dark:text-slate-400">Base (${r.toFixed(1)}%)</div><div class="font-bold text-emerald-600 dark:text-emerald-400 mt-0.5">${fmtINR(base.final)}</div></div>
    <div class="bg-slate-50 dark:bg-slate-950 p-2.5 rounded-xl border border-slate-200 dark:border-slate-800"><div class="text-slate-500 dark:text-slate-400">Optimistic (${(r+3).toFixed(1)}%)</div><div class="font-bold text-sky-500 mt-0.5">${fmtINR(opt.final)}</div></div>`;

  if (projChart) projChart.destroy();
  projChart = new Chart(document.getElementById('projChart'), {
    type: 'line',
    data: {
      labels: base.rows.map(x => `Yr ${x.year}`),
      datasets: [
        { label: 'Projected Value', data: base.rows.map(x => Math.round(x.value)), borderColor: '#10b981', backgroundColor: 'rgba(16,185,129,0.12)', fill: true, tension: 0.25 },
        { label: 'Total Invested', data: base.rows.map(x => Math.round(x.invested)), borderColor: '#6366f1', borderDash: [5, 5], tension: 0.25 },
        { label: 'Real Value (Post-Inflation)', data: base.rows.map(x => Math.round(x.real)), borderColor: '#f59e0b', tension: 0.25 }
      ]
    },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { color: '#94a3b8' } } }, scales: { x: { ticks: { color: '#94a3b8' } }, y: { ticks: { color: '#94a3b8', callback: v => fmtINR(v) } } } }
  });

  document.getElementById('tableBody').innerHTML = base.rows.map(x => `
    <tr><td class="py-2">Year ${x.year}</td><td>${fmtINR(x.invested)}</td><td class="text-emerald-600 dark:text-emerald-400">${fmtINR(x.value - x.invested)}</td><td class="font-semibold">${fmtINR(x.value)}</td><td class="text-amber-500">${fmtINR(x.real)}</td></tr>`).join('');

  renderCompare();
}

function pinCurrent() {
  if (!currentInst || pinned.some(p => p.symbol === currentInst.symbol)) return;
  if (pinned.length >= 3) pinned.shift();
  pinned.push(currentInst);
  renderCompare();
}
function clearCompare() { pinned = []; renderCompare(); }
function renderCompare() {
  const sec = document.getElementById('compareSection');
  if (!pinned.length) { sec.classList.add('hidden'); return; }
  sec.classList.remove('hidden');
  const yrs = parseInt(document.getElementById('years').value);
  document.getElementById('compareBody').innerHTML = pinned.map(p => {
    const r = p.cagr5y ?? p.cagr3y ?? p.cagrMax ?? p.cagr1y ?? 12;
    const sim = simulate(r, yrs);
    return `<tr><td class="py-2 font-medium">${p.name}</td><td>₹${p.price}</td><td>${p.cagr1y ?? '—'}%</td><td>${p.cagr3y ?? '—'}%</td><td>${p.cagr5y ?? '—'}%</td><td>${p.tech?.rsi14 ?? '—'}</td><td>${p.sharpe ?? '—'}</td><td class="text-emerald-600 dark:text-emerald-400 font-semibold">${fmtINR(sim.final)}</td></tr>`;
  }).join('');
}

function exportCSV() {
  const csv = ['Year,Total Invested,Est Gains,Nominal Value,Inflation Adjusted']
    .concat(yearlyRows.map(x => `${x.year},${Math.round(x.invested)},${Math.round(x.value - x.invested)},${Math.round(x.value)},${Math.round(x.real)}`)).join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
  a.download = 'finpulse_projection.csv';
  a.click();
}

function exportPDF() {
  const { jsPDF } = window.jspdf;
  const doc = new jsPDF();
  const title = currentInst ? `${currentInst.name} (${currentInst.symbol})` : 'FinPulse India Investment Projection';
  doc.setFontSize(15);
  doc.text('FinPulse India — Investment Report', 14, 18);
  doc.setFontSize(10);
  doc.text(`Instrument: ${title}`, 14, 26);
  doc.text(`Mode: ${mode.toUpperCase()} | CAGR: ${document.getElementById('rate').value}% | Horizon: ${document.getElementById('years').value} Years | Inflation: ${document.getElementById('inflation').value}%`, 14, 32);

  doc.autoTable({
    startY: 38,
    head: [['Year', 'Total Invested', 'Est. Gains', 'Nominal Value', 'Inflation-Adjusted']],
    body: yearlyRows.map(x => [`Year ${x.year}`, fmtINR(x.invested), fmtINR(x.value - x.invested), fmtINR(x.value), fmtINR(x.real)]),
    theme: 'grid',
    headStyles: { fillColor: [16, 185, 129] }
  });
  doc.save('finpulse_report.pdf');
}

function savePortfolio() { localStorage.setItem('finpulse_portfolio', JSON.stringify(portfolio)); }

function prefillPortfolio() {
  if (!currentInst) return;
  document.getElementById('pType').value = currentInst.type;
  document.getElementById('pSymbol').value = currentInst.symbol;
  document.getElementById('pName').value = currentInst.name;
  document.getElementById('pPrice').value = currentInst.price;
  switchTab('portfolio');
}

function addHolding() {
  const type = document.getElementById('pType').value;
  let symbol = document.getElementById('pSymbol').value.trim().toUpperCase();
  const name = document.getElementById('pName').value.trim() || symbol;
  const qty = parseFloat(document.getElementById('pQty').value);
  const price = parseFloat(document.getElementById('pPrice').value);
  if (!symbol || !qty || !price || qty <= 0 || price <= 0) { alert('Please enter valid Symbol, Qty, and Buy Price.'); return; }
  if (type === 'stock' && !symbol.includes('.') && !symbol.startsWith('^')) symbol += '.NS';

  const existing = portfolio.find(h => h.symbol === symbol && h.type === type);
  if (existing) {
    const totalCost = (existing.qty * existing.avgPrice) + (qty * price);
    existing.qty = +(existing.qty + qty).toFixed(4);
    existing.avgPrice = +(totalCost / existing.qty).toFixed(2);
    if (name !== symbol) existing.name = name;
  } else {
    portfolio.push({ type, symbol, name, qty, avgPrice: price, livePrice: price });
  }
  savePortfolio();
  ['pSymbol', 'pName', 'pQty', 'pPrice'].forEach(id => document.getElementById(id).value = '');
  renderPortfolio();
  refreshPortfolioPrices();
}

function deleteHolding(idx) { portfolio.splice(idx, 1); savePortfolio(); renderPortfolio(); }

async function refreshPortfolioPrices() {
  if (!portfolio.length) return;
  const btn = document.getElementById('btnRefreshPort');
  btn.textContent = 'Refreshing...';
  try {
    const res = await fetch('/api/prices', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(portfolio.map(h => ({ type: h.type, symbol: h.symbol })))
    });
    const prices = await res.json();
    portfolio.forEach(h => { if (prices[h.symbol]) h.livePrice = prices[h.symbol]; });
    savePortfolio();
    renderPortfolio();
  } finally { btn.textContent = '↻ Refresh Live Prices'; }
}

function renderPortfolio() {
  let totInv = 0, totCur = 0;
  const stockRows = [], mfRows = [];
  portfolio.forEach((h, idx) => {
    const inv = h.qty * h.avgPrice, cur = h.qty * (h.livePrice || h.avgPrice), pnl = cur - inv, pnlPct = inv > 0 ? (pnl / inv) * 100 : 0;
    totInv += inv; totCur += cur;
    const row = `<tr>
      <td class="py-2"><div class="font-semibold">${h.symbol}</div><div class="text-slate-500 text-[11px]">${h.name}</div></td>
      <td>${h.qty}</td><td>₹${h.avgPrice}</td><td class="font-semibold">₹${h.livePrice || h.avgPrice}</td>
      <td>${fmtINR(inv)}</td><td>${fmtINR(cur)}</td>
      <td class="${pnl >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'} font-semibold">${fmtINR(pnl)} (${pnlPct.toFixed(1)}%)</td>
      <td><button onclick="deleteHolding(${idx})" class="text-rose-500 hover:underline">✕</button></td>
    </tr>`;
    if (h.type === 'mf') mfRows.push(row); else stockRows.push(row);
  });

  const totPnl = totCur - totInv, totPct = totInv > 0 ? (totPnl / totInv) * 100 : 0;
  document.getElementById('portSummary').innerHTML = [
    ['Total Invested', fmtINR(totInv), ''],
    ['Current Value', fmtINR(totCur), 'text-emerald-600 dark:text-emerald-400'],
    ['Total P&L', fmtINR(totPnl), totPnl >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'],
    ['Overall Return', `${totPct.toFixed(2)}%`, totPnl >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500']
  ].map(([l, v, c]) => `<div class="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-slate-200 dark:border-slate-800"><div class="text-xs text-slate-500 dark:text-slate-400">${l}</div><div class="text-xl font-bold mt-1 ${c}">${v}</div></div>`).join('');

  document.getElementById('portStockBody').innerHTML = stockRows.join('') || '<tr><td colspan="8" class="py-4 text-center text-slate-400">No stocks or ETFs added yet.</td></tr>';
  document.getElementById('portMfBody').innerHTML = mfRows.join('') || '<tr><td colspan="8" class="py-4 text-center text-slate-400">No mutual funds added yet.</td></tr>';
}

function saveWatchlist() {
  localStorage.setItem('finpulse_watchlist', JSON.stringify(watchlist));
  document.getElementById('wlCount').textContent = watchlist.length;
}

function addToWatchlist() {
  if (!currentInst) return;
  if (watchlist.some(w => w.symbol === currentInst.symbol)) { alert('Already in Watchlist!'); return; }
  watchlist.push({ type: currentInst.type, symbol: currentInst.symbol, name: currentInst.name, price: currentInst.price, cagr1y: currentInst.cagr1y, rsi: currentInst.tech?.rsi14 ?? null });
  saveWatchlist();
  alert(`${currentInst.symbol} added to Watchlist!`);
}

function removeWatchlist(idx) { watchlist.splice(idx, 1); saveWatchlist(); renderWatchlist(); }

async function refreshWatchlistPrices() {
  if (!watchlist.length) return;
  const btn = document.getElementById('btnRefreshWl');
  btn.textContent = 'Refreshing...';
  try {
    const res = await fetch('/api/prices', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(watchlist.map(w => ({ type: w.type, symbol: w.symbol })))
    });
    const prices = await res.json();
    watchlist.forEach(w => { if (prices[w.symbol]) w.price = prices[w.symbol]; });
    saveWatchlist();
    renderWatchlist();
  } finally { btn.textContent = '↻ Refresh Watchlist'; }
}

function renderWatchlist() {
  const grid = document.getElementById('watchlistGrid');
  if (!watchlist.length) {
    grid.innerHTML = '<div class="col-span-full text-center py-10 text-sm text-slate-400 bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800">Your watchlist is empty. Search any stock, ETF, or Mutual Fund and click "★ Watchlist".</div>';
    return;
  }
  grid.innerHTML = watchlist.map((w, idx) => `
    <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 flex flex-col justify-between gap-3">
      <div class="flex justify-between items-start">
        <div>
          <span class="text-[10px] font-semibold px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-700 dark:text-emerald-300">${w.type === 'mf' ? 'MF' : 'STOCK'}</span>
          <div class="font-bold text-sm mt-1">${w.name}</div>
          <div class="text-xs text-slate-500 font-mono">${w.symbol}</div>
        </div>
        <div class="text-right">
          <div class="text-lg font-bold text-emerald-600 dark:text-emerald-400">₹${w.price}</div>
          <div class="text-[11px] text-slate-400">1Y: ${w.cagr1y ?? '—'}%</div>
        </div>
      </div>
      <div class="flex justify-between items-center pt-2 border-t border-slate-200 dark:border-slate-800 text-xs">
        <button onclick="loadInstrument('${w.type}','${w.symbol}')" class="text-indigo-500 font-semibold hover:underline">Analyze & Predict →</button>
        <button onclick="removeWatchlist(${idx})" class="text-rose-500 hover:underline">Remove</button>
      </div>
    </div>`).join('');
}

document.getElementById('wlCount').textContent = watchlist.length;
calculate();
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}
</script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(debug=False, port=5000)
