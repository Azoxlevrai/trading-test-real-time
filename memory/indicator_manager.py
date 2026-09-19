import sqlite3
import os
import math
from datetime import datetime, timedelta, timezone
import pandas as pd

class IndicatorManager:
    """
    Gestionnaire de mémoire sur disque pour le bot d'arbitrage.
    Utilise SQLite pour stocker l'historique des spreads sans saturer la RAM.
    """

    def __init__(self, db_filename="spread_history.db"):
        # Le fichier de base de données sera stocké physiquement dans le dossier 'memory'
        self.current_dir = os.path.dirname(os.path.abspath(__file__))
        self.db_path = os.path.join(self.current_dir, db_filename)
        self._init_database()

    def _init_database(self):
        """Crée la table et les index sur le disque si elle n'existe pas."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS spread_ticks (
                    pair_id TEXT,
                    timestamp DATETIME,
                    price_a REAL,
                    price_b REAL,
                    ratio REAL
                )
            """)
            # L'index permet des requêtes ultra-rapides sur le disque même avec des millions de lignes
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_pair_time ON spread_ticks(pair_id, timestamp)")
            conn.commit()

    def insert_tick(self, pair_id: str, price_a: float, price_b: float, ratio: float, timestamp: str = None):
        """Écrit un nouveau point de donnée directement sur le disque dur."""
        if timestamp is None:
            timestamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO spread_ticks (pair_id, timestamp, price_a, price_b, ratio) VALUES (?, ?, ?, ?, ?)",
                (pair_id, timestamp, price_a, price_b, ratio)
            )

    def get_rolling_stats(self, pair_id: str, window_days: int):
        """
        Interroge le disque dur pour récupérer uniquement les données de la fenêtre glissante,
        puis calcule la moyenne (mu) et l'écart-type (sigma) en mémoire vive.
        """
        # Définition de la limite de temps (ex: il y a 30 jours)
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
        
        with sqlite3.connect(self.db_path) as conn:
            # On ne charge en RAM que les données de la période requise
            query = "SELECT ratio FROM spread_ticks WHERE pair_id = ? AND timestamp >= ?"
            df = pd.read_sql_query(query, conn, params=(pair_id, cutoff_date))
        
        # S'il n'y a pas assez de données pour faire des statistiques fiables (min 30 points)
        if len(df) < 30:
            return None
        
        # Passage au log-ratio (comme dans ton algorithme de recherche)
        log_ratios = df['ratio'].apply(math.log)
        
        mu = float(log_ratios.mean())
        sigma = float(log_ratios.std(ddof=1))
        
        return {"mu": mu, "sigma": sigma, "count": len(df)}

    def purge_old_data(self, window_days: int):
        """
        Fonction de maintenance : supprime les données obsolètes du disque pour éviter 
        que le fichier .db ne grossisse indéfiniment. À appeler une fois par jour.
        """
        # On garde une marge de sécurité de 5 jours de plus que la fenêtre
        safe_cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days + 5)).isoformat()
        
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM spread_ticks WHERE timestamp < ?", (safe_cutoff,))
            # VACUUM permet de défragmenter et récupérer l'espace disque physique
            conn.execute("VACUUM")