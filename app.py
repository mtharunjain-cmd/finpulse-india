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
    """points: sorted list of (datetime, price) tuples."""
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
    """Pure Python annualized volatility, Sharpe ratio, and max drawdown."""
    if len(points) < 30:
        return None, None, None

    prices = [v for _, v in points]
    rets = []
    for i in range(1, len(prices)):
        if prices[i - 1] > 0:
            rets.append((prices[i] - prices[i - 1]) / prices[i - 1])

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


def downsample_chart(points, max_points=80):
    if not points:
        return [], []
    step = max(1, len(points) // max_points)
    sub = points[::step]
    if sub[-1][0] != points[-1][0]:
        sub.append(points[-1])
    labels = [d.strftime("%b %Y") for d, _ in sub]
    values = [round(v, 2) for _, v in sub]
    return labels, values


@app.route("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])

    results = []

    # 1. Search NSE/BSE Stocks, ETFs & Indices via Yahoo Finance Search API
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

    # Direct NSE ticker fallback
    if not any(r["type"] == "stock" for r in results) and " " not in q:
        candidate = q.upper() if q.upper().endswith((".NS", ".BO")) else f"{q.upper()}.NS"
        results.append({
            "type": "stock",
            "symbol": candidate,
            "name": f"Try direct NSE ticker: {candidate}",
            "sub": "Direct Lookup • NSE",
        })

    # 2. Search Indian Mutual Funds via MFapi.in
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
            labels, values = downsample_chart(points)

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
                "pe": None,
                "marketCap": None,
                "divYield": None,
                "volatility": vol,
                "sharpe": sharpe,
                "maxDrawdown": max_dd,
                "chartLabels": labels,
                "chartValues": values,
            })

        # Stock / ETF / Index via Yahoo Finance v8 Chart API
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={"range": "max", "interval": "1d"},
            headers=HEADERS,
            timeout=10,
        )
        if not r.ok:
            return jsonify({"error": f"No market data found for {symbol}"}), 404

        chart = r.json().get("chart", {})
        res_list = chart.get("result") or []
        if not res_list:
            return jsonify({"error": f"No market data found for {symbol}"}), 404

        res0 = res_list[0]
        meta = res0.get("meta", {})
        timestamps = res0.get("timestamp") or []
        closes = (res0.get("indicators", {}).get("quote") or [{}])[0].get("close") or []

        points = []
        for ts, c in zip(timestamps, closes):
            if c is not None and c > 0:
                points.append((datetime.fromtimestamp(ts), float(c)))

        if not points:
            return jsonify({"error": f"No price history for {symbol}"}), 404

        cutoff_1y = points[-1][0] - timedelta(days=365)
        last_1y = [v for d, v in points if d >= cutoff_1y] or [points[-1][1]]
        vol, sharpe, max_dd = calc_risk_metrics(points)
        labels, values = downsample_chart(points)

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
            "pe": None,
            "marketCap": None,
            "divYield": None,
            "volatility": vol,
            "sharpe": sharpe,
            "maxDrawdown": max_dd,
            "chartLabels": labels,
            "chartValues": values,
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
  <title>FinPulse India — Live Market Predictor</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen font-sans">
  <div class="max-w-7xl mx-auto px-4 py-6 space-y-6">
    <!-- Header -->
    <div class="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-2xl font-bold text-emerald-400">FinPulse India <span class="text-xs bg-emerald-500/20 text-emerald-300 px-2 py-0.5 rounded ml-2">LIVE FEED</span></h1>
        <p class="text-sm text-slate-400">Real NSE/BSE Stocks, ETFs & Indian Mutual Funds • SIP, Step-Up, Lumpsum, SWP & Goal Planner</p>
      </div>
      <div class="flex gap-2 flex-wrap">
        <button onclick="loadInstrument('stock','RELIANCE.NS')" class="px-3 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 rounded-lg">RELIANCE.NS</button>
        <button onclick="loadInstrument('stock','TATAGOLD.NS')" class="px-3 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 rounded-lg">TATAGOLD.NS</button>
        <button onclick="loadInstrument('stock','TATSILV.NS')" class="px-3 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 rounded-lg">TATSILV.NS</button>
        <button onclick="loadInstrument('stock','^NSEI')" class="px-3 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 rounded-lg">NIFTY 50</button>
        <button onclick="loadInstrument('mf','122639')" class="px-3 py-1.5 text-xs bg-slate-800 hover:bg-slate-700 rounded-lg">Parag Parikh Flexi Cap</button>
      </div>
    </div>

    <!-- Search Bar -->
    <div class="relative">
      <input id="searchInput" type="text" placeholder="Search NSE/BSE stock, ETF, index, or Indian Mutual Fund (e.g., HDFCBANK, TATAGOLD, Motilal Oswal Flexi)..."
        class="w-full bg-slate-900 border border-slate-700 focus:border-emerald-500 rounded-xl px-4 py-3 text-sm outline-none" />
      <div id="searchDropdown" class="hidden absolute z-30 w-full mt-1 bg-slate-900 border border-slate-700 rounded-xl shadow-2xl max-h-80 overflow-y-auto"></div>
    </div>

    <!-- Instrument Details Card -->
    <div id="instCard" class="hidden bg-slate-900 border border-slate-800 rounded-2xl p-5 space-y-5">
      <div class="flex flex-wrap justify-between items-start gap-4">
        <div>
          <div class="flex items-center gap-2">
            <span id="instBadge" class="text-xs font-semibold px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-300">STOCK</span>
            <span id="instSymbol" class="text-xs text-slate-400"></span>
          </div>
          <h2 id="instName" class="text-xl font-bold mt-1"></h2>
          <p id="instMeta" class="text-xs text-slate-400"></p>
        </div>
        <div class="text-right">
          <div id="instPrice" class="text-2xl font-bold text-emerald-400"></div>
          <div id="instAsOf" class="text-xs text-slate-400"></div>
          <button onclick="pinCurrent()" class="mt-2 px-3 py-1 text-xs bg-indigo-600 hover:bg-indigo-500 rounded-lg font-medium">+ Pin to Compare</button>
        </div>
      </div>

      <!-- Clickable CAGR Pills -->
      <div>
        <div class="text-xs text-slate-400 mb-2">Historical CAGR (click any pill to load into calculator):</div>
        <div id="cagrPills" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
      </div>

      <!-- Metrics + Mini Chart -->
      <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div class="grid grid-cols-2 gap-3 text-xs">
          <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-slate-400">52W Low / High</div><div id="m52w" class="font-semibold mt-1"></div></div>
          <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-slate-400">P/E Ratio</div><div id="mPe" class="font-semibold mt-1"></div></div>
          <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-slate-400">Market Cap</div><div id="mCap" class="font-semibold mt-1"></div></div>
          <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-slate-400">Dividend Yield</div><div id="mDiv" class="font-semibold mt-1"></div></div>
          <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-slate-400">Volatility (Std Dev)</div><div id="mVol" class="font-semibold mt-1"></div></div>
          <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-slate-400">Sharpe / Max DD</div><div id="mRisk" class="font-semibold mt-1"></div></div>
        </div>
        <div class="lg:col-span-2 bg-slate-950 p-3 rounded-xl border border-slate-800 h-52">
          <canvas id="histChart"></canvas>
        </div>
      </div>
    </div>

    <!-- Calculator Section -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
      <!-- Controls -->
      <div class="lg:col-span-4 bg-slate-900 border border-slate-800 rounded-2xl p-5 space-y-4">
        <div class="flex flex-wrap gap-1.5">
          <button onclick="setMode('sip')" id="btn-sip" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-emerald-600 font-semibold">SIP</button>
          <button onclick="setMode('stepup')" id="btn-stepup" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-800">Step-Up SIP</button>
          <button onclick="setMode('lumpsum')" id="btn-lumpsum" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-800">Lumpsum</button>
          <button onclick="setMode('swp')" id="btn-swp" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-800">SWP</button>
          <button onclick="setMode('goal')" id="btn-goal" class="mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-800">Goal</button>
        </div>

        <div class="space-y-3 text-sm">
          <div>
            <label id="amtLabel" class="text-xs text-slate-400">Monthly SIP Amount (₹)</label>
            <input id="amount" type="number" value="10000" oninput="calculate()" class="w-full mt-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2" />
          </div>
          <div id="stepupWrap" class="hidden">
            <label class="text-xs text-slate-400">Annual Step-Up (%)</label>
            <input id="stepupPct" type="number" value="10" oninput="calculate()" class="w-full mt-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2" />
          </div>
          <div id="swpWrap" class="hidden">
            <label class="text-xs text-slate-400">Monthly Withdrawal (₹)</label>
            <input id="swpWithdraw" type="number" value="15000" oninput="calculate()" class="w-full mt-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2" />
          </div>
          <div>
            <label class="text-xs text-slate-400 flex justify-between"><span>Expected Return (CAGR %)</span><span id="rateVal" class="text-emerald-400 font-semibold">12%</span></label>
            <input id="rate" type="range" min="1" max="35" step="0.1" value="12" oninput="calculate()" class="w-full accent-emerald-500" />
          </div>
          <div>
            <label class="text-xs text-slate-400 flex justify-between"><span>Time Horizon (Years)</span><span id="yearsVal" class="text-emerald-400 font-semibold">10 Yrs</span></label>
            <input id="years" type="range" min="1" max="40" value="10" oninput="calculate()" class="w-full accent-emerald-500" />
          </div>
          <div class="grid grid-cols-2 gap-3 pt-2 border-t border-slate-800">
            <div>
              <label class="text-xs text-slate-400">Inflation (%)</label>
              <input id="inflation" type="number" value="6" step="0.5" oninput="calculate()" class="w-full mt-1 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs" />
            </div>
            <div>
              <label class="text-xs text-slate-400">Tax Rule (FY 26-27)</label>
              <select id="taxType" onchange="calculate()" class="w-full mt-1 bg-slate-950 border border-slate-700 rounded-lg px-2 py-1.5 text-xs">
                <option value="equity">Equity LTCG (12.5% > ₹1.25L)</option>
                <option value="gold">Gold/Silver ETF (12.5%)</option>
                <option value="debt">Debt / Slab (30%)</option>
                <option value="none">No Tax / Exempt</option>
              </select>
            </div>
          </div>
        </div>
      </div>

      <!-- Output & Growth Chart -->
      <div class="lg:col-span-8 bg-slate-900 border border-slate-800 rounded-2xl p-5 space-y-5">
        <div id="summaryCards" class="grid grid-cols-2 sm:grid-cols-4 gap-3"></div>
        <div id="scenarioRow" class="grid grid-cols-3 gap-3 text-center text-xs"></div>
        <div class="bg-slate-950 p-4 rounded-xl border border-slate-800 h-72">
          <canvas id="projChart"></canvas>
        </div>
      </div>
    </div>

    <!-- Side-by-Side Comparison -->
    <div id="compareSection" class="hidden bg-slate-900 border border-slate-800 rounded-2xl p-5 space-y-4">
      <div class="flex justify-between items-center">
        <h3 class="font-bold text-indigo-400">Side-by-Side Comparison (Pinned Instruments)</h3>
        <button onclick="clearCompare()" class="text-xs text-rose-400 hover:underline">Clear All</button>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs text-left border-collapse">
          <thead class="text-slate-400 border-b border-slate-800">
            <tr><th class="py-2">Instrument</th><th>Price/NAV</th><th>1Y CAGR</th><th>3Y CAGR</th><th>5Y CAGR</th><th>Volatility</th><th>Sharpe</th><th>Projected Value</th></tr>
          </thead>
          <tbody id="compareBody" class="divide-y divide-slate-800"></tbody>
        </table>
      </div>
    </div>

    <!-- Year-by-Year Breakdown + CSV Export -->
    <div class="bg-slate-900 border border-slate-800 rounded-2xl p-5 space-y-3">
      <div class="flex justify-between items-center">
        <h3 class="font-bold text-slate-200">Year-by-Year Breakdown</h3>
        <button onclick="exportCSV()" class="px-3 py-1.5 text-xs bg-emerald-600 hover:bg-emerald-500 rounded-lg font-medium">Export CSV</button>
      </div>
      <div class="overflow-x-auto max-h-80 overflow-y-auto">
        <table class="w-full text-xs text-left border-collapse">
          <thead class="text-slate-400 border-b border-slate-800 sticky top-0 bg-slate-900">
            <tr><th class="py-2">Year</th><th>Total Invested</th><th>Est. Gains</th><th>Nominal Value</th><th>Inflation-Adjusted</th></tr>
          </thead>
          <tbody id="tableBody" class="divide-y divide-slate-800"></tbody>
        </table>
      </div>
    </div>
  </div>

<script>
let mode = 'sip';
let currentInst = null;
let pinned = [];
let histChart = null;
let projChart = null;
let yearlyRows = [];

const fmtINR = (n) => {
  if (n === null || n === undefined || isNaN(n)) return '—';
  const abs = Math.abs(n);
  const sign = n < 0 ? '-' : '';
  if (abs >= 1e7) return `${sign}₹${(abs / 1e7).toFixed(2)} Cr`;
  if (abs >= 1e5) return `${sign}₹${(abs / 1e5).toFixed(2)} L`;
  return `${sign}₹${Math.round(abs).toLocaleString('en-IN')}`;
};

let timer;
document.getElementById('searchInput').addEventListener('input', (e) => {
  clearTimeout(timer);
  const q = e.target.value.trim();
  const dd = document.getElementById('searchDropdown');
  if (q.length < 2) { dd.classList.add('hidden'); return; }
  timer = setTimeout(async () => {
    dd.innerHTML = '<div class="p-3 text-xs text-slate-400">Searching live NSE/BSE & MFapi...</div>';
    dd.classList.remove('hidden');
    const res = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
    const items = await res.json();
    if (!items.length) { dd.innerHTML = '<div class="p-3 text-xs text-slate-400">No matches found.</div>'; return; }
    dd.innerHTML = items.map(it => `
      <div onclick="loadInstrument('${it.type}','${it.symbol}')" class="px-4 py-2.5 hover:bg-slate-800 cursor-pointer border-b border-slate-800/60 flex justify-between items-center">
        <div><div class="text-sm font-medium">${it.name}</div><div class="text-xs text-slate-400">${it.sub}</div></div>
        <span class="text-xs font-mono text-emerald-400">${it.symbol}</span>
      </div>`).join('');
  }, 350);
});

async function loadInstrument(type, symbol) {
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

  document.getElementById('m52w').textContent = `₹${d.low52} — ₹${d.high52}`;
  document.getElementById('mPe').textContent = d.pe ?? 'N/A';
  document.getElementById('mCap').textContent = d.marketCap ?? 'N/A';
  document.getElementById('mDiv').textContent = d.divYield ?? 'N/A';
  document.getElementById('mVol').textContent = d.volatility ? `${d.volatility}%` : 'N/A';
  document.getElementById('mRisk').textContent = `${d.sharpe ?? 'N/A'} / ${d.maxDrawdown ? d.maxDrawdown + '%' : 'N/A'}`;

  const pills = [['1Y CAGR', d.cagr1y], ['3Y CAGR', d.cagr3y], ['5Y CAGR', d.cagr5y], ['Max CAGR', d.cagrMax]];
  document.getElementById('cagrPills').innerHTML = pills.map(([lbl, val]) => `
    <button ${val !== null ? `onclick="applyRate(${val})"` : 'disabled'}
      class="bg-slate-950 hover:border-emerald-500 border border-slate-800 rounded-xl p-2.5 text-left transition">
      <div class="text-xs text-slate-400">${lbl}</div>
      <div class="text-base font-bold ${val >= 0 ? 'text-emerald-400' : 'text-rose-400'}">${val !== null ? val + '%' : 'N/A'}</div>
    </button>`).join('');

  const best = d.cagr5y ?? d.cagr3y ?? d.cagrMax ?? d.cagr1y;
  if (best && best > 0) applyRate(Math.min(35, Math.max(1, best)));

  if (histChart) histChart.destroy();
  histChart = new Chart(document.getElementById('histChart'), {
    type: 'line',
    data: { labels: d.chartLabels, datasets: [{ label: 'Price / NAV (₹)', data: d.chartValues, borderColor: '#10b981', backgroundColor: 'rgba(16,185,129,0.1)', fill: true, pointRadius: 0, tension: 0.2 }] },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: '#94a3b8', maxTicksLimit: 6 } }, y: { ticks: { color: '#94a3b8' } } } }
  });
}

function applyRate(r) {
  document.getElementById('rate').value = Math.min(35, Math.max(1, r));
  calculate();
}

function setMode(m) {
  mode = m;
  document.querySelectorAll('.mode-btn').forEach(b => b.className = 'mode-btn px-3 py-1.5 text-xs rounded-lg bg-slate-800');
  document.getElementById(`btn-${m}`).className = 'mode-btn px-3 py-1.5 text-xs rounded-lg bg-emerald-600 font-semibold';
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
    for (let y = 1; y <= yrs; y++) {
      bal *= (1 + rPct / 100);
      rows.push({ year: y, invested, value: bal, real: bal / Math.pow(1 + inf, y) });
    }
    return { rows, invested, final: bal };
  }

  if (mode === 'swp') {
    invested = amt; bal = amt; let withdrawn = 0;
    for (let y = 1; y <= yrs; y++) {
      for (let m = 0; m < 12; m++) {
        bal = bal * (1 + mr) - swpW;
        if (bal < 0) bal = 0; else withdrawn += swpW;
      }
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

  const base = simulate(r, yrs);
  const cons = simulate(Math.max(1, r - 3), yrs);
  const opt = simulate(r + 3, yrs);
  yearlyRows = base.rows;

  const gain = mode === 'swp' ? (base.final + base.invested - (parseFloat(document.getElementById('amount').value) || 0)) : (base.final - base.invested);
  const tax = calcTax(gain, yrs);
  const postTax = base.final - tax;
  const realFinal = base.rows[base.rows.length - 1]?.real || 0;

  let cards = [];
  if (mode === 'goal') {
    cards = [
      ['Req. Monthly SIP', fmtINR(base.reqSip), 'text-emerald-400'],
      ['Or Req. Lumpsum', fmtINR(base.reqLump), 'text-indigo-400'],
      ['Total Invested', fmtINR(base.invested), 'text-slate-200'],
      ['Real Value Today', fmtINR(realFinal), 'text-amber-400'],
    ];
  } else {
    cards = [
      [mode === 'swp' ? 'Total Withdrawn' : 'Total Invested', fmtINR(base.invested), 'text-slate-200'],
      ['Projected Value', fmtINR(base.final), 'text-emerald-400'],
      ['Post-Tax Value', fmtINR(postTax), 'text-indigo-400'],
      ['Inflation-Adjusted', fmtINR(realFinal), 'text-amber-400'],
    ];
  }
  document.getElementById('summaryCards').innerHTML = cards.map(([l, v, c]) => `
    <div class="bg-slate-950 p-3 rounded-xl border border-slate-800"><div class="text-xs text-slate-400">${l}</div><div class="text-lg font-bold mt-1 ${c}">${v}</div></div>`).join('');

  document.getElementById('scenarioRow').innerHTML = `
    <div class="bg-slate-950 p-2.5 rounded-xl border border-slate-800"><div class="text-slate-400">Conservative (${Math.max(1, r-3).toFixed(1)}%)</div><div class="font-bold text-rose-400 mt-0.5">${fmtINR(cons.final)}</div></div>
    <div class="bg-slate-950 p-2.5 rounded-xl border border-emerald-500/40"><div class="text-slate-400">Base (${r.toFixed(1)}%)</div><div class="font-bold text-emerald-400 mt-0.5">${fmtINR(base.final)}</div></div>
    <div class="bg-slate-950 p-2.5 rounded-xl border border-slate-800"><div class="text-slate-400">Optimistic (${(r+3).toFixed(1)}%)</div><div class="font-bold text-sky-400 mt-0.5">${fmtINR(opt.final)}</div></div>`;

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
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { color: '#cbd5e1' } } }, scales: { x: { ticks: { color: '#94a3b8' } }, y: { ticks: { color: '#94a3b8', callback: v => fmtINR(v) } } } }
  });

  document.getElementById('tableBody').innerHTML = base.rows.map(x => `
    <tr><td class="py-2">Year ${x.year}</td><td>${fmtINR(x.invested)}</td><td class="text-emerald-400">${fmtINR(x.value - x.invested)}</td><td class="font-semibold">${fmtINR(x.value)}</td><td class="text-amber-400">${fmtINR(x.real)}</td></tr>`).join('');

  renderCompare();
}

function pinCurrent() {
  if (!currentInst) return;
  if (pinned.some(p => p.symbol === currentInst.symbol)) return;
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
    return `<tr><td class="py-2 font-medium">${p.name}</td><td>₹${p.price}</td><td>${p.cagr1y ?? '—'}%</td><td>${p.cagr3y ?? '—'}%</td><td>${p.cagr5y ?? '—'}%</td><td>${p.volatility ?? '—'}%</td><td>${p.sharpe ?? '—'}</td><td class="text-emerald-400 font-semibold">${fmtINR(sim.final)}</td></tr>`;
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

calculate();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(debug=False, port=5000)
