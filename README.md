# 📊 Edgar Insider Scanner v3

A **3-layer quantitative insider trading system** that separates signal quality from execution and strategy — designed to identify high-conviction insider activity and translate it into actionable trades.

---

## 🧠 Core Concept

Most insider trading tools fail because they mix:

- **Signal Quality** (Is this smart money?)
- **Execution Timing** (Is now the right time?)
- **Trade Structure** (How should I trade it?)

This system separates all three.

---

## ⚙️ Architecture

### 🔹 Q1 — Signal Score (Alpha Detection)

Determines if insider activity is meaningful.

Factors:
- Insider rank (CEO/CFO weighted heavily)
- Dollar conviction
- Cluster buying
- Opportunistic detection (first-time buyers)
- Reversal signals
- 10b5-1 plan penalty

👉 Output: `STRONG BUY / BUY / WATCH`

---

### 🔹 Q2 — Execution Readiness (Trade Filter)

Determines if the trade is actionable *right now*.

Checks:
- Entry timing (Day 0 vs Day 2–5)
- Price drift
- Liquidity (volume, market cap)
- Options chain quality (OI, spread)

👉 Output:
- `ENTER NOW`
- `READY`
- `CAUTION`
- `DO NOT ENTER`

---

### 🔹 Q3 — Options Strategy Engine

Maps signals into actual trade structures.

Examples:
- Bull Call Spread (high IV)
- Long Calls / LEAPS (clean setups)
- No Trade (execution blocked)

Includes:
- Position sizing logic
- IV-based strategy selection

---

## 📊 Dashboard

A Bloomberg-style terminal UI displaying:

- Signal score (Q1)
- Buyer type (FIRST / RARE / ROUTINE)
- Execution readiness (Q2)
- Entry timing + drift
- Strategy recommendation (Q3)

---

## 🚀 How to Run

### 1. Install dependencies

```bash
pip install requests pandas lxml beautifulsoup4
