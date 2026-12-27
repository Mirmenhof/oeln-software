"""Einstiegspunkt für Hoster mit gunicorn (WSGI): Anwendung = wsgi:app

Läuft dort immer hinter dem nginx des Hosters mit HTTPS – darum Proxy-Modus standardmässig an.
"""
import os

os.environ.setdefault("OELN_HINTER_PROXY", "1")

from app import app  # noqa: E402,F401
