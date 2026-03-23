"""
edgar_v3/signals_v3.py
======================
Options Strategy Selector — V3 Layer 3

Answers Q3: "What is the best options structure for this signal?"

Takes scored + execution-checked signals and maps them to specific
options trade setups. Strategy is a function of:
  - Signal score / label (from Q1)
  - Execution readiness (from Q2)
  - Implied Volatility Rank (IVR) — requires live data or manual input
  - Cluster size (modifies sizing)
  - Opportunistic label (modifies sizing)
"""

from datetime import datetime, timezone


# ── Strategy templates ─────────────────────────────────────────────────────────

def select_strategy(signal_label: str, ivr: float = -1.0,
                    cluster_size: int = 1,
                    opp_label: str = "UNKNOWN",
                    readiness: str = "VERIFY") -> dict:
    """
    Select the appropriate options strategy.
    ivr: Implied Volatility Rank 0–100. -1 = unknown.
    Returns a strategy dict.
    """
    if readiness == "DO NOT ENTER":
        return {
            "structure":    "NO TRADE",
            "reason":       "Execution readiness check failed. See execution badges.",
            "primary":      None,
            "delta":        None,
            "expiry":       None,
            "sizing":       None,
            "entry_note":   "Resolve execution flags before entering.",
            "exit_note":    None,
        }

    high_iv  = ivr >= 35 if ivr >= 0 else False
    low_iv   = ivr < 25  if ivr >= 0 else False
    iv_note  = f"IVR={ivr:.0f}" if ivr >= 0 else "IVR unknown — check before entry"

    # ── STRONG BUY ──────────────────────────────────────────────────────────────
    if signal_label == "STRONG BUY":
        if high_iv:
            structure = "BULL CALL SPREAD"
            primary   = (f"Buy ATM call, sell strike 7–10% OTM. Same expiry. "
                         f"({iv_note} — options expensive, spread cuts cost 40–60%)")
            delta     = "Long leg: 0.45–0.55. Short leg: 0.20–0.30."
            expiry    = "60–90 days. Spread benefits from IV contraction on short leg."
            exit_note = "Close at 75% of max profit. Do not hold to expiry."
        else:
            structure = "LONG CALLS / LEAPS"
            primary   = (f"Buy slightly OTM calls or LEAPS. "
                         f"({iv_note} — options reasonably priced, outright calls preferred)")
            delta     = "0.35–0.45 (slightly OTM). LEAPS: 0.50–0.60 for slower decay."
            expiry    = "90–180 days standard. LEAPS (6–12mo) for highest-conviction first-buyers."
            exit_note = "Take 50% off at 100% gain. Trail remainder with 50% stop on remaining profit."

        sizing = _size(signal_label, cluster_size, opp_label)
        entry  = ("Wait for Day 2–5 window. Enter on a dip toward insider's purchase price. "
                  "Set a 15% stop on the underlying stock. Set a time stop at 50% DTE.")

    # ── BUY ─────────────────────────────────────────────────────────────────────
    elif signal_label == "BUY":
        if high_iv or (ivr < 0):  # default to spread when uncertain
            structure = "BULL CALL SPREAD"
            primary   = (f"Buy near-ATM call, sell call 5–8% OTM. "
                         f"({iv_note})")
            delta     = "Long leg: 0.45–0.55. Short leg: 0.25–0.35."
            expiry    = "45–75 days."
            exit_note = "Close at 70% of max profit."
        else:
            structure = "LONG CALLS"
            primary   = (f"Buy near-ATM calls. "
                         f"({iv_note} — IV low, outright calls preferred)")
            delta     = "0.45–0.55 (near ATM)."
            expiry    = "45–90 days."
            exit_note = "Take profits at 80%. Cut at 30% premium loss."

        sizing = _size(signal_label, cluster_size, opp_label)
        entry  = ("Enter Day 2–5 if possible. If stock above 5% from insider price, "
                  "reduce size or use a spread to limit risk of chasing.")

    # ── WATCH ───────────────────────────────────────────────────────────────────
    else:
        structure = "MONITOR / SMALL DEFINED RISK"
        primary   = ("No immediate position. Add to watchlist. "
                     "Enter only if: (a) a second insider buys same ticker, "
                     "(b) cluster forms, or (c) score improves to 100+.")
        delta     = "N/A — wait for confirmation."
        expiry    = "N/A — define when cluster forms."
        sizing    = "0.5% of portfolio max if entering speculatively."
        entry     = "Do not enter until cluster forms or signal strengthens."
        exit_note = "If entering speculatively: cut at 30% premium loss immediately."

    return {
        "structure":  structure,
        "primary":    primary,
        "delta":      delta,
        "expiry":     expiry,
        "sizing":     sizing,
        "entry_note": entry,
        "exit_note":  exit_note,
        "ivr_note":   iv_note,
    }


def _size(label: str, cluster: int, opp: str) -> str:
    """
    Generate position sizing guidance based on signal label,
    cluster size, and opportunistic classification.
    """
    base = {"STRONG BUY": (2.0, 5.0), "BUY": (1.0, 2.0), "WATCH": (0.0, 0.5)}
    lo, hi = base.get(label, (0.0, 0.5))

    mods = []
    if cluster >= 3:
        hi  = min(hi * 1.5, 6.0)
        mods.append("cluster 3+ → size up")
    elif cluster == 2:
        hi  = min(hi * 1.25, 5.0)
        mods.append("cluster 2 → slight size up")

    if opp == "FIRST BUYER":
        hi  = min(hi * 1.2, 6.0)
        mods.append("first-time buyer → size up")
    elif opp == "ROUTINE":
        hi  = max(hi * 0.7, lo)
        mods.append("routine buyer → size down")

    mod_str = f" ({', '.join(mods)})" if mods else ""
    return f"{lo:.1f}–{hi:.1f}% of portfolio{mod_str}"


# ── Build full trade card ──────────────────────────────────────────────────────

def build_trade_card(tx: dict, ivr: float = -1.0) -> dict:
    """
    Build a complete trade card combining Q1 + Q2 + Q3.
    """
    label     = tx.get("signal_label", "WEAK")
    cluster   = tx.get("cluster_size", 1)
    opp       = tx.get("opportunistic_label", "UNKNOWN")
    execution = tx.get("execution", {})
    readiness = execution.get("readiness", "VERIFY")

    strategy  = select_strategy(label, ivr=ivr, cluster_size=cluster,
                                  opp_label=opp, readiness=readiness)

    bd = tx.get("score_breakdown", {})

    # Analyst notes — narrative explanations for key score drivers
    notes = _build_notes(tx, strategy)

    return {
        # Identity
        "ticker":              tx.get("ticker", "???"),
        "company":             tx.get("company", ""),
        "signal_label":        label,
        "signal_score":        tx.get("signal_score", 0),
        "score_breakdown":     bd,
        # Insider
        "insider":             tx.get("insider_name", ""),
        "title":               tx.get("officer_title", ""),
        "transaction_value":   tx.get("transaction_value", 0),
        "shares":              tx.get("shares", 0),
        "price":               tx.get("price", 0),
        "period":              tx.get("period", ""),
        "filed_at":            tx.get("filed_at", ""),
        "accession":           tx.get("accession", ""),
        # Q1 extras
        "cluster_size":        cluster,
        "prior_buy_count":     tx.get("prior_buy_count", -1),
        "opportunistic_label": opp,
        # Q2 execution
        "execution":           execution,
        # Q3 strategy
        "strategy":            strategy,
        # Notes
        "analyst_notes":       notes,
        "generated_at":        datetime.now(timezone.utc).isoformat(),
    }


def _build_notes(tx: dict, strategy: dict) -> list[dict]:
    notes = []
    bd    = tx.get("score_breakdown", {})
    opp   = tx.get("opportunistic_label", "")
    prior = tx.get("prior_buy_count", -1)
    exec_ = tx.get("execution", {})

    # Opportunistic
    if opp == "FIRST BUYER":
        notes.append({"type": "GREEN", "title": "FIRST-TIME BUYER",
            "body": "Zero open-market purchases in the past 24 months. "
                    "Harris's #1 finding: first-time buyers represent changed behavior "
                    "and carry the highest informational content. A CEO who has never "
                    "bought suddenly spending real cash is not routine — it is conviction."})
    elif opp == "RARE BUYER":
        notes.append({"type": "GREEN", "title": "RARE BUYER",
            "body": f"Only {prior} prior purchase(s) in 24 months. Rare buyers significantly "
                    "outperform routine periodic buyers because their purchases represent "
                    "changed behavior, not calendar-driven dollar-cost averaging."})
    elif opp == "ROUTINE":
        notes.append({"type": "AMBER", "title": "ROUTINE BUYER",
            "body": f"{prior} purchases in 24 months. This is a periodic buyer. "
                    "Routine buying carries lower informational content. "
                    "Discount this signal unless cluster or very high rank confirms."})

    # Cluster
    c = bd.get("cluster", 0)
    if c >= 35:
        notes.append({"type": "GREEN", "title": "CLUSTER BUY (3+)",
            "body": "Three or more insiders bought the same ticker within 5 days. "
                    "Jeng, Metrick & Zeckhauser: cluster buys outperform solo buys "
                    "by 4–6% annualized. Shared conviction across roles is the strongest "
                    "multi-insider confirmation signal."})
    elif c >= 22:
        notes.append({"type": "BLUE", "title": "CLUSTER BUY (2)",
            "body": "Two insiders buying the same ticker within 5 days. "
                    "Meaningful confirmation. Size slightly larger than a solo signal."})

    # 10b5-1 penalty
    if bd.get("plan_penalty", 0) < 0:
        notes.append({"type": "RED", "title": "10b5-1 PLAN — DISCARD",
            "body": "Pre-scheduled trading plan detected in footnotes. "
                    "The insider made this decision weeks or months ago — not in response "
                    "to current conditions. Harris explicitly discounts these. "
                    "Remove from active watchlist."})

    # Reversal
    if bd.get("reversal", 0) > 0:
        notes.append({"type": "GREEN", "title": "REVERSAL SIGNAL",
            "body": "Buying follows a net-sell streak. Cohen, Malloy & Pomorski identify "
                    "this as the highest single-insider conviction setup. "
                    "Size up relative to a standard solo buy."})

    # Execution readiness
    r = exec_.get("readiness", "")
    rc = exec_.get("readiness_color", "")
    if r == "DO NOT ENTER":
        notes.append({"type": "RED", "title": "EXECUTION BLOCKED",
            "body": "One or more execution flags prevent entry today. "
                    "See timing, drift, or liquidity badges above. Resolve before trading."})
    elif r == "ENTER NOW":
        notes.append({"type": "GREEN", "title": "ENTER NOW",
            "body": "Day 2–5 window, clean drift, tradeable stock. "
                    "All three execution checks pass. Optimal conditions to open position."})

    # Liquidity warnings
    t_badges = exec_.get("tradability", [])
    for b in t_badges:
        if b["color"] in ("red", "amber") and b["id"] != "TRADEABLE":
            notes.append({"type": "AMBER", "title": b["label"],
                          "body": b["note"]})

    return notes


def process_all(scored_txs: list[dict], ivr_map: dict | None = None,
                top_n: int = 50) -> list[dict]:
    """Build trade cards for all scored transactions."""
    ivr_map = ivr_map or {}
    cards = [build_trade_card(tx, ivr=ivr_map.get(tx.get("ticker",""), -1.0))
             for tx in scored_txs
             if tx.get("signal_label") not in ("WEAK", None)]
    cards.sort(key=lambda x: x["signal_score"], reverse=True)
    return cards[:top_n]
