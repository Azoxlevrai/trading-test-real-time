import logging

log = logging.getLogger("risks")

class RiskManager:
    """
    Gestionnaire de risques et de dimensionnement de position dynamique.
    Objectif : Maintenir 10% de liquidites, equirepartir le capital sur 10 positions maximum,
    et surveiller le seuil de liquidation (Margin Call).
    """
    def __init__(self, max_exposure_pct=0.90, positions_limit=10, leverage=2.5, maintenance_margin_pct=0.15):
        self.max_exposure_pct = max_exposure_pct
        self.positions_limit = positions_limit
        self.leverage = leverage
        # Le courtier exige un minimum de 15% de l'exposition totale en capital
        self.maintenance_margin_pct = maintenance_margin_pct 
        
        # Allocation cible de 9% de la valeur liquidative par position
        self.allocation_per_trade = self.max_exposure_pct / self.positions_limit 

        self.open_positions = {}

    def can_open_position(self, pair_id):
        """Verifie si le portefeuille peut accepter un nouveau trade."""
        if pair_id in self.open_positions:
            log.debug(f"[RISK] Rejet : Position deja ouverte pour {pair_id}.")
            return False
        
        if len(self.open_positions) >= self.positions_limit:
            log.warning(f"[RISK] BLOCAGE : Limite de {self.positions_limit} positions atteinte. Rejet du trade sur {pair_id}.")
            return False
        
        return True

    def calculate_position_size(self, current_equity):
        """
        Dimensionnement dynamique : la taille de la position s'ajuste au capital reel disponible.
        Si le compte passe de 10 000$ a 6 000$, l'allocation passe de 900$ a 540$ par position.
        """
        base_capital = current_equity * self.allocation_per_trade
        leveraged_exposure = base_capital * self.leverage
        return base_capital, leveraged_exposure

    def register_position(self, pair_id, base_capital, direction):
        """Verrouille le capital pour une nouvelle position."""
        self.open_positions[pair_id] = {'capital': base_capital, 'direction': direction}
        exposure_pct = (len(self.open_positions) * self.allocation_per_trade) * 100
        log.info(f"[RISK] Allocation de {base_capital:.2f}$ sur {pair_id}. Portefeuille investi a {exposure_pct:.1f}% ({len(self.open_positions)}/{self.positions_limit}).")

    def close_position(self, pair_id):
        """Libere le capital lors d'une cloture."""
        if pair_id in self.open_positions:
            del self.open_positions[pair_id]
            exposure_pct = (len(self.open_positions) * self.allocation_per_trade) * 100
            log.info(f"[RISK] Cloture de {pair_id} et liberation de la marge. Portefeuille investi a {exposure_pct:.1f}% ({len(self.open_positions)}/{self.positions_limit}).")

    def check_margin_call(self, current_equity, total_leveraged_exposure):
        """
        Disjoncteur de survie : declenche la liquidation si l'equity ne couvre plus
        le seuil de maintien exigé pour le levier.
        """
        if total_leveraged_exposure <= 0:
            return False
            
        required_margin = total_leveraged_exposure * self.maintenance_margin_pct
        if current_equity <= required_margin:
            log.error(f"[RISK] MARGIN CALL ! Equity ({current_equity:.2f}$) sous la marge de maintien ({required_margin:.2f}$). Liquidation imminente.")
            return True
        return False