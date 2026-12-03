# Investment Tracker

A local-first desktop app for tracking personal finance and investments, built with Python and Tkinter.

## Features

- **Net worth** — assets, liabilities and net worth tracking with charts
- **Portfolio** — stocks and crypto positions, with live prices, exchange rates and price history from Yahoo Finance (`yfinance`)
- **Budget** — income and expenses tracking, budgets per category
- **Goals** — savings goals and objectives with progress tracking
- **Calculators** — financial calculators (interest, projections, bonds, etc.) and simulations
- **History** — history of your data changes
- **Encrypted exports** — CSV exports encrypted with AES-256-GCM, protected with a passphrase

All data is stored locally in the `data/` folder as JSON files. Nothing is sent anywhere except price lookups to Yahoo Finance.

## Requirements

- Python 3.9 or newer
- Tkinter (bundled with Python on Windows and macOS; on Linux, install it via your package manager, e.g. `sudo apt install python3-tk`)
- Internet connection for market prices (optional — the app works offline without fresh prices)

## Installation

```bash
python install_dependencies.py
```

The installer checks your Python version and tkinter, installs the required packages (`yfinance`, `cryptography`), and verifies everything works. Useful options:

```bash
python install_dependencies.py --yes            # answer yes to all questions
python install_dependencies.py --venv           # install into a .venv virtual environment
python install_dependencies.py --check          # verify only, install nothing
python install_dependencies.py --upgrade        # upgrade packages to the latest version
python install_dependencies.py --check-network  # also test access to Yahoo Finance prices
```

## Usage

```bash
python main.py
```

If you installed into a virtual environment, activate it first:

```bash
# Windows
.venv\Scripts\activate
python main.py

# Linux / macOS
source .venv/bin/activate
python main.py
```

## Your data

**DO NOT SHARE YOUR `data/` FOLDER WITH ANYONE.** It contains all of your sensitive financial information (positions, budgets, goals, history). It is excluded from git by `.gitignore`, but make sure you never copy or upload it anywhere public.

If you delete or lose the `data/` folder, your data is gone — consider backing it up somewhere safe.

## Project structure

```
main.py                    entry point
install_dependencies.py    dependency installer / checker
app/
  Ui/                      Tkinter interface (pages, dialogs, charts, theme)
  backend/                 data logic (portfolio, budget, goals, prices, history...)
  math/                    financial math (projections, bonds, calculators)
  utils/                   storage, encryption, helpers
Market/
  yfinance.py              Yahoo Finance market data (prices, history, FX)
data/                      your local data (JSON) — never share this
```

## Support

For any questions, bugs, or issues related to the app, contact me at [azoxlevrai@gmail.com](mailto:azoxlevrai@gmail.com).
