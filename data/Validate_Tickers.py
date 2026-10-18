"""
Validation des tickers de Tracked_Stocks.json contre Yahoo Finance.

A lancer AVANT toute utilisation en production. Les tickers du fichier ont
ete etablis a partir de la structure capitalistique des societes, pas
verifies en ligne : certains ont pu changer (fusions, scissions, radiations)
ou ne pas correspondre a la convention Yahoo.

Le script signale pour chaque paire :
  - les tickers sans donnees ;
  - les jambes dont l'historique ne se recouvre pas ;
  - le volume median, pour confirmer le champ "liquidity" ;
  - la prime moyenne et sa volatilite, pour reperer les paires reellement
    mean-reverting ;
  - la VIABILITE apres frais : sigma roulant (meme fenetre que le bot) compare
    au seuil de rentabilite de la strategie. Une paire dont le sigma est trop
    faible ne peut pas etre rentable (cas Volvo / Berkshire).

Usage :
    python data/validate_tickers.py
    python data/validate_tickers.py --fix   # ecrit Tracked_Stocks.clean.json
"""

import argparse
import json
import math
import os
import sys
from datetime import date

import pandas as pd
import yfinance as yf

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(CURRENT_DIR))   # racine du projet (imports strategy.*)

from strategy.Risks import RiskManager                      # noqa: E402
from strategy.Strategy import DualClassArbitrage            # noqa: E402

JSON_PATH = os.path.join(CURRENT_DIR, "Tracked_Stocks.json")
CLEAN_PATH = os.path.join(CURRENT_DIR, "Tracked_Stocks.clean.json")

# A garder identique a ZSCORE_WINDOW de Market_Stream.py
WINDOW = 15

PERIOD = "1y"
BATCH = 40


def batched(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def download(tickers):
    """Renvoie (closes, volumes) indexes par date, colonnes = tickers."""
    closes, volumes = {}, {}
    for chunk in batched(tickers, BATCH):
        data = yf.download(
            tickers=chunk, period=PERIOD, interval="1d",
            group_by="ticker", auto_adjust=False, progress=False, threads=True,
        )
        if data is None or data.empty:
            continue
        if isinstance(data.columns, pd.MultiIndex):
            for tkr in chunk:
                if (tkr, "Close") in data.columns:
                    closes[tkr] = data[(tkr, "Close")]
                if (tkr, "Volume") in data.columns:
                    volumes[tkr] = data[(tkr, "Volume")]
        elif len(chunk) == 1:
            closes[chunk[0]] = data["Close"]
            volumes[chunk[0]] = data["Volume"]
    return pd.DataFrame(closes), pd.DataFrame(volumes)


def _retire(pair, reason):
    return {
        "id": pair["id"],
        "leg_a": pair["leg_a"]["ticker"],
        "leg_b": pair["leg_b"]["ticker"],
        "date": date.today().isoformat(),
        "raison": reason,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fix", action="store_true",
                        help="ecrire un fichier nettoye sans les paires invalides")
    args = parser.parse_args()

    with open(JSON_PATH, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    pairs = doc["pairs"] if isinstance(doc, dict) else doc

    tickers = sorted({leg["ticker"] for p in pairs for leg in (p["leg_a"], p["leg_b"])})
    print(f"Validation de {len(pairs)} paires / {len(tickers)} tickers sur {PERIOD}...\n")

    closes, volumes = download(tickers)
    if closes.empty:
        print("ERREUR : aucune donnee recuperee. Yahoo bloque (429 ?) ou reseau indisponible.")
        sys.exit(1)

    # Memes parametres de couts que le bot (valeurs par defaut de la strategie)
    strategy = DualClassArbitrage(RiskManager())
    print(f"Seuil de rentabilite : {strategy.breakeven_pct():.2f}% du ratio | "
          f"ecart minimal a l'entree : {strategy.min_edge_pct:.2f}% | z max exploitable : {strategy.z_max_viable}\n")

    ok, ko = [], []
    viable_pairs, retired = [], []
    rows = []

    for p in pairs:
        a, b = p["leg_a"]["ticker"], p["leg_b"]["ticker"]
        factor = float(p.get("ratio", 1))

        problems = [t for t in (a, b) if t not in closes.columns or closes[t].dropna().empty]
        if problems:
            ko.append(p["id"])
            retired.append(_retire(p, f"tickers sans donnees Yahoo : {', '.join(problems)}"))
            print(f"  [KO]  {p['id']:<24} tickers sans donnees : {', '.join(problems)}")
            continue

        joint = pd.concat([closes[a], closes[b]], axis=1).dropna()
        if len(joint) < 60:
            ko.append(p["id"])
            retired.append(_retire(p, f"seulement {len(joint)} seances communes"))
            print(f"  [KO]  {p['id']:<24} seulement {len(joint)} seances communes")
            continue

        ratio = joint.iloc[:, 0] / (joint.iloc[:, 1] * factor)
        ratio = ratio[(ratio > 0) & ratio.notna()]
        premium = (ratio - 1) * 100
        log_ratio = ratio.apply(math.log)

        vol_a = float(volumes[a].dropna().median()) if a in volumes else 0.0
        vol_b = float(volumes[b].dropna().median()) if b in volumes else 0.0
        thin = min(vol_a, vol_b)

        # Sigma roulant (comme le bot) : mediane sur l'annee
        roll = log_ratio.rolling(WINDOW).std(ddof=1).dropna()
        sig_med = float(roll.median()) if len(roll) else 0.0
        viable, reason = strategy.is_pair_viable(sig_med)
        z_req = strategy.required_z(sig_med)

        ok.append(p)
        if viable:
            viable_pairs.append(p)
        else:
            retired.append(_retire(p, "non rentable apres frais : " + reason))
        rows.append({
            "id": p["id"],
            "a": a, "b": b,
            "seances": len(joint),
            "prime_moy_%": round(premium.mean(), 2),
            "prime_std_%": round(premium.std(ddof=1), 2),
            "prime_min_%": round(premium.min(), 2),
            "prime_max_%": round(premium.max(), 2),
            "vol_median_faible": int(thin),
            "liquidity_json": p.get("liquidity", ""),
            "sigma_log": round(log_ratio.std(ddof=1), 4),
            f"sigma_{WINDOW}j_%": round(sig_med * 100, 2),
            "z_requis": round(z_req, 1) if math.isfinite(z_req) else "inf",
            "viable": "oui" if viable else "NON",
        })

    print()
    if rows:
        df = pd.DataFrame(rows).sort_values("prime_std_%", ascending=False)
        pd.set_option("display.width", 200)
        pd.set_option("display.max_rows", None)
        print(df.to_string(index=False))

        print("\n--- Coherence du champ 'liquidity' ---")
        for r in rows:
            expected = "high" if r["vol_median_faible"] > 500_000 else \
                       "medium" if r["vol_median_faible"] > 50_000 else "low"
            if expected != r["liquidity_json"]:
                print(f"  {r['id']:<24} JSON={r['liquidity_json']:<7} "
                      f"observe={expected:<7} (volume median jambe faible : {r['vol_median_faible']:,})")

    non_viables = [r for r in retired if r["id"] not in ko]
    print(f"\nResultat : {len(ok)} paires avec donnees, {len(ko)} invalides, "
          f"{len(non_viables)} non rentables apres frais, {len(viable_pairs)} exploitables.")
    if ko:
        print("Invalides :", ", ".join(ko))
    if non_viables:
        print("Non rentables apres frais :")
        for r in non_viables:
            print(f"  - {r['id']:<24} {r['raison']}")

    if args.fix:
        cleaned = dict(doc) if isinstance(doc, dict) else {}
        cleaned["pairs"] = viable_pairs
        cleaned["retires"] = list(doc.get("retires", [])) + retired
        cleaned.pop("warning", None)
        with open(CLEAN_PATH, "w", encoding="utf-8") as fh:
            json.dump(cleaned, fh, indent=2, ensure_ascii=False)
        print(f"Fichier nettoye ecrit : {CLEAN_PATH}")


if __name__ == "__main__":
    main()