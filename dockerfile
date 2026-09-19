FROM python:3.12-slim

WORKDIR /app

# Dependances Python (yfinance, pandas, etc.)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copie de l'ensemble de la nouvelle architecture (data, memory, strategy, market)
COPY . .

# Ajout du repertoire racine au PYTHONPATH pour permettre les imports entre les differents dossiers
ENV PYTHONPATH=/app

# Sorties non bufferisees, sinon rien ne s'affiche dans docker logs
ENV PYTHONUNBUFFERED=1

# Lancement du moteur principal
CMD ["python", "data/Market_Stream.py"]