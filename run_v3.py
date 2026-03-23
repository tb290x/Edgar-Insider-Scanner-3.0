"""
edgar_v3/run_v3.py
==================
EDGAR Insider Signal Terminal v3 — Full three-layer pipeline

Usage:
    python run_v3.py --dry-run --output signals_v3.json
    python run_v3.py --days 7 --min-score 60 --output signals_v3.json
    python run_v3.py --days 14 --min-score 100 --no-opp
"""

import argparse
import json
import sys
from datetime import datetime, timezone

from scraper_v3  import run_pipeline, dry_run_data
from execution_v3 import apply_execution_readiness
from signals_v3  import process_all


def main():
    parser = argparse.ArgumentParser(description="EDGAR Signal Terminal v3")
    parser.add_argument("--days",        type=int,  default=7)
    parser.add_argument("--min-score",   type=int,  default=60)
    parser.add_argument("--top-n",       type=int,  default=30)
    parser.add_argument("--max-filings", type=int,  default=400)
    parser.add_argument("--output",      type=str,  default="")
    parser.add_argument("--dry-run",     action="store_true")
    parser.add_argument("--no-opp",      action="store_true")
    args = parser.parse_args()

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"\n{'═'*72}")
    print(f"  EDGAR INSIDER SIGNAL TERMINAL  v3.0")
    print(f"  Three-layer pipeline: Score → Execution → Strategy")
    print(f"  {ts}")
    print(f"{'═'*72}\n")

    # ── Q1: Signal Scoring ─────────────────────────────────────────────────────
    print("[ Q1 ] Signal scoring engine…")
    if args.dry_run:
        scored = dry_run_data()
        print(f"[ Q1 ] Dry run: {len(scored)} synthetic signals scored\n")
    else:
        scored = run_pipeline(args.days, args.min_score,
                               args.max_filings, not args.no_opp)

    # ── Q2: Execution Readiness ────────────────────────────────────────────────
    print("[ Q2 ] Applying execution readiness checks…")
    # In dry-run mode inject realistic synthetic market data
    price_map = _synthetic_price_map() if args.dry_run else {}
    scored = apply_execution_readiness(scored, price_map=price_map)
    print(f"[ Q2 ] Execution badges applied to {len(scored)} signals\n")

    # ── Q3: Options Strategy ───────────────────────────────────────────────────
    print("[ Q3 ] Mapping options strategies…")
    ivr_map = _synthetic_ivr_map() if args.dry_run else {}
    cards   = process_all(scored, ivr_map=ivr_map, top_n=args.top_n)
    print(f"[ Q3 ] {len(cards)} trade cards generated\n")

    # ── Print report ──────────────────────────────────────────────────────────
    _print_report(cards)

    # ── Save ──────────────────────────────────────────────────────────────────
    if args.output:
        with open(args.output, "w") as f:
            json.dump(cards, f, indent=2, default=str)
        print(f"\n[OUT] {len(cards)} trade cards → {args.output}")
        print("[OUT] Serve folder with: python -m http.server 8000")
        print("[OUT] Dashboard: http://localhost:8000/dashboard_v3.html")

    print(f"\n{'═'*72}")
    print("  V3 ARCHITECTURE ACTIVE:")
    print("  Q1 Signal Score  ─ rank, conviction, cluster, opportunistic, reversal")
    print("  Q2 Execution     ─ timing, drift, tradability, options chain (badges only)")
    print("  Q3 Strategy      ─ structure, delta, expiry, sizing, entry/exit rules")
    print(f"{'═'*72}\n")


def _print_report(cards: list[dict]) -> None:
    SEP = "─" * 72
    for card in cards:
        exec_   = card.get("execution", {})
        strat   = card.get("strategy", {})
        bd      = card.get("score_breakdown", {})
        r_label = exec_.get("readiness", "—")
        r_color = exec_.get("readiness_color", "dim")

        print(SEP)
        print(f"  [{card['signal_label']:10s}] SCORE {card['signal_score']:3d}  "
              f"{card['ticker']:6s}  ${card['transaction_value']:>12,.0f}")
        print(f"  {card['insider']:30s}  {card['title']}")
        print(f"  Opp: {card['opportunistic_label']:12s}  "
              f"Cluster: {card['cluster_size']}  "
              f"Prior buys: {card['prior_buy_count'] if card['prior_buy_count']>=0 else '?'}")
        print(f"  Score: rank={bd.get('rank',0)} conv={bd.get('conviction',0)} "
              f"cluster={bd.get('cluster',0)} opp={bd.get('opportunistic',0)} "
              f"rev={bd.get('reversal',0)} lag={bd.get('filing_lag',0)} "
              f"pen={bd.get('plan_penalty',0)}")
        # Q2 badges
        t_badge  = exec_.get("timing", {})
        d_badge  = exec_.get("drift", {})
        tr_badge = exec_.get("tradability", [{}])[0] if exec_.get("tradability") else {}
        print(f"  Timing: {t_badge.get('label','—'):18s}  "
              f"Drift: {d_badge.get('label','—'):22s}  "
              f"Stock: {tr_badge.get('label','—')}")
        print(f"  READINESS: {r_label}")
        # Q3 strategy
        if strat.get("primary"):
            print(f"  Structure: {strat.get('structure','—')}")
            print(f"  {strat.get('primary','')[:68]}")
            print(f"  Expiry: {strat.get('expiry','—')}  Delta: {strat.get('delta','—')}")
            print(f"  Sizing: {strat.get('sizing','—')}")
        # Key notes
        for note in card.get("analyst_notes", [])[:2]:
            print(f"  ⚑ {note.get('title','')}: {note.get('body','')[:65]}")
        print()


def _synthetic_price_map() -> dict:
    """Inject realistic market data for dry-run testing."""
    return {
        "GO":   {"price": 23.78, "mcap_b": 2.4,  "vol_m": 2.1,  "oi": 450,  "spread_pct": 6.0},
        "AMR":  {"price": 247.5, "mcap_b": 2.8,  "vol_m": 1.8,  "oi": 310,  "spread_pct": 7.5},
        "TSLA": {"price": 188.6, "mcap_b": 601.0,"vol_m": 85.0, "oi": 9800, "spread_pct": 2.1},
        "WULF": {"price": 1.01,  "mcap_b": 0.35, "vol_m": 0.4,  "oi": 80,   "spread_pct": 22.0},
        "EKSO": {"price": 1.53,  "mcap_b": 0.08, "vol_m": 0.15, "oi": 45,   "spread_pct": 35.0},
        "CRM":  {"price": 292.4, "mcap_b": 281.0,"vol_m": 5.2,  "oi": 2100, "spread_pct": 3.5},
    }


def _synthetic_ivr_map() -> dict:
    return {"GO": 28.0, "AMR": 42.0, "TSLA": 55.0,
            "WULF": 85.0, "EKSO": 90.0, "CRM": 22.0}


if __name__ == "__main__":
    main()
