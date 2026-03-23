"""
edgar_v3/scraper_v3.py
======================
EDGAR Form 4 Signal Scraper — Version 3

Architecture: Three-question pipeline
  Q1: Is this a real insider signal?    → Signal Score (this module)
  Q2: Is it actionable today?           → Execution Readiness (execution_v3.py)
  Q3: What is the best options structure? → Options Strategy (signals_v3.py)

V3 Score Model — clean weight philosophy
─────────────────────────────────────────────────────────────────────────────
HEAVY  (dominate ranking):
  Exec rank             0–100   CEO/CFO strongest, 10%-holder weakest
  Dollar conviction     0–75    log-bucketed open-market purchase size
  Cluster buying        0–40    2+ insiders same ticker ≤5 days
  Opportunistic buyer   0–30    0 prior buys in 24mo = first-time buyer

MEDIUM:
  Reversal context      0–20    buying after net-sell streak
  Director distinction  0–8     director w/ no officer = small bump (less info)

NEGATIVE:
  10b5-1 penalty        0–(60)  pre-planned trade = discard
  Routine buyer         0–(10)  3+ buys/24mo = slight negative signal

VERY LIGHT (context only):
  Filing lag            0–3     Day-2 filer = 3pts. Day-1 = 1pt. Day-0 = 0.

NOT IN SCORE (lives in execution_v3.py):
  Price drift, entry timing, liquidity, options OI/spread

Score thresholds v3:
  STRONG BUY  ≥ 160
  BUY         ≥ 100
  WATCH       ≥  60
  WEAK        <  60
─────────────────────────────────────────────────────────────────────────────
"""

import requests
import json
import time
import re
import argparse
import sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict
import xml.etree.ElementTree as ET


# ── Constants ──────────────────────────────────────────────────────────────────
HEADERS = {
    "User-Agent": "InsiderSignalTerminal v3 research@example.com",
    "Accept-Encoding": "gzip, deflate",
    "Accept": "application/json",
}
REQUEST_DELAY = 0.15

# ── Exec rank weights (heavy) ──────────────────────────────────────────────────
# Based on Lakonishok & Lee (2001): C-suite most predictive, board second,
# large holders least. Finer distinctions within C-suite matter.
RANK_WEIGHTS = {
    # C-Suite — highest predictive value
    "ceo":                   100,
    "chief executive":       100,
    "cfo":                    92,
    "chief financial":        92,
    "president":              82,
    "coo":                    78,
    "chief operating":        78,
    "cto":                    72,
    "chief technology":       72,
    "chief revenue":          68,
    "chief commercial":       68,
    "cmo":                    65,
    "chief marketing":        65,
    "general counsel":        62,
    "chief legal":            62,
    # Senior management
    "evp":                    56,
    "executive vice":         56,
    "svp":                    52,
    "senior vice":            52,
    # Management
    "vp":                     42,
    "vice president":         42,
    # Board
    "director":               38,
    "chairman":               45,
    # Large holders — least predictive (portfolio reasons, not company insight)
    "10%":                    22,
    "owner":                  22,
    "beneficial":             18,
}

BULLISH_CODES = {"P"}
NOISE_CODES   = {"M", "F", "A", "D", "J", "G", "L", "U", "Z", "W", "X"}


# ── Layer 1 scoring functions ──────────────────────────────────────────────────

def score_rank(title: str) -> int:
    """Heavy weight: exec rank."""
    t = title.lower()
    for kw, pts in RANK_WEIGHTS.items():
        if kw in t:
            return pts
    return 18  # unknown role

def score_conviction(dollars: float) -> int:
    """Heavy weight: dollar conviction on log scale."""
    if dollars <= 0:          return 0
    if dollars < 25_000:      return 5
    if dollars < 75_000:      return 12
    if dollars < 150_000:     return 20
    if dollars < 300_000:     return 28
    if dollars < 600_000:     return 36
    if dollars < 1_000_000:   return 44
    if dollars < 2_500_000:   return 56
    if dollars < 5_000_000:   return 65
    return 75

def score_cluster(n: int) -> int:
    """Heavy weight: cluster size."""
    if n >= 4:   return 40
    if n == 3:   return 35
    if n == 2:   return 22
    return 0

def score_opportunistic(prior_buys: int) -> int:
    """
    Heavy weight: opportunistic vs routine buyer.
    This is Harris's #1 finding. A first-time CEO buyer is qualitatively
    different from a CEO who buys every quarter. Rare behavior = high signal.
    """
    if prior_buys < 0:   return 0   # unknown
    if prior_buys == 0:  return 30  # first-time in 24mo — maximum bonus
    if prior_buys == 1:  return 22  # very rare
    if prior_buys == 2:  return 12  # occasional
    return 0                        # 3+ = routine = no bonus

def score_reversal(is_reversal: bool) -> int:
    """Medium weight: buying after net-sell streak."""
    return 20 if is_reversal else 0

def score_director_distinction(title: str, is_officer: bool) -> int:
    """
    Medium weight: pure outside director (no officer role) gets a small
    positive adjustment — they have board-level strategic visibility but
    fewer administrative or calendar-driven reasons to buy. However they
    have less daily operational insight than officers, so this is a nuanced
    +8 for outside director only (not officer+director).
    """
    t = title.lower()
    if not is_officer and "director" in t and "10%" not in t:
        return 8
    return 0

def score_plan_penalty(footnotes: str) -> int:
    """Strong negative: 10b5-1 pre-planned trade."""
    if re.search(r"10b5.?1", footnotes or "", re.I):
        return -60
    return 0

def score_routine_penalty(prior_buys: int) -> int:
    """
    Negative: routine buyer (3+ open-market buys in 24 months).
    Not a hard disqualifier but a modest negative — the information
    content of predictable periodic buying is lower than opportunistic buying.
    """
    if prior_buys >= 3:
        return -10
    return 0

def score_filing_lag(period: str, filed_at: str) -> int:
    """
    Very light modifier: Day-2 filer = 3pts, Day-1 = 1pt, Day-0 = 0.
    Kept very small per the architecture decision. Context clue only.
    """
    try:
        t1 = datetime.strptime(period,   "%Y-%m-%d")
        t2 = datetime.strptime(filed_at, "%Y-%m-%d")
        lag = (t2 - t1).days
        if lag >= 2: return 3
        if lag == 1: return 1
        return 0
    except Exception:
        return 0


def compute_signal_score(tx: dict, cluster_n: int = 1,
                         is_reversal: bool = False,
                         prior_buys: int = -1) -> dict:
    """
    Compute the v3 signal score.
    Returns a breakdown dict + total.
    Only answers: is this a real insider signal?
    """
    code = tx.get("transaction_code", "")
    if code not in BULLISH_CODES:
        return {"total": 0, "label": "SKIP", "skip_reason": f"code={code}"}

    is_officer = tx.get("is_officer", False)
    title      = tx.get("officer_title", "")
    footnotes  = tx.get("footnotes", "")
    dollars    = tx.get("transaction_value", 0.0)
    period     = tx.get("period", "")
    filed_at   = tx.get("filed_at", "")

    bd = {
        # Heavy
        "rank":          score_rank(title),
        "conviction":    score_conviction(dollars),
        "cluster":       score_cluster(cluster_n),
        "opportunistic": score_opportunistic(prior_buys),
        # Medium
        "reversal":      score_reversal(is_reversal),
        "dir_bonus":     score_director_distinction(title, is_officer),
        # Negative
        "plan_penalty":  score_plan_penalty(footnotes),
        "routine_pen":   score_routine_penalty(prior_buys),
        # Very light
        "filing_lag":    score_filing_lag(period, filed_at),
    }

    total = max(0, sum(bd.values()))

    if total >= 160:   label = "STRONG BUY"
    elif total >= 100: label = "BUY"
    elif total >= 60:  label = "WATCH"
    else:              label = "WEAK"

    bd["total"] = total
    bd["label"] = label
    return bd


# ── EDGAR fetching ─────────────────────────────────────────────────────────────

def fetch_index(days_back: int = 7, max_results: int = 500) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%d")
    try:
        r = requests.get(
            "https://efts.sec.gov/LATEST/search-index",
            params={"q": '""', "dateRange": "custom", "startdt": since, "forms": "4"},
            headers=HEADERS, timeout=15,
        )
        r.raise_for_status()
        hits = r.json().get("hits", {}).get("hits", [])[:max_results]
        return [{
            "accession_number": h.get("_id", "").replace(":", "-"),
            "entity_name":      h.get("_source", {}).get("entity_name", ""),
            "period":           h.get("_source", {}).get("period_of_report", ""),
            "filed_at":         h.get("_source", {}).get("file_date", ""),
        } for h in hits]
    except Exception as e:
        print(f"[WARN] EFTS failed ({e}). Trying daily index…", file=sys.stderr)
        return _fallback_index(days_back)


def _fallback_index(days_back: int) -> list[dict]:
    results = []
    for d in range(days_back):
        day  = datetime.now(timezone.utc) - timedelta(days=d)
        qtr  = (day.month - 1) // 3 + 1
        url  = f"https://www.sec.gov/Archives/edgar/full-index/{day.year}/QTR{qtr}/company.idx"
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                for line in r.text.splitlines():
                    parts = line.split()
                    if len(parts) >= 4 and parts[-4].strip() in ("4", "4/A"):
                        results.append({
                            "entity_name":      " ".join(parts[:-4]),
                            "accession_number": parts[-1],
                            "filed_at":         parts[-2],
                            "period":           "",
                        })
        except Exception:
            pass
        time.sleep(REQUEST_DELAY)
    return results


def fetch_xml(accession: str) -> str | None:
    parts = accession.split("-")
    if len(parts) != 3:
        return None
    cik    = parts[0].lstrip("0")
    folder = accession.replace("-", "")
    url    = f"https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{accession}.xml"
    try:
        r = requests.get(url, headers={**HEADERS, "Accept": "text/xml"}, timeout=10)
        if r.status_code == 200 and "<ownershipDocument" in r.text:
            return r.text
    except Exception:
        pass
    return None


def parse_xml(xml_text: str) -> list[dict]:
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    def txt(node, path):
        el = node.find(path)
        return (el.text or "").strip() if el is not None else ""

    issuer_ticker = txt(root, "issuer/issuerTradingSymbol")
    issuer_name   = txt(root, "issuer/issuerName")
    issuer_cik    = txt(root, "issuer/issuerCik")
    owner_name    = txt(root, "reportingOwner/reportingOwnerId/rptOwnerName")
    owner_cik     = txt(root, "reportingOwner/reportingOwnerId/rptOwnerCik")
    officer_title = txt(root, "reportingOwner/reportingOwnerRelationship/officerTitle")
    is_officer    = txt(root, "reportingOwner/reportingOwnerRelationship/isOfficer") == "1"
    is_director   = txt(root, "reportingOwner/reportingOwnerRelationship/isDirector") == "1"
    is_ten_pct    = txt(root, "reportingOwner/reportingOwnerRelationship/isTenPercentOwner") == "1"
    period        = txt(root, "periodOfReport")
    footnotes     = " ".join(fn.text or "" for fn in root.findall("footnotes/footnote"))

    txs = []
    for nd in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = txt(nd, "transactionCoding/transactionCode")
        if code in NOISE_CODES:
            continue
        try:
            shares = float(txt(nd, "transactionAmounts/transactionShares/value").replace(",", "") or "0")
            price  = float(txt(nd, "transactionAmounts/transactionPricePerShare/value").replace(",", "") or "0")
        except ValueError:
            shares, price = 0.0, 0.0

        txs.append({
            "ticker":            issuer_ticker,
            "company":           issuer_name,
            "issuer_cik":        issuer_cik,
            "owner_cik":         owner_cik,
            "insider_name":      owner_name,
            "officer_title":     officer_title,
            "is_officer":        is_officer,
            "is_director":       is_director,
            "is_ten_pct":        is_ten_pct,
            "transaction_code":  code,
            "shares":            shares,
            "price":             price,
            "transaction_value": shares * price,
            "period":            period,
            "footnotes":         footnotes,
        })
    return txs


# ── Cluster detection ──────────────────────────────────────────────────────────

def detect_clusters(txs: list[dict], window_days: int = 5) -> dict[str, int]:
    by_ticker: dict[str, list] = defaultdict(list)
    for tx in txs:
        if tx.get("transaction_code") == "P":
            try:
                dt = datetime.strptime(tx["period"], "%Y-%m-%d")
            except (ValueError, KeyError):
                continue
            by_ticker[tx["ticker"]].append((dt, tx["insider_name"]))

    clusters: dict[str, int] = {}
    for ticker, events in by_ticker.items():
        if len(events) < 2:
            clusters[ticker] = 1
            continue
        events.sort(key=lambda x: x[0])
        max_c = 1
        for i, (dt, _) in enumerate(events):
            uniq = {events[j][1] for j in range(i, len(events))
                    if (events[j][0] - dt).days <= window_days}
            max_c = max(max_c, len(uniq))
        clusters[ticker] = max_c
    return clusters


# ── Opportunistic buyer detection ──────────────────────────────────────────────

def fetch_prior_buys(owner_cik: str, lookback_days: int = 730) -> int:
    """
    Count Form 4 filings by this insider in the past lookback_days.
    Used as a proxy for purchase frequency (faster than parsing each XML).
    Returns -1 if CIK is unknown or API fails.
    """
    if not owner_cik:
        return -1
    try:
        r = requests.get(
            f"https://data.sec.gov/submissions/CIK{owner_cik.zfill(10)}.json",
            headers=HEADERS, timeout=8,
        )
        if r.status_code != 200:
            return -1
        data    = r.json()
        filings = data.get("filings", {}).get("recent", {})
        forms   = filings.get("form", [])
        dates   = filings.get("filingDate", [])
        cutoff  = datetime.now(timezone.utc) - timedelta(days=lookback_days)
        count   = 0
        for form, date_str in zip(forms, dates):
            if form not in ("4", "4/A"):
                continue
            try:
                fd = datetime.strptime(date_str, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc)
                if fd >= cutoff:
                    count += 1
            except ValueError:
                continue
        return count
    except Exception:
        return -1


# ── Main pipeline ──────────────────────────────────────────────────────────────

def run_pipeline(days_back: int = 7, min_score: int = 60,
                 max_filings: int = 400,
                 fetch_opp: bool = True) -> list[dict]:
    """
    Full v3 pipeline — answers Q1 only.
    Returns list of scored transaction dicts sorted by signal_score desc.
    Execution readiness (Q2) is applied in execution_v3.py.
    """
    print(f"\n[v3 Q1] Fetching Form 4 index ({days_back}d lookback)…")
    index = fetch_index(days_back, max_filings)
    print(f"[v3 Q1] {len(index)} filings to process")

    raw_txs: list[dict] = []
    for i, filing in enumerate(index):
        acc = filing.get("accession_number", "")
        if not acc:
            continue
        xml  = fetch_xml(acc)
        txs  = parse_xml(xml) if xml else []
        for tx in txs:
            tx["accession"] = acc
            tx["filed_at"]  = filing.get("filed_at", "")
            if not tx.get("period"):
                tx["period"] = filing.get("period", "")
        raw_txs.extend(txs)
        if i % 30 == 0 and i > 0:
            print(f"  [{i}/{len(index)}] {len(raw_txs)} raw transactions…")
        time.sleep(REQUEST_DELAY)

    print(f"[v3 Q1] {len(raw_txs)} raw transactions. Running cluster detection…")
    clusters = detect_clusters(raw_txs)

    # Opportunistic detection with CIK cache
    opp_cache: dict[str, int] = {}
    scored: list[dict] = []

    for tx in raw_txs:
        cluster_n = clusters.get(tx.get("ticker", ""), 1)
        prior     = -1
        if fetch_opp:
            cik = tx.get("owner_cik", "")
            if cik not in opp_cache:
                opp_cache[cik] = fetch_prior_buys(cik)
                time.sleep(REQUEST_DELAY)
            prior = opp_cache.get(cik, -1)

        bd = compute_signal_score(tx, cluster_n=cluster_n, prior_buys=prior)
        if bd.get("label") == "SKIP":
            continue

        tx["score_breakdown"]   = bd
        tx["signal_score"]      = bd["total"]
        tx["signal_label"]      = bd["label"]
        tx["cluster_size"]      = cluster_n
        tx["prior_buy_count"]   = prior
        tx["opportunistic_label"] = _opp_label(prior)

        if bd["total"] >= min_score:
            scored.append(tx)

    scored.sort(key=lambda x: x["signal_score"], reverse=True)
    print(f"[v3 Q1] {len(scored)} signals ≥ {min_score}. Q1 complete.")
    return scored


def _opp_label(prior: int) -> str:
    if prior < 0:  return "UNKNOWN"
    if prior == 0: return "FIRST BUYER"
    if prior == 1: return "RARE BUYER"
    if prior == 2: return "OCCASIONAL"
    return "ROUTINE"


# ── Dry-run test data ──────────────────────────────────────────────────────────

def dry_run_data() -> list[dict]:
    """Synthetic test cases covering all scoring scenarios."""
    now = datetime.now(timezone.utc)
    def d(n): return (now - timedelta(days=n)).strftime("%Y-%m-%d")

    cases = [
        # Perfect signal: CEO first-buyer, cluster, discreet filer
        dict(ticker="GO",  company="Grocery Outlet Holding Corp.", insider_name="Eric Lindberg",
             officer_title="CEO", owner_cik="0001", is_officer=True, is_director=False,
             transaction_code="P", shares=72400, price=23.48, transaction_value=1_700_000,
             period=d(4), filed_at=d(2), footnotes="", prior_inject=0),
        # AMR cluster: 3 insiders
        dict(ticker="AMR", company="Alpha Metallurgical Resources", insider_name="Chris Whitlatch",
             officer_title="CEO", owner_cik="0002", is_officer=True, is_director=False,
             transaction_code="P", shares=2000, price=246.0, transaction_value=492_000,
             period=d(5), filed_at=d(3), footnotes="", prior_inject=1),
        dict(ticker="AMR", company="Alpha Metallurgical Resources", insider_name="Glenn Mayrsohn",
             officer_title="CFO", owner_cik="0003", is_officer=True, is_director=False,
             transaction_code="P", shares=1000, price=262.0, transaction_value=262_000,
             period=d(5), filed_at=d(3), footnotes="", prior_inject=0),
        dict(ticker="AMR", company="Alpha Metallurgical Resources", insider_name="Daniel Horn",
             officer_title="Director", owner_cik="0004", is_officer=False, is_director=True,
             transaction_code="P", shares=1500, price=216.0, transaction_value=324_000,
             period=d(4), filed_at=d(3), footnotes="", prior_inject=4),
        # 10b5-1 plan — should be discarded
        dict(ticker="TSLA", company="Tesla Inc.", insider_name="Vaibhav Taneja",
             officer_title="CFO", owner_cik="0005", is_officer=True, is_director=False,
             transaction_code="P", shares=3000, price=180.0, transaction_value=540_000,
             period=d(3), filed_at=d(2), footnotes="Pursuant to Rule 10b5-1 trading plan.",
             prior_inject=8),
        # Day-0 filing
        dict(ticker="WULF", company="TeraWulf Inc.", insider_name="Paul Prager",
             officer_title="CEO", owner_cik="0006", is_officer=True, is_director=False,
             transaction_code="P", shares=25000, price=1.01, transaction_value=25_250,
             period=d(0), filed_at=d(0), footnotes="", prior_inject=0),
        # Small director buy, rare buyer
        dict(ticker="EKSO", company="Ekso Bionics Holdings", insider_name="Jack Glenn",
             officer_title="Director", owner_cik="0007", is_officer=False, is_director=True,
             transaction_code="P", shares=10000, price=1.50, transaction_value=15_000,
             period=d(6), filed_at=d(4), footnotes="", prior_inject=1),
        # Option exercise — skip
        dict(ticker="META", company="Meta Platforms", insider_name="Mark Zuckerberg",
             officer_title="CEO", owner_cik="0008", is_officer=True, is_director=False,
             transaction_code="M", shares=100000, price=510.0, transaction_value=51_000_000,
             period=d(1), filed_at=d(0), footnotes="", prior_inject=12),
        # Reversal signal
        dict(ticker="CRM", company="Salesforce Inc.", insider_name="Marc Benioff",
             officer_title="CEO", owner_cik="0009", is_officer=True, is_director=False,
             transaction_code="P", shares=10000, price=285.0, transaction_value=2_850_000,
             period=d(3), filed_at=d(2), footnotes="", prior_inject=2),
    ]

    # Inject prior buys, run cluster + scoring
    clusters = detect_clusters(cases)
    opp_cache = {c["owner_cik"]: c.pop("prior_inject") for c in cases}

    scored = []
    for tx in cases:
        prior     = opp_cache.get(tx["owner_cik"], -1)
        cluster_n = clusters.get(tx["ticker"], 1)
        is_rev    = tx["ticker"] == "CRM"   # inject reversal for CRM demo
        bd        = compute_signal_score(tx, cluster_n=cluster_n,
                                          is_reversal=is_rev, prior_buys=prior)
        if bd.get("label") == "SKIP":
            continue
        tx["score_breakdown"]    = bd
        tx["signal_score"]       = bd["total"]
        tx["signal_label"]       = bd["label"]
        tx["cluster_size"]       = cluster_n
        tx["prior_buy_count"]    = prior
        tx["opportunistic_label"] = _opp_label(prior)
        scored.append(tx)

    scored.sort(key=lambda x: x["signal_score"], reverse=True)
    return scored


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="EDGAR v3 Signal Scraper")
    parser.add_argument("--days",        type=int, default=7)
    parser.add_argument("--min-score",   type=int, default=60)
    parser.add_argument("--max-filings", type=int, default=400)
    parser.add_argument("--output",      type=str, default="")
    parser.add_argument("--no-opp",      action="store_true")
    parser.add_argument("--dry-run",     action="store_true")
    args = parser.parse_args()

    results = dry_run_data() if args.dry_run else run_pipeline(
        args.days, args.min_score, args.max_filings, not args.no_opp)

    for tx in results[:20]:
        bd = tx["score_breakdown"]
        print(f"[{tx['signal_label']:10s}] {tx['signal_score']:3d}  "
              f"{tx['ticker']:6s}  ${tx['transaction_value']:>12,.0f}  "
              f"{tx['officer_title']:22s}  {tx['opportunistic_label']:12s}")
        print(f"  rank={bd.get('rank',0):3d} conv={bd.get('conviction',0):2d} "
              f"cluster={bd.get('cluster',0):2d} opp={bd.get('opportunistic',0):2d} "
              f"rev={bd.get('reversal',0):2d} dir={bd.get('dir_bonus',0):1d} "
              f"lag={bd.get('filing_lag',0):1d} "
              f"pen={bd.get('plan_penalty',0):3d} rpen={bd.get('routine_pen',0):3d}")

    if args.output:
        with open(args.output, "w") as f:
            json.dump(results, f, indent=2, default=str)
        print(f"\nSaved {len(results)} signals → {args.output}")
