import os
import tempfile
import threading
import webbrowser
from flask import Flask, Response, jsonify, render_template, request

from config import RISK_FREE_RATE, TRADING_DAYS_PER_YEAR, CACHE_TTL_SECONDS
from services.data_fetcher import fetch_instrument, search_instruments
from services.mf_research import fetch_mf_research
from services.stock_research import fetch_stock_research
from services.portfolio import add_holding, analyze_user_portfolio, delete_holding, delete_symbol_all, get_holding_detail, import_portfolio_file, load_portfolio
from services.report_generator import generate_mf_report, generate_mom_report, generate_portfolio_report, generate_stock_report
from services.mf_holdings import (
    analyze_snapshot,
    compare_funds_overlap,
    compare_months,
    delete_portfolio_snapshot,
    list_saved_snapshots,
    load_portfolio_snapshot,
    parse_portfolio_file,
    save_portfolio_snapshot,
)

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def api_health():
    return jsonify({
        "status": "ok",
        "phase": 6,
        "riskFreeRatePct": round(RISK_FREE_RATE * 100, 2),
        "tradingDays": TRADING_DAYS_PER_YEAR,
        "cacheTtlSeconds": CACHE_TTL_SECONDS,
    })


@app.route("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])
    return jsonify(search_instruments(q))


@app.route("/api/instrument")
def api_instrument():
    inst_type = request.args.get("type", "stock")
    symbol = request.args.get("symbol", "").strip()
    if not symbol:
        return jsonify({"error": "Missing symbol"}), 400
    try:
        data, status = fetch_instrument(inst_type, symbol)
        return jsonify(data), status
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/mf/research")
def api_mf_research():
    code = request.args.get("code", "").strip()
    benchmark = request.args.get("benchmark", "^NSEI").strip()
    try:
        rfr_pct = float(request.args.get("rfr", RISK_FREE_RATE * 100))
        rfr = rfr_pct / 100.0
    except ValueError:
        rfr = RISK_FREE_RATE

    if not code:
        return jsonify({"error": "Missing mutual fund scheme code"}), 400
    try:
        data, status = fetch_mf_research(code, benchmark=benchmark, risk_free_rate=rfr)
        return jsonify(data), status
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ==================== PHASE 3: MONTHLY PORTFOLIO INTELLIGENCE ====================

@app.route("/api/holdings/list")
def api_holdings_list():
    return jsonify(list_saved_snapshots())


@app.route("/api/holdings/upload", methods=["POST"])
def api_holdings_upload():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    file = request.files["file"]
    fund_name = request.form.get("fundName", "").strip()
    month = request.form.get("month", "").strip()

    if not file.filename or not fund_name or not month:
        return jsonify({"error": "Please provide Fund Name, Disclosure Month (YYYY-MM), and an Excel/CSV file."}), 400

    tmp_path = None
    try:
        suffix = os.path.splitext(file.filename)[1]
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            file.save(tmp.name)
            tmp_path = tmp.name

        holdings = parse_portfolio_file(tmp_path, file.filename)
        saved = save_portfolio_snapshot(fund_name, month, holdings, file.filename)
        return jsonify({
            "message": f"Saved {saved['holdingsCount']} holdings for {saved['fundName']} ({saved['month']}).",
            "fundId": saved["fundId"],
            "month": saved["month"],
            "holdingsCount": saved["holdingsCount"],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


@app.route("/api/holdings/analyze")
def api_holdings_analyze():
    fund_id = request.args.get("fundId", "").strip()
    month = request.args.get("month", "").strip()
    snap = load_portfolio_snapshot(fund_id, month)
    if not snap:
        return jsonify({"error": "Portfolio snapshot not found"}), 404
    return jsonify(analyze_snapshot(snap))


@app.route("/api/holdings/compare-mom")
def api_holdings_compare_mom():
    fund_id = request.args.get("fundId", "").strip()
    prev_month = request.args.get("prevMonth", "").strip()
    curr_month = request.args.get("currMonth", "").strip()
    prev_snap = load_portfolio_snapshot(fund_id, prev_month)
    curr_snap = load_portfolio_snapshot(fund_id, curr_month)
    if not prev_snap or not curr_snap:
        return jsonify({"error": "Both previous and current month disclosures must be uploaded first."}), 404
    return jsonify(compare_months(prev_snap, curr_snap))


@app.route("/api/holdings/overlap", methods=["POST"])
def api_holdings_overlap():
    body = request.get_json(silent=True) or {}
    selections = body.get("selections", [])
    if len(selections) < 2 or len(selections) > 3:
        return jsonify({"error": "Select 2 or 3 saved fund snapshots to calculate overlap."}), 400

    snaps = []
    for sel in selections:
        snap = load_portfolio_snapshot(sel.get("fundId", ""), sel.get("month", ""))
        if not snap:
            return jsonify({"error": f"Snapshot not found: {sel}"}), 404
        snaps.append(snap)
    return jsonify(compare_funds_overlap(snaps))


@app.route("/api/holdings/delete", methods=["DELETE"])
def api_holdings_delete():
    fund_id = request.args.get("fundId", "").strip()
    month = request.args.get("month", "").strip()
    if delete_portfolio_snapshot(fund_id, month):
        return jsonify({"deleted": True})
    return jsonify({"error": "Snapshot not found"}), 404



# ==================== PHASE 4: STOCK RESEARCH MODULE ====================

@app.route("/api/stock/research")
def api_stock_research():
    symbol = request.args.get("symbol", "").strip()
    if not symbol:
        return jsonify({"error": "Missing stock symbol (e.g., RELIANCE.NS)"}), 400
    try:
        data, status = fetch_stock_research(symbol)
        return jsonify(data), status
    except Exception as e:
        return jsonify({"error": str(e)}), 500



# ==================== PHASE 5: PERSONAL PORTFOLIO INTELLIGENCE ====================

@app.route("/api/portfolio")
def api_portfolio_list():
    return jsonify(load_portfolio())


@app.route("/api/portfolio/add", methods=["POST"])
def api_portfolio_add():
    body = request.get_json(silent=True) or {}
    try:
        rec = add_holding(body)
        return jsonify(rec), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/portfolio/delete", methods=["DELETE"])
def api_portfolio_delete():
    item_id = request.args.get("id", "").strip()
    if delete_holding(item_id):
        return jsonify({"deleted": True})
    return jsonify({"error": "Holding not found"}), 404


@app.route("/api/portfolio/delete-symbol", methods=["DELETE"])
def api_portfolio_delete_symbol():
    sym = request.args.get("symbol", "").strip()
    removed = delete_symbol_all(sym)
    if removed > 0:
        return jsonify({"deleted": removed})
    return jsonify({"error": "Symbol not found"}), 404


@app.route("/api/portfolio/upload", methods=["POST"])
def api_portfolio_upload():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Empty filename"}), 400
    tmp_path = None
    try:
        ext = os.path.splitext(f.filename)[1] or ".csv"
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
            f.save(tmp.name)
            tmp_path = tmp.name
        stats = import_portfolio_file(tmp_path, f.filename)
        msg = (
            f"Smart Sync ({stats['mode']}): {stats['added']} new added, "
            f"{stats['updated']} quantity changes recorded, {stats['skipped']} unchanged skipped."
        )
        return jsonify({"message": msg, "stats": stats})
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


@app.route("/api/portfolio/analyze")
def api_portfolio_analyze():
    force = request.args.get("refresh", "0") == "1"
    try:
        return jsonify(analyze_user_portfolio(force_refresh=force))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/portfolio/holding")
def api_portfolio_holding_detail():
    sym = request.args.get("symbol", "").strip()
    force = request.args.get("refresh", "0") == "1"
    if not sym:
        return jsonify({"error": "Missing symbol"}), 400
    detail = get_holding_detail(sym, force_refresh=force)
    if not detail:
        return jsonify({"error": "Holding not found in portfolio"}), 404
    return jsonify(detail)



# ==================== PHASE 6: RESEARCH REPORT GENERATOR ====================

def _send_report(content: bytes, mimetype: str, filename: str):
    return Response(
        content,
        mimetype=mimetype,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/api/reports/stock")
def api_report_stock():
    symbol = request.args.get("symbol", "").strip()
    fmt = request.args.get("format", "pdf").strip().lower()
    if not symbol:
        return jsonify({"error": "Missing stock symbol"}), 400
    data, status = fetch_stock_research(symbol)
    if status != 200:
        return jsonify(data), status
    content, mime, fname = generate_stock_report(data, fmt)
    return _send_report(content, mime, fname)


@app.route("/api/reports/mf")
def api_report_mf():
    code = request.args.get("code", "").strip()
    benchmark = request.args.get("benchmark", "^NSEI").strip()
    fmt = request.args.get("format", "pdf").strip().lower()
    try:
        rfr = float(request.args.get("rfr", RISK_FREE_RATE * 100)) / 100.0
    except ValueError:
        rfr = RISK_FREE_RATE
    if not code:
        return jsonify({"error": "Missing mutual fund scheme code"}), 400
    data, status = fetch_mf_research(code, benchmark=benchmark, risk_free_rate=rfr)
    if status != 200:
        return jsonify(data), status
    content, mime, fname = generate_mf_report(data, fmt)
    return _send_report(content, mime, fname)


@app.route("/api/reports/mom")
def api_report_mom():
    fund_id = request.args.get("fundId", "").strip()
    prev_m = request.args.get("prevMonth", "").strip()
    curr_m = request.args.get("currMonth", "").strip()
    fmt = request.args.get("format", "xlsx").strip().lower()
    prev_snap = load_portfolio_snapshot(fund_id, prev_m)
    curr_snap = load_portfolio_snapshot(fund_id, curr_m)
    if not prev_snap or not curr_snap:
        return jsonify({"error": "Both monthly disclosures must be uploaded first."}), 404
    data = compare_months(prev_snap, curr_snap)
    content, mime, fname = generate_mom_report(data, fmt)
    return _send_report(content, mime, fname)


@app.route("/api/reports/portfolio")
def api_report_portfolio():
    fmt = request.args.get("format", "pdf").strip().lower()
    data = analyze_user_portfolio()
    if data.get("empty"):
        return jsonify({"error": "Your portfolio is empty. Add holdings first."}), 400
    content, mime, fname = generate_portfolio_report(data, fmt)
    return _send_report(content, mime, fname)


if __name__ == "__main__":
    threading.Timer(1.2, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    print("FinPulse India (Phase 6) running at http://127.0.0.1:5000 (Press CTRL+C to stop)")
    app.run(debug=False, port=5000)
