# RealtimeQuant

A real-time paper trading bot for **Dual-Class Share Arbitrage** on live market data.

It tracks the price spread between the voting and non-voting shares of the same company (e.g. Volvo A/B, Berkshire class shares), and trades the mean reversion of that spread — entirely in simulation, with no real money involved.

> **Disclaimer:** This is a paper trading simulator for educational and experimental purposes. **It is NOT financial advice and NOT financial data.** Past simulated performance says nothing about real results.

---

## How it works

1. **Baseline** — at startup, 5 years of daily closes are downloaded for every pair and the mean / standard deviation of the log-ratio is computed (the statistical "base").
2. **Live polling** — every 60 seconds, the latest intraday prices for all tickers are fetched in a single grouped yfinance call (Yahoo limits to ~2000 requests/hour/IP).
3. **Signal** — the current spread ratio is smoothed (median of the last cycles) and converted to a z-score against the baseline. Entries are only evaluated in the last 30 minutes of each session (swing logic, mirroring the daily-close backtest), never on intraday noise.
4. **Cost filter** — a trade is only taken if the expected edge (|z| × sigma) covers the real costs (fees, slippage, borrow) with a safety multiple. Pairs whose sigma is too low to ever be profitable are excluded at startup.
5. **Execution** — orders are filled by the PaperBroker with realistic slippage, fees and borrow costs. A RiskManager caps exposure (90% max, 10 positions, 2.5x leverage, 15% maintenance margin) and can trigger an emergency liquidation (margin call).
6. **Persistence** — every tick is written to SQLite; the spread series also goes to CSV; portfolio state and transactions are logged.
7. **Reporting** — a daily balance sheet is emailed at the US close (16:00 New York time).

The spread is a **ratio** of two prices in the same currency, so it is insensitive to exchange rates and absolute price levels.

## Project layout

```
data/Market_Stream.py        # main entry point: polling loop, market hours, orchestration
data/Tracked_Stocks.json     # universe of dual-class pairs (tickers, ratio, liquidity, country)
data/Validate_Tickers.py     # offline sanity check of the universe against Yahoo
strategy/Strategy.py         # DualClassArbitrage signal engine (z-score, cost model)
strategy/Risks.py            # RiskManager: position sizing, exposure caps, margin call
market/paper_broker.py       # PaperBroker: simulated fills, slippage, fees, PnL
memory/indicator_manager.py  # SQLite storage of tick history
utils/email_notifier.py      # Gmail SMTP reports
```

## Requirements

- Python 3.12 (or Docker)
- Dependencies: `yfinance`, `pandas`, `python-dotenv`, `vectorbt`, `plotly`, `tzdata` (see `requirements.txt`)

## Setup

### 1. Configure the environment

Create a `.env` file in the project root, following `.env.exemple`:

```
GMAIL_ADDRESS=your_gmail_address
GMAIL_APP_PASSWORD=your_google_app_password
```

The Gmail app password is required to receive the startup notification and the daily report (Google Account → Security → 2-Step Verification → App passwords).

### 2. Run the bot

**With Docker (recommended):**

```bash
docker build -t realtimequant .
docker run --env-file .env realtimequant
```

**Locally:**

```bash
pip install -r requirements.txt
python data/Market_Stream.py
```

### 3. (Recommended) Validate the ticker universe

The tickers in `Tracked_Stocks.json` were built from corporate structures, not verified online. Run the validator before production use — it flags dead tickers, non-overlapping histories, low-liquidity legs, and pairs that cannot be profitable after costs:

```bash
python data/Validate_Tickers.py          # report only
python data/Validate_Tickers.py --fix    # also writes Tracked_Stocks.clean.json
```

## Key parameters

All tuning constants live at the top of `data/Market_Stream.py`:

| Parameter | Default | Meaning |
|---|---|---|
| `POLL_INTERVAL` | 60 s | seconds between polling cycles |
| `HISTORY_PERIOD` | 5y | depth of the statistical baseline |
| `ZSCORE_WINDOW` | 15 days | window for mean/std of the log-ratio |
| `ZSCORE_ALERT` | 1.5 | z-score entry threshold |
| `DECISION_WINDOW_MIN` | 30 min | trades decided only in the last N minutes of a session |
| `FEE_RATE` | 0.1% | fee per execution |
| `ANNUAL_BORROW_RATE` | 4% | yearly cost of the short leg |
| `UNIVERSE` | `msci_world` | pair filter: `all`, `msci_world`, `hors_indice` |
| `MIN_LIQUIDITY` | `high` | minimum liquidity tier: `low`, `medium`, `high` |

Risk limits (in `data/Market_Stream.py` at startup): 90% max exposure, 10 open positions max, 2.5x leverage, 15% maintenance margin.

## Outputs

| File | Content |
|---|---|
| `data/spreads.csv` | per-cycle spread log: prices, ratio, premium %, z-score |
| `memory/spreads.db` | SQLite tick history |
| `logs/transactions.csv` | every simulated fill: fees, borrow, realized PnL |
| `logs/portfolio_state.json` | mark-to-market portfolio snapshot, refreshed each cycle |

Logs are written to stdout (visible with `docker logs`).

## Contact

For any questions, bugs, or issues related to the app, contact me at azoxlevrai@gmail.com
