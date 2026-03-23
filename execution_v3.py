"""
edgar_v3/execution_v3.py
========================
Execution Readiness Module — V3 Layer 2

Answers Q2: "Is this signal actionable TODAY?"

This module produces BADGES ONLY. It does NOT modify the signal score.
Badges tell the trader whether and how to act, separate from whether the
signal itself is high quality.

Badge categories:
─────────────────────────────────────────────────────────────────────────────
ENTRY TIMING:
  DAY 0 WAIT       — reactive pop in progress, do not enter
  DAY 1 CAUTION    — pop partially clearing, monitor
  OPTIMAL ENTRY    — Day 2–5, near insider's price, best risk/reward
  VALID ENTRY      — Day 6–14, noise cleared, still actionable
  STALE            — 15+ days old, re-verify before entering

PRICE DRIFT (relative to insider's purchase price):
  CLEAN DRIFT      — <2% above insider price
  MODERATE DRIFT   — 2–5% above
  STRETCHED        — 5–8% above
  CHASE            — >8% above, do not chase

TRADABILITY (stock-level):
  TRADEABLE        — passes all basic liquidity checks
  LOW VOLUME       — avg daily volume < 1M shares
  LOW CAP          — market cap < $1B
  LOW PRICE        — stock price < $10

OPTIONS CHAIN (where data available):
  CLEAN CHAIN      — OI > 200 on target strike, spread < 10% of premium
  LOW OI           — open interest < 200 on likely strike
  WIDE SPREADS     — bid/ask spread > 10% of premium
  NO CHAIN         — no options available or no data
─────────────────────────────────────────────────────────────────────────────

Liquidity check uses a fast heuristic based on company market cap (derived
from shares outstanding in EDGAR submission data) and stock price. Full
options chain checks require a live broker API or market data feed —
this module provides a stub for those that can be connected later.
"""

from datetime import datetime, timezone, timedelta
import requests
import time

HEADERS = {
    "User-Agent": "InsiderSignalTerminal v3 research@example.com",
    "Accept": "application/json",
}

# ── Entry timing badges ────────────────────────────────────────────────────────

def entry_timing_badge(filed_at: str) -> dict:
    """
    Compute how many days ago the filing was published.
    Returns a badge dict with id, label, color, note.
    """
    try:
        fd   = datetime.strptime(filed_at, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        days = (datetime.now(timezone.utc) - fd).days
    except Exception:
        return _badge("UNKNOWN", "UNKNOWN TIMING", "muted",
                      "Filing date could not be parsed.")

    if days == 0:
        return _badge("DAY0WAIT", "DAY 0 WAIT", "red",
            "Filing just published. Reactive pop likely in progress. "
            "Harris documented Day-0 entries buy into noise, not signal. "
            "Wait 24–48h for price to settle near insider's purchase price.")
    if days == 1:
        return _badge("DAY1CAUTION", "DAY 1 CAUTION", "amber",
            "Pop partially clearing. Monitor the stock price. "
            "Enter only if it has pulled back to within 3% of insider's price.")
    if 2 <= days <= 5:
        return _badge("OPTIMAL", "OPTIMAL ENTRY", "green",
            "Day 2–5 window. Reactive noise has cleared. "
            "Stock near insider's purchase price. Best risk/reward entry point "
            "for opening options position.")
    if 6 <= days <= 14:
        return _badge("VALID", "VALID ENTRY", "blue",
            f"Filing is {days} days old. Noise cleared. Signal still valid "
            "for 90–180 day options hold. Check for news since filing date.")
    return _badge("STALE", "STALE", "dim",
        f"Filing is {days} days old. Re-verify thesis before entering. "
        "Check for earnings, news, or new filings. Cluster may have grown.")


def days_since_filing(filed_at: str) -> int:
    try:
        fd = datetime.strptime(filed_at, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - fd).days
    except Exception:
        return -1


# ── Price drift badges ─────────────────────────────────────────────────────────

def drift_badge(insider_price: float, current_price: float) -> dict:
    """
    Classify how far the stock has moved above the insider's purchase price.
    current_price should be latest close — never after-hours or delayed.
    """
    if insider_price <= 0 or current_price <= 0:
        return _badge("NODRIFT", "NO PRICE DATA", "dim",
                      "Cannot compute drift without both insider price and current price.")

    drift_pct = ((current_price - insider_price) / insider_price) * 100

    if drift_pct < 0:
        return _badge("BELOWINS", f"BELOW INS. PRICE {abs(drift_pct):.1f}%", "green",
            f"Stock has pulled back {abs(drift_pct):.1f}% below insider's purchase "
            "price. Excellent entry if thesis still holds.")
    if drift_pct < 2.0:
        return _badge("CLEAN", f"CLEAN +{drift_pct:.1f}%", "green",
            "Stock is near insider's purchase price. Clean entry risk/reward.")
    if drift_pct < 5.0:
        return _badge("MODERATE", f"MODERATE +{drift_pct:.1f}%", "amber",
            f"Stock up {drift_pct:.1f}% from insider's price. "
            "Entry still valid but risk/reward is slightly degraded. "
            "Consider waiting for a pullback or reducing position size.")
    if drift_pct < 8.0:
        return _badge("STRETCHED", f"STRETCHED +{drift_pct:.1f}%", "red",
            f"Stock up {drift_pct:.1f}% from insider's price. "
            "Reactive pop may still be in play. Reduce size or wait for consolidation.")
    return _badge("CHASE", f"CHASE +{drift_pct:.1f}%", "red",
        f"Stock up {drift_pct:.1f}% from insider's price. "
        "Harris: do not chase. Wait for a pullback to within 5% or skip entirely.")


# ── Tradability badges (stock-level) ──────────────────────────────────────────

def tradability_badges(ticker: str, stock_price: float = 0.0,
                       market_cap_b: float = 0.0,
                       avg_daily_vol_m: float = 0.0) -> list[dict]:
    """
    Minimum tradability checks.
    Parameters:
        stock_price      — latest close in USD
        market_cap_b     — market cap in billions USD
        avg_daily_vol_m  — average daily dollar volume in millions USD

    When live data is connected, replace the stub values.
    Without data, returns a NEEDS_DATA badge.
    """
    badges = []

    if stock_price <= 0 and market_cap_b <= 0 and avg_daily_vol_m <= 0:
        badges.append(_badge("NODATA", "NO MARKET DATA", "dim",
            "Connect a market data source (Yahoo Finance, Polygon, etc.) "
            "to enable tradability checks. Stub values shown."))
        return badges

    failed = []

    if stock_price > 0 and stock_price < 10.0:
        failed.append(_badge("LOWPRICE", f"LOW PRICE ${stock_price:.2f}", "amber",
            f"Stock below $10. Options chains on low-priced stocks often have "
            "wide spreads and poor liquidity. Proceed with caution."))

    if market_cap_b > 0 and market_cap_b < 1.0:
        failed.append(_badge("LOWCAP", f"LOW CAP ${market_cap_b:.1f}B", "amber",
            f"Market cap ${market_cap_b:.1f}B < $1B. Smaller companies have "
            "thinner options chains. Check OI carefully before sizing."))

    if avg_daily_vol_m > 0 and avg_daily_vol_m < 1.0:
        failed.append(_badge("LOWVOL", f"LOW VOLUME {avg_daily_vol_m:.1f}M", "amber",
            f"Average daily volume {avg_daily_vol_m:.1f}M shares < 1M. "
            "Reduced liquidity. Options chain may be impractical for all but small size."))

    if not failed:
        badges.append(_badge("TRADEABLE", "TRADEABLE", "green",
            "Stock passes basic liquidity checks: price > $10, cap > $1B, volume > 1M. "
            "Proceed to options chain check before sizing."))
    else:
        badges.extend(failed)

    return badges


# ── Options chain badges ───────────────────────────────────────────────────────

def options_chain_badges(oi: int = -1, spread_pct: float = -1.0) -> list[dict]:
    """
    Options chain quality badges.
    oi          — open interest on the target strike
    spread_pct  — bid/ask spread as % of option premium

    When live options data is connected, pass real values.
    -1 means no data available (returns stub badge).
    """
    badges = []

    if oi < 0 and spread_pct < 0:
        badges.append(_badge("NOOPTDATA", "NO OPTIONS DATA", "dim",
            "Connect a broker API or options data source (Tastytrade, IBKR, Polygon) "
            "to enable chain quality checks. Recommended: OI > 200, spread < 10%."))
        return badges

    if oi >= 0:
        if oi < 50:
            badges.append(_badge("DEADCHAIN", f"DEAD CHAIN OI={oi}", "red",
                f"Open interest {oi} is critically low. The chain is essentially "
                "untradeable at any reasonable size. Skip or use a different expiry."))
        elif oi < 200:
            badges.append(_badge("LOWOI", f"LOW OI={oi}", "amber",
                f"Open interest {oi} < 200. Small positions only. "
                "Slippage will eat into returns. Check a further-dated expiry."))
        else:
            badges.append(_badge("GOODOI", f"OI={oi}", "green",
                f"Open interest {oi} is adequate. Market is liquid at this strike."))

    if spread_pct >= 0:
        if spread_pct > 15.0:
            badges.append(_badge("WIDESPR", f"WIDE SPREAD {spread_pct:.0f}%", "red",
                f"Bid/ask spread is {spread_pct:.0f}% of premium. "
                "You give up this much on entry + exit combined. "
                "Do not trade this strike. Use ATM or go further dated."))
        elif spread_pct > 10.0:
            badges.append(_badge("MODSPR", f"SPREAD {spread_pct:.0f}%", "amber",
                f"Spread {spread_pct:.0f}% of premium. "
                "Borderline. Use limit orders at mid and be patient. "
                "Consider a tighter spread strike."))
        else:
            badges.append(_badge("CLEANSPR", f"SPREAD {spread_pct:.0f}%", "green",
                "Spread under 10% of premium. Clean chain for this strike."))

    return badges


# ── Full execution readiness for a single signal ──────────────────────────────

def compute_execution_readiness(tx: dict,
                                 current_price: float = 0.0,
                                 market_cap_b: float = 0.0,
                                 avg_daily_vol_m: float = 0.0,
                                 option_oi: int = -1,
                                 option_spread_pct: float = -1.0) -> dict:
    """
    Run all Layer 2 checks on a transaction dict.
    Attaches results to the dict under 'execution' key and returns it.
    Does NOT modify signal_score.
    """
    timing   = entry_timing_badge(tx.get("filed_at", ""))
    drift    = drift_badge(tx.get("price", 0.0), current_price)
    tradable = tradability_badges(
        tx.get("ticker", ""),
        stock_price=current_price,
        market_cap_b=market_cap_b,
        avg_daily_vol_m=avg_daily_vol_m,
    )
    options  = options_chain_badges(option_oi, option_spread_pct)

    # Overall readiness summary
    all_badges = [timing, drift] + tradable + options
    reds   = [b for b in all_badges if b["color"] == "red"]
    ambers = [b for b in all_badges if b["color"] == "amber"]

    if any(b["id"] in ("DAY0WAIT", "CHASE", "DEADCHAIN", "WIDESPR") for b in all_badges):
        readiness = "DO NOT ENTER"
        readiness_color = "red"
    elif any(b["id"] in ("DAY1CAUTION", "STRETCHED", "LOWOI", "LOWVOL") for b in all_badges):
        readiness = "CAUTION"
        readiness_color = "amber"
    elif timing["id"] == "OPTIMAL" and drift["id"] in ("CLEAN", "BELOWINS"):
        readiness = "ENTER NOW"
        readiness_color = "green"
    elif timing["id"] in ("OPTIMAL", "VALID"):
        readiness = "READY"
        readiness_color = "blue"
    else:
        readiness = "VERIFY"
        readiness_color = "dim"

    tx["execution"] = {
        "timing":           timing,
        "drift":            drift,
        "tradability":      tradable,
        "options_chain":    options,
        "readiness":        readiness,
        "readiness_color":  readiness_color,
        "days_since":       days_since_filing(tx.get("filed_at", "")),
        "current_price":    current_price,
    }
    return tx


# ── Helpers ───────────────────────────────────────────────────────────────────

def _badge(id: str, label: str, color: str, note: str) -> dict:
    return {"id": id, "label": label, "color": color, "note": note}


# ── Batch processor ───────────────────────────────────────────────────────────

def apply_execution_readiness(signals: list[dict],
                               price_map: dict | None = None) -> list[dict]:
    """
    Apply execution readiness to a list of scored signals.
    price_map: {ticker: {"price": float, "mcap_b": float, "vol_m": float}}
    When not provided, stubs are used and NO_DATA badges are applied.
    """
    price_map = price_map or {}
    result = []
    for tx in signals:
        ticker = tx.get("ticker", "")
        mkt    = price_map.get(ticker, {})
        tx = compute_execution_readiness(
            tx,
            current_price=mkt.get("price", 0.0),
            market_cap_b=mkt.get("mcap_b", 0.0),
            avg_daily_vol_m=mkt.get("vol_m", 0.0),
            option_oi=mkt.get("oi", -1),
            option_spread_pct=mkt.get("spread_pct", -1.0),
        )
        result.append(tx)
    return result
