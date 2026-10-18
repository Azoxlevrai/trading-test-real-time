"""
Suivi temps reel des spreads actions votantes / non-votantes via yfinance.

Remplace l'ancien Tiingo_Websocket.py : Tiingo IEX ne couvre que les titres
US et seulement les transactions imprimees sur IEX (~2% du volume consolide),
ce qui est inexploitable sur les classes illiquides. yfinance couvre les
places europeennes, canadiennes et asiatiques.

Principe :
  1. au demarrage, on telecharge un historique quotidien et on calcule la
     moyenne et l'ecart-type du log-ratio de chaque paire (la "base") ;
  2. en boucle, on recupere les derniers prix intraday en UN SEUL appel
     groupe (indispensable : Yahoo limite a ~2000 requetes/heure/IP) ;
  3. on calcule le z-score du spread courant contre la base et on alerte
     au-dela d'un seuil.
  4. les donnees tick par tick sont sauvegardees sur disque (SQLite) via le module memory.
  5. Le passage d'ordre est simule par le module Strategy en respectant les limites du RiskManager.
  6. L'execution et le PnL sont geres par le PaperBroker avec slippage realiste.
  7. L'appel de marge (Margin Call) et le prelevement continu des interets sont integres.
  8. Un bilan quotidien est envoye par e-mail a la cloture du marche (16h00 NY).

Corrections issues de la revue des mauvais trades (Volvo, Berkshire) :
  - entrees/sorties decidees uniquement en fin de seance (logique swing du backtest) ;
  - ratio lisse (mediane des derniers cycles) et prix des deux jambes synchrones ;
  - sigma transmis a la strategie : on n'entre que si l'ecart couvre les couts reels ;
  - paires dont le sigma est trop faible pour couvrir les frais exclues au demarrage.

Le spread est un RATIO de deux prix dans la meme devise : il est donc
insensible au taux de change et aux niveaux absolus.
"""

import json
import logging
import math
import os
import signal
import sys
import statistics
import time
from collections import deque
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

# --- MODULE MEMOIRE ---
from memory.indicator_manager import IndicatorManager

# --- MODULES STRATEGIE, RISQUE, BROKER & MAILER ---
from strategy.Risks import RiskManager
from strategy.Strategy import DualClassArbitrage
from market.paper_broker import PaperBroker
from utils.email_notifier import ReportMailer

# --------------------------------------------------------------------------
# Configuration Strategique et Parametres (Anciennement dans .env)
# --------------------------------------------------------------------------

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
JSON_PATH = os.path.join(CURRENT_DIR, "Tracked_Stocks.json")
LOG_PATH = os.path.join(CURRENT_DIR, "spreads.csv")

# Variables de configuration optimisees
POLL_INTERVAL = 60          # secondes entre deux tours
HISTORY_PERIOD = "5y"       # profondeur de la base (lissage des anomalies)
ZSCORE_WINDOW = 15          # jours pour moyenne/ecart-type (valeur optimisee au backtest ; etait 30 en live)
ZSCORE_ALERT = 1.5          # seuil d'alerte Z-Entry
MAX_STALENESS = 900         # secondes avant de juger un prix perime (avertissement global)
MAX_LEG_SKEW = 300          # ecart max (s) entre les derniers prix des deux jambes, sinon paire ignoree
SMOOTH_N = 5                # nb de cycles pour la mediane du ratio (anti rebond bid/ask)
MIN_SAMPLES = 3             # nb mini de cycles avant d'emettre un signal
DECISION_WINDOW_MIN = 30    # decisions uniquement dans les N dernieres minutes de la seance
DECISION_CUTOFF_MIN = 2     # ... en s'arretant N minutes avant la cloture
FEE_RATE = 0.001            # frais par execution (broker ET strategie)
ANNUAL_BORROW_RATE = 0.04   # cout d'emprunt annuel de la jambe short (broker ET strategie)
MIN_LIQUIDITY = "high"      # low | medium | high
UNIVERSE = "msci_world"     # all | msci_world | hors_indice
CSV_LOG = True              # Export des logs

LIQUIDITY_RANK = {"low": 0, "medium": 1, "high": 2}

# Calendrier boursier par pays (Heure locale d'ouverture et fermeture)
MARKET_HOURS = {
    "US": {"tz": "America/New_York", "open": (9, 30), "close": (16, 0)},
    "CA": {"tz": "America/Toronto", "open": (9, 30), "close": (16, 0)},
    "BR": {"tz": "America/Sao_Paulo", "open": (10, 0), "close": (17, 0)},
    "GB": {"tz": "Europe/London", "open": (8, 0), "close": (16, 30)},
    "DE": {"tz": "Europe/Berlin", "open": (9, 0), "close": (17, 30)},
    "CH": {"tz": "Europe/Zurich", "open": (9, 0), "close": (17, 30)},
    "SE": {"tz": "Europe/Stockholm", "open": (9, 0), "close": (17, 30)},
    "DK": {"tz": "Europe/Copenhagen", "open": (9, 0), "close": (17, 0)},
    "NO": {"tz": "Europe/Oslo", "open": (9, 0), "close": (16, 20)},
    "FI": {"tz": "Europe/Helsinki", "open": (10, 0), "close": (18, 20)},
    "NL": {"tz": "Europe/Amsterdam", "open": (9, 0), "close": (17, 30)},
    "KR": {"tz": "Asia/Seoul", "open": (9, 0), "close": (15, 30)}
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("spreads")

_running = True


def _stop(signum, frame):
    global _running
    log.info("Signal %s recu, arret propre en cours...", signum)
    _running = False


signal.signal(signal.SIGINT, _stop)
signal.signal(signal.SIGTERM, _stop)


def is_market_open(country, dt_utc):
    """Vérifie si le marché du pays est ouvert à l'instant T (hors week-ends)."""
    if dt_utc.weekday() >= 5:  # 5 = Samedi, 6 = Dimanche
        return False
        
    schedule = MARKET_HOURS.get(country)
    if not schedule:
        return True  # Par défaut, on laisse passer si le pays est inconnu
        
    tz = ZoneInfo(schedule["tz"])
    local_time = dt_utc.astimezone(tz)
    
    open_time = local_time.replace(hour=schedule["open"][0], minute=schedule["open"][1], second=0, microsecond=0)
    close_time = local_time.replace(hour=schedule["close"][0], minute=schedule["close"][1], second=0, microsecond=0)
    
    return open_time <= local_time <= close_time


def in_decision_window(country, dt_utc, window_min=DECISION_WINDOW_MIN, cutoff_min=DECISION_CUTOFF_MIN):
    """Vrai pendant les `window_min` dernieres minutes de la seance (hors `cutoff_min` finales).

    Le backtest decidait sur des cloture quotidiennes : en live on ne decide donc
    qu'en fin de seance, pas sur chaque minute de bruit intraday.
    """
    schedule = MARKET_HOURS.get(country)
    if not schedule:
        return True
    local = dt_utc.astimezone(ZoneInfo(schedule["tz"]))
    close = local.replace(hour=schedule["close"][0], minute=schedule["close"][1], second=0, microsecond=0)
    minutes_to_close = (close - local).total_seconds() / 60.0
    return cutoff_min <= minutes_to_close <= window_min


# --------------------------------------------------------------------------
# Chargement de l'univers
# --------------------------------------------------------------------------

class Pair:
    __slots__ = ("id", "company", "country", "a", "b", "ratio", "currency", "universe",
                 "liquidity", "structure", "mu", "sigma", "n_obs")

    def __init__(self, raw):
        self.id = raw["id"]
        self.company = raw.get("company", raw["id"])
        self.country = raw.get("country", "US")
        self.a = raw["leg_a"]["ticker"]
        self.b = raw["leg_b"]["ticker"]
        self.ratio = float(raw.get("ratio", 1))   # facteur economique A/B
        self.currency = raw.get("currency", "")
        self.universe = raw.get("universe", "")
        self.liquidity = raw.get("liquidity", "low")
        self.structure = raw.get("structure", "")
        self.mu = None       # moyenne du log-ratio normalise
        self.sigma = None    # ecart-type
        self.n_obs = 0

    def normalised(self, price_a, price_b):
        """Ratio economique : 1.0 = parite parfaite."""
        denom = price_b * self.ratio
        if denom <= 0:
            return None
        return price_a / denom


def load_pairs(path):
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    if isinstance(data, dict) and "pairs" in data:
        raw_pairs = data["pairs"]
    elif isinstance(data, list):
        raw_pairs = data
    else:
        raise ValueError(
            "Format JSON non reconnu : attendu un objet avec une cle 'pairs' "
            "ou une liste de paires."
        )

    pairs = []
    seen = set()
    for raw in raw_pairs:
        try:
            pair = Pair(raw)
        except KeyError as exc:
            log.warning("Paire ignoree (champ manquant %s) : %s", exc, raw.get("id", "?"))
            continue

        if pair.id in seen:
            log.warning("Identifiant duplique ignore : %s", pair.id)
            continue
        if UNIVERSE != "all" and pair.universe != UNIVERSE:
            continue
        if LIQUIDITY_RANK.get(pair.liquidity, 0) < LIQUIDITY_RANK.get(MIN_LIQUIDITY, 0):
            continue

        seen.add(pair.id)
        pairs.append(pair)

    if not pairs:
        raise ValueError("Aucune paire retenue apres filtrage. Verifiez UNIVERSE / MIN_LIQUIDITY.")
    return pairs


# --------------------------------------------------------------------------
# Recuperation des prix
# --------------------------------------------------------------------------

def _close_frame(tickers, **kwargs):
    """Telecharge et renvoie un DataFrame de cloture indexe par date, colonnes = tickers."""
    data = yf.download(
        tickers=list(tickers),
        group_by="ticker",
        auto_adjust=False,
        progress=False,
        threads=True,
        **kwargs,
    )
    if data is None or data.empty:
        return pd.DataFrame()

    if isinstance(data.columns, pd.MultiIndex):
        out = {}
        for tkr in tickers:
            if (tkr, "Close") in data.columns:
                out[tkr] = data[(tkr, "Close")]
        return pd.DataFrame(out)

    # cas d'un ticker unique
    if "Close" in data.columns and len(tickers) == 1:
        return data[["Close"]].rename(columns={"Close": list(tickers)[0]})
    return pd.DataFrame()


def build_baseline(pairs):
    """Calcule mu/sigma du log-ratio de chaque paire sur l'historique quotidien."""
    tickers = sorted({t for p in pairs for t in (p.a, p.b)})
    log.info("Telechargement de l'historique (%s) pour %d tickers...", HISTORY_PERIOD, len(tickers))

    closes = _close_frame(tickers, period=HISTORY_PERIOD, interval="1d")
    if closes.empty:
        log.error("Historique vide. Yahoo repond mal ou tous les tickers sont invalides.")
        return

    usable = 0
    for pair in pairs:
        if pair.a not in closes.columns or pair.b not in closes.columns:
            log.warning("[%s] historique absent (%s / %s)", pair.id, pair.a, pair.b)
            continue

        series = pd.concat([closes[pair.a], closes[pair.b]], axis=1).dropna()
        if len(series) < ZSCORE_WINDOW:
            log.warning("[%s] historique trop court (%d points)", pair.id, len(series))
            continue

        ratios = series.iloc[:, 0] / (series.iloc[:, 1] * pair.ratio)
        ratios = ratios[(ratios > 0) & ratios.notna()]
        log_ratios = ratios.apply(math.log).tail(ZSCORE_WINDOW)

        if len(log_ratios) < ZSCORE_WINDOW:
            log.warning("[%s] pas assez de ratios valides", pair.id)
            continue

        pair.mu = float(log_ratios.mean())
        pair.sigma = float(log_ratios.std(ddof=1))
        pair.n_obs = len(log_ratios)

        if not pair.sigma or pair.sigma <= 0 or math.isnan(pair.sigma):
            log.warning("[%s] ecart-type nul ou invalide, z-score desactive", pair.id)
            pair.sigma = None
            continue

        usable += 1

    log.info("Base statistique prete : %d/%d paires exploitables.", usable, len(pairs))


def filter_viable_pairs(pairs, strategy):
    """Exclut les paires sans base statistique ou dont le sigma est trop faible pour couvrir les couts."""
    log.info("Seuil de rentabilite : %.2f%% du ratio | ecart minimal a l'entree : %.2f%% (x%.1f)",
             strategy.breakeven_pct(), strategy.min_edge_pct, strategy.edge_multiple)
    if not any(p.mu is not None and p.sigma for p in pairs):
        raise ValueError("Aucune base statistique calculee (Yahoo indisponible ?). Arret.")

    kept = []
    for pair in pairs:
        if pair.mu is None or not pair.sigma:
            log.warning("[%s] exclue : pas de base statistique exploitable", pair.id)
            continue
        ok, reason = strategy.is_pair_viable(pair.sigma)
        if not ok:
            log.warning("[%s] exclue (non rentable apres frais) : %s", pair.id, reason)
            continue
        kept.append(pair)

    if not kept:
        raise ValueError("Aucune paire rentable apres filtre des couts. Verifiez les parametres de frais.")
    log.info("%d/%d paires retenues apres filtre de rentabilite.", len(kept), len(pairs))
    return kept


def fetch_last_prices(tickers):
    """Dernier prix intraday et horodatage (UTC) de ce prix pour chaque ticker, en un seul appel groupe.

    Repli sur bougies quotidiennes si l'intraday est indisponible : dans ce cas on ne
    renvoie AUCUN horodatage, ce qui interdit tout trade (jamais de decision sur un close d'hier).
    """
    closes = _close_frame(tickers, period="1d", interval="1m")
    intraday = not closes.empty
    if closes.empty:
        closes = _close_frame(tickers, period="5d", interval="1d")
    if closes.empty:
        return {}, {}

    prices, stamps = {}, {}
    for col in closes.columns:
        series = closes[col].dropna()
        if series.empty:
            continue
        prices[col] = float(series.iloc[-1])
        if intraday:
            ts = series.index[-1]
            if isinstance(ts, pd.Timestamp):
                ts = ts.to_pydatetime()
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            stamps[col] = ts.astimezone(timezone.utc)
    return prices, stamps


# --------------------------------------------------------------------------
# Boucle principale
# --------------------------------------------------------------------------

def write_csv_header(path):
    if CSV_LOG and not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("timestamp,pair_id,ticker_a,ticker_b,price_a,price_b,ratio,premium_pct,zscore\n")


def append_csv(path, rows):
    if not CSV_LOG or not rows:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(",".join(str(x) for x in row) + "\n")


def run(pairs, db_manager, strategy, broker, mailer):
    tickers = sorted({t for p in pairs for t in (p.a, p.b)})
    write_csv_header(LOG_PATH)
    
    last_report_date = None
    ratio_buf = {}   # {pair_id: deque des derniers ratios} pour le lissage

    while _running:
        cycle_start = time.time()
        
        # Recuperation de l'equity pour le dimensionnement de la strategie
        current_equity = broker.get_portfolio_status()["valeur_totale"]
        
        try:
            prices, stamps = fetch_last_prices(tickers)
        except Exception as exc:  # reseau, 429, parsing Yahoo...
            log.error("Echec de recuperation des prix : %s", exc)
            time.sleep(min(POLL_INTERVAL, 120))
            continue

        if not prices:
            log.warning("Aucun prix retourne sur ce cycle.")
            time.sleep(POLL_INTERVAL)
            continue

        last_ts = max(stamps.values()) if stamps else None
        if last_ts is not None:
            age = (datetime.now(timezone.utc) - last_ts).total_seconds()
            if age > MAX_STALENESS:
                log.warning(
                    "Donnees perimees (%.0f min). Marche probablement ferme.", age / 60
                )

        rows, alerts, missing, stale_legs, closed_markets = [], [], [], [], 0
        now_utc = datetime.now(timezone.utc)
        now = now_utc.isoformat(timespec="seconds")

        for pair in pairs:
            # --- VERIFICATION DES HORAIRES D'OUVERTURE ---
            if not is_market_open(pair.country, now_utc):
                closed_markets += 1
                continue

            pa, pb = prices.get(pair.a), prices.get(pair.b)
            if pa is None or pb is None:
                missing.append(pair.id)
                continue

            # --- SYNCHRONISME DES JAMBES : jamais de ratio fabrique par un prix perime ---
            ts_a, ts_b = stamps.get(pair.a), stamps.get(pair.b)
            if ts_a is None or ts_b is None or abs((ts_a - ts_b).total_seconds()) > MAX_LEG_SKEW:
                stale_legs.append(pair.id)
                continue

            ratio = pair.normalised(pa, pb)
            if ratio is None or ratio <= 0:
                continue

            # --- MISE A JOUR MARK-TO-MARKET DU BROKER ---
            broker.update_market_prices(pair.id, pa, pb)

            # --- ECRITURE SUR DISQUE (SQLite) ---
            db_manager.insert_tick(pair.id, pa, pb, ratio, now)

            premium = (ratio - 1) * 100
            z_str = ""

            # --- LISSAGE : mediane des derniers ratios (anti rebond bid/ask) ---
            buf = ratio_buf.setdefault(pair.id, deque(maxlen=SMOOTH_N))
            buf.append(ratio)

            mu, sigma = pair.mu, pair.sigma
            if mu is not None and sigma and len(buf) >= MIN_SAMPLES:
                z = (math.log(statistics.median(buf)) - mu) / sigma
                z_str = round(z, 2)

                # --- EVALUATION STRATEGIQUE : uniquement en fin de seance (logique swing) ---
                if in_decision_window(pair.country, now_utc):
                    trade_signal = strategy.evaluate_signal(pair.id, z, pa, pb, current_equity, sigma=sigma)

                    if trade_signal["action"] in ["OPEN", "CLOSE", "BLOCKED"]:
                        alerts.append((pair, ratio, premium, z, trade_signal, pa, pb))

            rows.append([now, pair.id, pair.a, pair.b,
                         round(pa, 4), round(pb, 4), round(ratio, 6),
                         round(premium, 3), z_str])

        append_csv(LOG_PATH, rows)

        if closed_markets > 0:
            log.info("Cycle : %d paires ouvertes, %d marches fermes, %d sans prix, %d signaux/alertes.",
                     len(rows), closed_markets, len(missing), len(alerts))
        else:
            log.info("Cycle : %d paires cotees, %d sans prix, %d signaux/alertes.",
                     len(rows), len(missing), len(alerts))
        
        if missing:
            log.debug("Sans prix : %s", ", ".join(missing))
        if stale_legs:
            log.debug("Jambes desynchronisees ou prix perimes (ignorees) : %s", ", ".join(stale_legs))

        # --- TRAITEMENT DES SIGNAUX PAR LE BROKER ---
        for pair, ratio, premium, z, trade_signal, pa, pb in sorted(alerts, key=lambda x: -abs(x[3])):
            action = trade_signal["action"]
            
            if action == "OPEN":
                direction = trade_signal["direction"]
                capital = trade_signal["capital_alloue"]
                
                # Tentative d'execution aupres du courtier
                success = broker.open_position(
                    pair_id=pair.id, 
                    direction=direction, 
                    allocated_capital=capital, 
                    leverage=strategy.risk_manager.leverage, 
                    price_a=pa, 
                    price_b=pb
                )
                if success:
                    # Synchronisation du RiskManager
                    strategy.risk_manager.register_position(pair.id, capital, direction)
                    log.warning(f"[EXECUTION] {direction} sur {pair.id} | Z={z:.2f} | A:{pa} B:{pb}")
            
            elif action == "CLOSE":
                broker.close_position(pair.id, pa, pb)
                strategy.risk_manager.close_position(pair.id)
                log.warning(f"[EXECUTION] TAKE PROFIT sur {pair.id} | Z={z:.2f}")
            
            elif action == "BLOCKED":
                log.warning(f"[BLOCKED] Signal valide sur {pair.id} (Z={z:.2f}) mais limite de risque atteinte.")

        # --- BILAN ET APPEL DE MARGE ---
        status = broker.get_portfolio_status()
        log.info(f"[PORTFOLIO] Valeur: {status['valeur_totale']}$ | Cash: {status['cash_disponible']}$ | PnL Latent: {status['pnl_latent']}$ | Pos: {status['positions_ouvertes']}")

        if strategy.risk_manager.check_margin_call(status["valeur_totale"], status["exposition_totale"]):
            log.error("LIQUIDATION D'URGENCE DECLENCHEE (MARGIN CALL). Fermeture forcee de toutes les positions.")
            
            for pid in list(broker.positions.keys()):
                p = next((x for x in pairs if x.id == pid), None)
                if p:
                    cl_pa = prices.get(p.a)
                    cl_pb = prices.get(p.b)
                    if cl_pa and cl_pb:
                        broker.close_position(pid, cl_pa, cl_pb)
                        strategy.risk_manager.close_position(pid)
                        log.critical(f"[LIQUIDATION] Position {pid} fermee aux prix du marche.")

        # Enregistrement du Mark-to-Market et de l'etat des finances dans le fichier JSON
        broker.save_portfolio_state()

        # --- ENVOI DU RAPPORT QUOTIDIEN (Apres 16h00 NY) ---
        now_ny = datetime.now(ZoneInfo("America/New_York"))
        if now_ny.hour >= 16 and last_report_date != now_ny.date():
            log.info("[MAILER] Cloture de la session US. Envoi du rapport quotidien...")
            mailer.send_daily_report(broker.portfolio_json, broker.transactions_csv)
            last_report_date = now_ny.date()

        elapsed = time.time() - cycle_start
        sleep_time = POLL_INTERVAL * 5 if closed_markets == len(pairs) else POLL_INTERVAL
        time.sleep(max(1.0, sleep_time - elapsed))

    log.info("Arrete.")


if __name__ == "__main__":
    log.info("Demarrage du suivi de spreads dual-class (source : yfinance).")
    log.info("Intervalle %ds | fenetre %d j | seuil z %.1f | univers '%s' | liquidite >= '%s'",
             POLL_INTERVAL, ZSCORE_WINDOW, ZSCORE_ALERT, UNIVERSE, MIN_LIQUIDITY)

    # 0. Initialisation et envoi de l'email de demarrage
    mailer = ReportMailer()
    mailer.send_startup_email()

    pairs = load_pairs(JSON_PATH)
    log.info("%d paires chargees.", len(pairs))

    # 1. Initialisation du repertoire memoire et de la base de donnees SQLite
    memory_dir = os.path.join(CURRENT_DIR, "memory")
    os.makedirs(memory_dir, exist_ok=True)
    db_path = os.path.join(memory_dir, "spreads.db")
    db_manager = IndicatorManager(db_path)

    # 2. Initialisation des limites de risque (90% max, 10 positions, levier 2.5x, 15% maintien)
    risk_manager = RiskManager(max_exposure_pct=0.90, positions_limit=10, leverage=2.5, maintenance_margin_pct=0.15)
    
    # 3. Initialisation de la strategie
    strategy = DualClassArbitrage(risk_manager=risk_manager, z_entry=ZSCORE_ALERT, z_exit=0.0,
                                  fee_rate=FEE_RATE, annual_borrow_rate=ANNUAL_BORROW_RATE)

    # 4. Initialisation du Paper Broker et des chemins de Logs
    logs_dir = os.path.join(CURRENT_DIR, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    transactions_path = os.path.join(logs_dir, "transactions.csv")
    portfolio_path = os.path.join(logs_dir, "portfolio_state.json")

    broker = PaperBroker(
        initial_capital=10000.0, 
        fee_rate=FEE_RATE,
        annual_borrow_rate=ANNUAL_BORROW_RATE,
        transactions_csv=transactions_path,
        portfolio_json=portfolio_path
    )

    build_baseline(pairs)
    pairs = filter_viable_pairs(pairs, strategy)
    run(pairs, db_manager, strategy, broker, mailer)