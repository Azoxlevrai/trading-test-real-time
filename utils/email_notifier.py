import os
import csv
import json
import smtplib
from datetime import datetime
from zoneinfo import ZoneInfo
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from dotenv import load_dotenv

class ReportMailer:
    """
    Génère et envoie les notifications et le rapport quotidien par e-mail.
    Se connecte via SMTP Gmail en utilisant un mot de passe d'application.
    """
    def __init__(self):
        load_dotenv()
        self.email_address = os.getenv("GMAIL_ADDRESS")
        self.email_password = os.getenv("GMAIL_APP_PASSWORD")
        self.smtp_server = "smtp.gmail.com"
        self.smtp_port = 587

    def send_startup_email(self):
        """Envoie un e-mail de confirmation au lancement du bot."""
        if not self.email_address or not self.email_password:
            print("[MAILER] ERREUR : GMAIL_ADDRESS ou GMAIL_APP_PASSWORD manquant dans .env")
            return False

        subject = "🟢 Démarrage du Bot d'Arbitrage"
        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; color: #333;">
            <h2 style="color: #2c3e50;">Bot d'Arbitrage En Ligne</h2>
            <p>Le système a démarré avec succès et scanne activement le marché.</p>
            <p><b>Heure de lancement :</b> {datetime.now(ZoneInfo('America/New_York')).strftime("%Y-%m-%d %H:%M:%S (NY)")}</p>
        </body>
        </html>
        """

        msg = MIMEMultipart()
        msg['From'] = self.email_address
        msg['To'] = self.email_address
        msg['Subject'] = subject
        msg.attach(MIMEText(html_content, 'html'))

        try:
            server = smtplib.SMTP(self.smtp_server, self.smtp_port)
            server.starttls()
            server.login(self.email_address, self.email_password)
            server.send_message(msg)
            server.quit()
            print(f"[MAILER] Email de démarrage envoyé avec succès à {self.email_address}")
            return True
        except Exception as e:
            print(f"[MAILER] Échec de l'envoi de l'email de démarrage : {e}")
            return False

    def get_today_transactions(self, transactions_path):
        """Filtre le fichier CSV pour ne garder que les trades de la séance du jour."""
        if not os.path.exists(transactions_path):
            return []
            
        today_ny = datetime.now(ZoneInfo("America/New_York")).date()
        today_trades = []
        
        with open(transactions_path, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts_utc = datetime.fromisoformat(row['timestamp'])
                ts_ny = ts_utc.astimezone(ZoneInfo("America/New_York"))
                
                if ts_ny.date() == today_ny:
                    today_trades.append(row)
                    
        return today_trades

    def generate_html_report(self, portfolio_path, transactions_path):
        """Assemble les données JSON et CSV dans un format HTML."""
        with open(portfolio_path, 'r', encoding='utf-8') as f:
            state = json.load(f)
        
        metrics = state.get("metrics", {})
        positions = state.get("open_positions", {})
        trades = self.get_today_transactions(transactions_path)
        
        html = f"""
        <html>
        <body style="font-family: Arial, sans-serif; color: #333;">
            <h2 style="color: #2c3e50;">Bilan Quotidien - Arbitrage Dual-Class</h2>
            
            <h3 style="border-bottom: 1px solid #eee; padding-bottom: 5px;">💰 État du Portefeuille</h3>
            <ul>
                <li><b>Valeur Totale :</b> {metrics.get('valeur_totale', 0)}$</li>
                <li><b>Cash Disponible :</b> {metrics.get('cash_disponible', 0)}$</li>
                <li><b>Capital Bloqué :</b> {metrics.get('capital_bloque', 0)}$</li>
                <li><b>PnL Latent :</b> {metrics.get('pnl_latent', 0)}$</li>
                <li><b>Revenus Réalisés (Total) :</b> {metrics.get('pnl_realise_total', 0)}$</li>
                <li><b>Frais & Emprunts Payés :</b> {metrics.get('frais_totaux_payes', 0)}$</li>
            </ul>
            
            <h3 style="border-bottom: 1px solid #eee; padding-bottom: 5px;">📊 Positions Ouvertes ({len(positions)})</h3>
            <ul>
        """
        
        for pid, pos in positions.items():
            html += f"<li><b>{pid}</b> : {pos['direction']} | PnL Latent: {pos['unrealized_pnl']}$ | Levier: {pos['leverage']}x</li>"
        if not positions:
            html += "<li>Aucune position en cours.</li>"
            
        html += """
            </ul>
            <h3 style="border-bottom: 1px solid #eee; padding-bottom: 5px;">⚡ Transactions de la Journée</h3>
            <table style="width: 100%; border-collapse: collapse;">
                <tr style="background-color: #f8f9fa; text-align: left;">
                    <th style="padding: 8px; border: 1px solid #ddd;">Heure (NY)</th>
                    <th style="padding: 8px; border: 1px solid #ddd;">Paire</th>
                    <th style="padding: 8px; border: 1px solid #ddd;">Action</th>
                    <th style="padding: 8px; border: 1px solid #ddd;">PnL Réalisé</th>
                </tr>
        """
        
        for t in trades:
            ts_utc = datetime.fromisoformat(t['timestamp'])
            time_str = ts_utc.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M:%S")
            html += f"""
                <tr>
                    <td style="padding: 8px; border: 1px solid #ddd;">{time_str}</td>
                    <td style="padding: 8px; border: 1px solid #ddd;">{t['pair_id']}</td>
                    <td style="padding: 8px; border: 1px solid #ddd;">{t['action']}</td>
                    <td style="padding: 8px; border: 1px solid #ddd;">{t.get('realized_pnl', '0.0')}$</td>
                </tr>
            """
        if not trades:
            html += "<tr><td colspan='4' style='padding: 8px; text-align: center; border: 1px solid #ddd;'>Aucune transaction aujourd'hui.</td></tr>"
            
        html += """
            </table>
        </body>
        </html>
        """
        return html

    def send_daily_report(self, portfolio_path, transactions_path):
        """Exécute l'envoi de l'e-mail de bilan."""
        if not self.email_address or not self.email_password:
            print("[MAILER] ERREUR : GMAIL_ADDRESS ou GMAIL_APP_PASSWORD manquant dans .env")
            return False

        subject = f"Bilan Trading Bot - {datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d')}"
        html_content = self.generate_html_report(portfolio_path, transactions_path)

        msg = MIMEMultipart()
        msg['From'] = self.email_address
        msg['To'] = self.email_address
        msg['Subject'] = subject
        msg.attach(MIMEText(html_content, 'html'))

        try:
            server = smtplib.SMTP(self.smtp_server, self.smtp_port)
            server.starttls()
            server.login(self.email_address, self.email_password)
            server.send_message(msg)
            server.quit()
            print(f"[MAILER] Rapport quotidien envoyé avec succès à {self.email_address}")
            return True
        except Exception as e:
            print(f"[MAILER] Échec de l'envoi de l'email : {e}")
            return False