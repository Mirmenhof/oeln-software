# ÖLN Betriebssoftware – Container für die Synology (Container Manager) oder jeden Docker-Host.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Zurich
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Daten (Datenbank, Berichte, Backups, Mail-Einstellungen) liegen im Volume /app/instance
VOLUME ["/app/instance"]
EXPOSE 8000
CMD ["waitress-serve", "--listen=0.0.0.0:8000", "--threads=8", "app:app"]
