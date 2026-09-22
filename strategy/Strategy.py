import logging
import time
from .Risks import RiskManager

log = logging.getLogger("strategy")

class DualClassArbitrage:
    """
    Moteur de generation de signaux d'arbitrage statistique.
    Parametres optimises : Z-Entry = 1.5, Window = 15.
    Integre un systeme anti-whipsaw (Cooldown) et une detention minimale (Hold Period).
    """
    def __init__(self, risk_manager: RiskManager, z_entry=1.5, z_exit=0.0, cooldown_hours=24, min_hold_minutes=15):
        self.z_entry = z_entry
        self.z_exit = z_exit
        self.risk_manager = risk_manager
        
        # Cooldown : Temps de pause (en secondes) apres la fermeture d'une paire
        self.cooldown_seconds = cooldown_hours * 3600
        self.last_closed = {}  # Dictionnaire {pair_id: timestamp_de_fermeture}
        
        # Hold Period : Temps minimum de detention pour eviter le bruit (Bid/Ask bounce)
        self.min_hold_seconds = min_hold_minutes * 60
        self.last_opened = {}  # Dictionnaire {pair_id: timestamp_d_ouverture}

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
            
            # Blocage de la sortie si la position est trop recente (lissage du bruit)
            open_time = self.last_opened.get(pair_id, 0)
            if (time.time() - open_time) < self.min_hold_seconds:
                return {"action": "HOLD", "pair": pair_id}
            
            # Si le z-score franchit strictement la ligne 0, l'anomalie s'est resorbee
            if (direction == 'LONG_SPREAD' and z >= self.z_exit) or \
               (direction == 'SHORT_SPREAD' and z <= self.z_exit):
                
                log.info(f"[STRATEGY] Signal TAKE PROFIT (Mean Reversion) pour {pair_id} a Z={z:.2f}.")
                
                # Enregistrement du timestamp de fermeture pour declencher le cooldown
                self.last_closed[pair_id] = time.time()
                return {"action": "CLOSE", "pair": pair_id}
            
            return {"action": "HOLD", "pair": pair_id}

        # 2. VERIFICATION DU COOLDOWN (Anti-Whipsaw)
        if pair_id in self.last_closed:
            elapsed_since_close = time.time() - self.last_closed[pair_id]
            if elapsed_since_close < self.cooldown_seconds:
                # La paire est gelee, on bloque la reouverture immediate
                return {"action": "NONE", "pair": pair_id}

        # 3. VERIFICATION D'ENTREE
        if abs(z) >= self.z_entry:
            direction = "LONG_SPREAD" if z < -self.z_entry else "SHORT_SPREAD"
            
            # Consultation du gestionnaire de risques
            if self.risk_manager.can_open_position(pair_id):
                # Dimensionnement base sur la valeur liquidative reelle
                base_cap, lev_exp = self.risk_manager.calculate_position_size(current_equity)
                
                # On marque le timestamp d'ouverture pour la regle de detention minimale
                self.last_opened[pair_id] = time.time()
                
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