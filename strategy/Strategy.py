import logging
import time
from .Risks import RiskManager

log = logging.getLogger("strategy")


class DualClassArbitrage:
    """
    Moteur de generation de signaux d'arbitrage statistique (swing).
    Parametres optimises (backtest) : Z-Entry = 1.5, Window = 15 jours.

    Corrections par rapport a la version precedente :
      - Filtre de rentabilite base sur les COUTS REELS (frais, slippage, emprunt)
        et non sur un seuil fixe : on n'entre que si l'ecart a resorber
        (|z| * sigma) vaut au moins `edge_multiple` fois le seuil de rentabilite.
      - sigma est OBLIGATOIRE a l'entree (sans lui, pas de trade).
      - Detention minimale exprimee en heures (swing) et non en minutes.
      - `is_pair_viable` : decide si une paire peut un jour etre rentable
        (sigma trop faible => z requis irrealiste => paire exclue).
    """

    def __init__(self, risk_manager: RiskManager, z_entry=1.5, z_exit=0.0,
                 cooldown_hours=24, min_hold_hours=20,
                 fee_rate=0.001, avg_slippage=0.0006, annual_borrow_rate=0.04,
                 expected_hold_days=10, edge_multiple=1.5, z_max_viable=3.0):
        self.z_entry = z_entry
        self.z_exit = z_exit
        self.risk_manager = risk_manager

        # --- Modele de couts (doit rester coherent avec PaperBroker) ---
        self.fee_rate = fee_rate                    # frais par execution, sur l'exposition totale
        self.avg_slippage = avg_slippage            # slippage moyen par jambe et par execution
        self.annual_borrow_rate = annual_borrow_rate
        self.expected_hold_days = expected_hold_days
        self.edge_multiple = edge_multiple          # marge de securite sur le seuil de rentabilite
        self.z_max_viable = z_max_viable            # au-dela, la paire est jugee non exploitable

        # Cooldown : Temps de pause (en secondes) apres la fermeture d'une paire
        self.cooldown_seconds = cooldown_hours * 3600
        self.last_closed = {}  # {pair_id: timestamp_de_fermeture}

        # Hold Period : detention minimale (swing : on ne ressort pas dans le bruit)
        self.min_hold_seconds = min_hold_hours * 3600
        self.last_opened = {}  # {pair_id: timestamp_d_ouverture}

    # ------------------------------------------------------------------
    # Modele de rentabilite
    # ------------------------------------------------------------------
    def breakeven_pct(self):
        """
        Mouvement minimal du log-ratio (en %) pour couvrir un aller-retour complet.

        Exposition totale E = 2N (N = notionnel d'une jambe), gain = N * variation du ratio.
          frais     : 2 executions * fee_rate * E          = 4 * fee_rate * N
          slippage  : 4 executions (2 jambes x 2) * slip * N = 4 * avg_slippage * N
          emprunt   : jambe short, N * taux * duree
        """
        fees = 4.0 * self.fee_rate
        slippage = 4.0 * self.avg_slippage
        borrow = self.annual_borrow_rate * self.expected_hold_days / 365.0
        return 100.0 * (fees + slippage + borrow)

    @property
    def min_edge_pct(self):
        """Ecart minimal a resorber (en % du ratio) pour justifier une entree."""
        return self.edge_multiple * self.breakeven_pct()

    def required_z(self, sigma):
        """Z-score d'entree effectif pour une paire : max(z_entry, ecart minimal / sigma)."""
        if not sigma or sigma <= 0:
            return float("inf")
        return max(self.z_entry, (self.min_edge_pct / 100.0) / sigma)

    def is_pair_viable(self, sigma):
        """Renvoie (viable, raison). Une paire est exploitable si le z requis reste realiste."""
        if not sigma or sigma <= 0:
            return False, "sigma invalide"
        rz = self.required_z(sigma)
        if rz > self.z_max_viable:
            return False, (f"sigma={sigma * 100:.2f}% : il faudrait z>={rz:.1f} "
                           f"pour couvrir les couts (seuil {self.min_edge_pct:.2f}% d'ecart)")
        return True, f"z requis {rz:.2f}"

    # ------------------------------------------------------------------
    # Signaux
    # ------------------------------------------------------------------
    def evaluate_signal(self, pair_id, current_z_score, price_a, price_b, current_equity, sigma=None):
        """
        Analyse le Z-Score et coordonne l'ouverture/fermeture avec le Risk Manager.
        `sigma` (ecart-type du log-ratio de la paire) est requis pour toute entree.
        """
        if current_z_score == "":
            return {"action": "NONE", "pair": pair_id}

        z = float(current_z_score)

        # 1. VERIFICATION DE SORTIE (Take Profit par Mean Reversion)
        if pair_id in self.risk_manager.open_positions:
            direction = self.risk_manager.open_positions[pair_id]['direction']

            # Detention minimale : on ne ressort pas dans le bruit intraday
            open_time = self.last_opened.get(pair_id, 0)
            if (time.time() - open_time) < self.min_hold_seconds:
                return {"action": "HOLD", "pair": pair_id}

            # Le z-score a franchi la ligne de sortie : l'anomalie s'est resorbee
            if (direction == 'LONG_SPREAD' and z >= self.z_exit) or \
               (direction == 'SHORT_SPREAD' and z <= self.z_exit):

                log.info(f"[STRATEGY] Signal TAKE PROFIT (Mean Reversion) pour {pair_id} a Z={z:.2f}.")
                self.last_closed[pair_id] = time.time()
                return {"action": "CLOSE", "pair": pair_id}

            return {"action": "HOLD", "pair": pair_id}

        # 2. VERIFICATION DU COOLDOWN (Anti-Whipsaw)
        if pair_id in self.last_closed:
            elapsed_since_close = time.time() - self.last_closed[pair_id]
            if elapsed_since_close < self.cooldown_seconds:
                return {"action": "NONE", "pair": pair_id}

        # 3. VERIFICATION D'ENTREE
        if abs(z) >= self.z_entry:

            # Filtre de rentabilite : sans sigma on ne peut pas chiffrer le gain attendu
            if sigma is None or sigma <= 0:
                log.debug(f"[STRATEGY] Rejet {pair_id}: sigma indisponible, gain attendu non chiffrable.")
                return {"action": "NONE", "pair": pair_id}

            edge_pct = abs(z * sigma) * 100  # ecart a resorber, en % du ratio
            if edge_pct < self.min_edge_pct:
                log.debug(f"[STRATEGY] Rejet {pair_id}: Z={z:.2f} valide mais ecart {edge_pct:.2f}% "
                          f"< {self.min_edge_pct:.2f}% (couts {self.breakeven_pct():.2f}% x {self.edge_multiple}).")
                return {"action": "NONE", "pair": pair_id}

            direction = "LONG_SPREAD" if z < -self.z_entry else "SHORT_SPREAD"

            if self.risk_manager.can_open_position(pair_id):
                base_cap, lev_exp = self.risk_manager.calculate_position_size(current_equity)
                self.last_opened[pair_id] = time.time()

                log.info(f"[STRATEGY] Ordre {direction} valide sur {pair_id} "
                         f"(Z={z:.2f}, ecart {edge_pct:.2f}% vs couts {self.breakeven_pct():.2f}%).")
                return {
                    "action": "OPEN",
                    "direction": direction,
                    "pair": pair_id,
                    "capital_alloue": base_cap,
                    "exposition_marche": lev_exp,
                    "prix_a": price_a,
                    "prix_b": price_b
                }
            else:
                return {"action": "BLOCKED", "pair": pair_id}

        return {"action": "NONE", "pair": pair_id}