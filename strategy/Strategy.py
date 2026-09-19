import logging
from .Risks import RiskManager

log = logging.getLogger("strategy")

class DualClassArbitrage:
    """
    Moteur de generation de signaux d'arbitrage statistique.
    Parametres optimises : Z-Entry = 1.5, Window = 15.
    """
    def __init__(self, risk_manager: RiskManager, z_entry=1.5, z_exit=0.0):
        self.z_entry = z_entry
        self.z_exit = z_exit
        self.risk_manager = risk_manager

    def evaluate_signal(self, pair_id, current_z_score, price_a, price_b, current_equity):
        """
        Analyse le Z-Score en temps reel et coordonne l'ouverture/fermeture 
        avec le Risk Manager et le capital dynamique.
        """
        if current_z_score == "":
            return {"action": "NONE", "pair": pair_id}
            
        z = float(current_z_score)

        # 1. VERIFICATION DE SORTIE (Take Profit par Mean Reversion)
        if pair_id in self.risk_manager.open_positions:
            direction = self.risk_manager.open_positions[pair_id]['direction']
            
            # Si le z-score traverse 0, l'anomalie s'est resorbee
            if (direction == 'LONG_SPREAD' and z >= self.z_exit) or \
               (direction == 'SHORT_SPREAD' and z <= self.z_exit) or \
               abs(z) <= 0.1:  # Marge de securite proche de zero
                log.info(f"[STRATEGY] Signal TAKE PROFIT (Mean Reversion) pour {pair_id} a Z={z:.2f}.")
                return {"action": "CLOSE", "pair": pair_id}
            
            return {"action": "HOLD", "pair": pair_id}

        # 2. VERIFICATION D'ENTREE
        if abs(z) >= self.z_entry:
            direction = "LONG_SPREAD" if z < -self.z_entry else "SHORT_SPREAD"
            
            # Consultation du gestionnaire de risques
            if self.risk_manager.can_open_position(pair_id):
                # Dimensionnement base sur la valeur liquidative reelle
                base_cap, lev_exp = self.risk_manager.calculate_position_size(current_equity)
                
                log.info(f"[STRATEGY] Ordre {direction} valide sur {pair_id} (Z={z:.2f}).")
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