import logging
import random
import time
import csv
import json
import os
from datetime import datetime, timezone

log = logging.getLogger("broker")

class PaperBroker:
    """
    Simulateur d'execution de courtage (Order Management System).
    Integre le slippage, les frais d'execution, et les frais d'emprunt (Borrow Fees) deduits en temps reel.
    Gere la journalisation CSV des transactions et l'etat JSON du portefeuille.
    """
    def __init__(self, initial_capital=10000.0, fee_rate=0.001, annual_borrow_rate=0.04, 
                 transactions_csv="transactions.csv", portfolio_json="portfolio.json"):
        self.initial_capital = initial_capital
        self.cash = initial_capital
        self.fee_rate = fee_rate
        self.annual_borrow_rate = annual_borrow_rate # 4% par an sur la jambe short
        self.positions = {}
        self.total_fees_paid = 0.0
        self.total_realized_pnl = 0.0
        
        self.transactions_csv = transactions_csv
        self.portfolio_json = portfolio_json
        
        # Initialisation du fichier CSV avec les en-tetes si inexistant
        if not os.path.exists(self.transactions_csv):
            os.makedirs(os.path.dirname(self.transactions_csv), exist_ok=True)
            with open(self.transactions_csv, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(["timestamp", "pair_id", "action", "direction", "price_a", "price_b", 
                                 "allocated_capital", "leverage", "fees", "borrow_fees", "realized_pnl"])

    def _log_transaction(self, pair_id, action, direction, price_a, price_b, allocated_capital, leverage, fees, borrow_fees=0.0, realized_pnl=0.0):
        """Enregistre chaque trade dans le fichier CSV."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with open(self.transactions_csv, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow([
                now, pair_id, action, direction, 
                round(price_a, 4), round(price_b, 4), 
                round(allocated_capital, 2), leverage, 
                round(fees, 2), round(borrow_fees, 2), round(realized_pnl, 2)
            ])

    def save_portfolio_state(self):
        """Enregistre l'etat complet des finances et des positions dans le fichier JSON."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        status = self.get_portfolio_status()
        
        state = {
            "last_update": now,
            "metrics": {
                "initial_capital": self.initial_capital,
                "cash_disponible": status["cash_disponible"],
                "capital_bloque": status["capital_bloque"],
                "pnl_latent": status["pnl_latent"],
                "pnl_realise_total": round(self.total_realized_pnl, 2),
                "valeur_totale": status["valeur_totale"],
                "exposition_totale": status["exposition_totale"],
                "frais_totaux_payes": status["frais_totaux_payes"]
            },
            "open_positions": {}
        }

        for pid, p in self.positions.items():
            state["open_positions"][pid] = {
                "direction": p["direction"],
                "allocated_capital": round(p["allocated_capital"], 2),
                "leverage": p["leverage"],
                "unrealized_pnl": round(p["unrealized_pnl"], 2),
                "accumulated_borrow_fees": round(p["accumulated_borrow_fees"], 2)
            }

        os.makedirs(os.path.dirname(self.portfolio_json), exist_ok=True)
        with open(self.portfolio_json, 'w', encoding='utf-8') as f:
            json.dump(state, f, indent=4)

    def _apply_slippage(self, price, action):
        """Simule un slippage realiste (toujours un malus)."""
        penalty_pct = random.uniform(0.0002, 0.0010)
        if action == "BUY":
            return price * (1 + penalty_pct)
        elif action == "SELL":
            return price * (1 - penalty_pct)
        return price

    def open_position(self, pair_id, direction, allocated_capital, leverage, price_a, price_b):
        """Execute l'achat et la vente a decouvert."""
        if pair_id in self.positions:
            log.warning(f"[BROKER] Position deja existante pour {pair_id}.")
            return False

        total_exposure = allocated_capital * leverage
        exposure_per_leg = total_exposure / 2.0

        trade_fees = total_exposure * self.fee_rate
        self.cash -= trade_fees
        self.total_fees_paid += trade_fees

        if direction == "LONG_SPREAD":
            exec_price_a = self._apply_slippage(price_a, "BUY")
            exec_price_b = self._apply_slippage(price_b, "SELL")
            qty_a = exposure_per_leg / exec_price_a
            qty_b = exposure_per_leg / exec_price_b
        else:
            exec_price_a = self._apply_slippage(price_a, "SELL")
            exec_price_b = self._apply_slippage(price_b, "BUY")
            qty_a = exposure_per_leg / exec_price_a
            qty_b = exposure_per_leg / exec_price_b

        self.positions[pair_id] = {
            "direction": direction,
            "allocated_capital": allocated_capital,
            "leverage": leverage,
            "qty_a": qty_a,
            "qty_b": qty_b,
            "entry_price_a": exec_price_a,
            "entry_price_b": exec_price_b,
            "entry_fees": trade_fees,
            "unrealized_pnl": 0.0,
            "last_fee_timestamp": time.time(),
            "accumulated_borrow_fees": 0.0
        }

        self.cash -= allocated_capital
        
        # Enregistrement de la transaction
        self._log_transaction(pair_id, "OPEN", direction, exec_price_a, exec_price_b, allocated_capital, leverage, trade_fees)
        
        log.info(f"[BROKER] EXECUTE OPEN {direction} sur {pair_id}. Frais exec: {trade_fees:.2f}$. Slippage applique.")
        return True

    def update_market_prices(self, pair_id, current_price_a, current_price_b):
        """Recalcule le PnL et deduit les frais d'emprunt a chaque cycle."""
        if pair_id not in self.positions:
            return

        pos = self.positions[pair_id]
        current_time = time.time()
        
        # --- 1. CALCUL DES FRAIS D'EMPRUNT EN TEMPS REEL ---
        time_elapsed_sec = current_time - pos["last_fee_timestamp"]
        years_elapsed = time_elapsed_sec / (365.0 * 24.0 * 3600.0)
        
        if pos["direction"] == "LONG_SPREAD":
            current_short_value = pos["qty_b"] * current_price_b
        else:
            current_short_value = pos["qty_a"] * current_price_a
            
        borrow_fee = current_short_value * self.annual_borrow_rate * years_elapsed
        pos["accumulated_borrow_fees"] += borrow_fee
        self.total_fees_paid += borrow_fee
        self.cash -= borrow_fee  # Prelevement continu sur le cash
        pos["last_fee_timestamp"] = current_time

        # --- 2. CALCUL DU PNL (MARK-TO-MARKET) ---
        current_value_a = pos["qty_a"] * current_price_a
        current_value_b = pos["qty_b"] * current_price_b
        
        cost_a = pos["qty_a"] * pos["entry_price_a"]
        cost_b = pos["qty_b"] * pos["entry_price_b"]

        if pos["direction"] == "LONG_SPREAD":
            pnl_a = current_value_a - cost_a
            pnl_b = cost_b - current_value_b 
        else:
            pnl_a = cost_a - current_value_a
            pnl_b = current_value_b - cost_b

        pos["unrealized_pnl"] = (pnl_a + pnl_b)

    def close_position(self, pair_id, price_a, price_b):
        """Cloture de l'ordre."""
        if pair_id not in self.positions:
            return

        pos = self.positions[pair_id]
        
        if pos["direction"] == "LONG_SPREAD":
            exec_price_a = self._apply_slippage(price_a, "SELL")
            exec_price_b = self._apply_slippage(price_b, "BUY")
        else:
            exec_price_a = self._apply_slippage(price_a, "BUY")
            exec_price_b = self._apply_slippage(price_b, "SELL")

        self.update_market_prices(pair_id, exec_price_a, exec_price_b)
        final_gross_pnl = pos["unrealized_pnl"]
        borrow_fees = pos["accumulated_borrow_fees"]
        entry_fees = pos.get("entry_fees", 0.0)

        exit_exposure = (pos["qty_a"] * exec_price_a) + (pos["qty_b"] * exec_price_b)
        trade_fees = exit_exposure * self.fee_rate
        self.cash -= trade_fees
        self.total_fees_paid += trade_fees

        self.cash += pos["allocated_capital"] + final_gross_pnl
        
        # Calcul du PnL Net (Gain brut - Frais de sortie - Frais d'entree - Frais d'emprunt)
        net_pnl = final_gross_pnl - trade_fees - entry_fees - borrow_fees
        self.total_realized_pnl += net_pnl
        
        # Enregistrement de la transaction avec le PnL Net
        self._log_transaction(pair_id, "CLOSE", pos["direction"], exec_price_a, exec_price_b, 
                              pos["allocated_capital"], pos["leverage"], trade_fees, borrow_fees, net_pnl)
        
        log.info(f"[BROKER] EXECUTE CLOSE sur {pair_id}. PnL Net: {net_pnl:.2f}$ (Brut: {final_gross_pnl:.2f}$ | Frais totaux: {(entry_fees + trade_fees + borrow_fees):.2f}$).")
        
        del self.positions[pair_id]
        return net_pnl

    def get_portfolio_status(self):
        """Etat global incluant l'exposition et le PnL latent."""
        unrealized_pnl = sum(p["unrealized_pnl"] for p in self.positions.values())
        locked_capital = sum(p["allocated_capital"] for p in self.positions.values())
        total_equity = self.cash + locked_capital + unrealized_pnl
        
        total_exposure = sum((p["allocated_capital"] * p["leverage"]) for p in self.positions.values())

        return {
            "cash_disponible": round(self.cash, 2),
            "capital_bloque": round(locked_capital, 2),
            "pnl_latent": round(unrealized_pnl, 2),
            "valeur_totale": round(total_equity, 2),
            "exposition_totale": round(total_exposure, 2),
            "frais_totaux_payes": round(self.total_fees_paid, 2),
            "positions_ouvertes": len(self.positions)
        }