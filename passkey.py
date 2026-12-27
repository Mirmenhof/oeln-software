"""Anmeldung mit Passkey (Wunsch 26.12.2026): Fingerabdruck, Gesicht oder Geräte-PIN statt Passwort.

Das Passwort bleibt daneben immer gültig. Ein Passkey ist an die https-Adresse der Software gebunden und
funktioniert nur dort. Gespeichert wird nur der öffentliche Schlüssel, damit kann sich niemand anmelden.
Fehlt das Paket «webauthn» (Container noch nicht neu erstellt), läuft die Software ohne Passkey weiter.
"""
import json
import os
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user

from extensions import db
from models import Mitarbeiter

try:
    import webauthn
    from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
    from webauthn.helpers.exceptions import WebAuthnException
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
        UserVerificationRequirement,
    )
except ImportError:
    webauthn = None

ADRESSE = os.environ.get("OELN_ADRESSE", "http://localhost:8050").rstrip("/")
HOST = urlsplit(ADRESSE).hostname
GUELTIG_SEK = 300


class Passkey(db.Model):
    __tablename__ = "passkey"

    id = db.Column(db.Integer, primary_key=True)
    mitarbeiter_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=False, index=True)
    # Zufällige Kennung der Person: SQLite vergibt die id eines gelöschten Kontos wieder neu
    kennung = db.Column(db.LargeBinary, nullable=False)
    schluessel_id = db.Column(db.LargeBinary, nullable=False, unique=True)
    oeffentlicher_schluessel = db.Column(db.LargeBinary, nullable=False)
    zaehler = db.Column(db.Integer, nullable=False, default=0)
    name = db.Column(db.String(60), nullable=False)
    erstellt_am = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    zuletzt_am = db.Column(db.DateTime)

    # Mit dem Konto verschwinden auch seine Passkeys
    mitarbeiter = db.relationship(Mitarbeiter, backref=db.backref("passkeys", cascade="all, delete-orphan"))


def _geraet() -> str:
    ua = request.headers.get("User-Agent", "")
    for teil, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android-Gerät"),
                       ("Windows", "Windows-PC"), ("Macintosh", "Mac")):
        if teil in ua:
            return name
    return "Gerät"


def _aufgabe_merken(zweck, aufgabe):
    session["passkey_" + zweck] = [bytes_to_base64url(aufgabe), int(time.time())]


def _aufgabe_holen(zweck):
    """Jede Aufgabe gilt nur einmal und nur kurz."""
    wert, zeit = session.pop("passkey_" + zweck, None) or (None, 0)
    if not wert or time.time() - zeit > GUELTIG_SEK:
        return None
    return base64url_to_bytes(wert)


def _fehler(text, status=400):
    return jsonify(fehler=text), status


def _ziel(wert):
    # Browser lesen "\\" wie "/" und lassen Tab und Zeilenumbruch weg: beides könnte auf fremde Seiten führen
    if wert.startswith("/") and not wert.startswith("//") and "\\" not in wert and wert.isprintable():
        return wert
    return url_for("dashboard")


def register_passkey(app):
    app.jinja_env.globals["passkey_host"] = HOST if webauthn else None
    if not webauthn:
        print("Passkey-Anmeldung aus: Paket «webauthn» fehlt (Projekt im Container Manager neu erstellen).")
        return

    # -- Anmelden -----------------------------------------------------------
    @app.route("/passkey/anmelden/start", methods=["POST"])
    def passkey_anmelden_start():
        optionen = webauthn.generate_authentication_options(
            rp_id=HOST, user_verification=UserVerificationRequirement.REQUIRED)
        _aufgabe_merken("anmelden", optionen.challenge)
        return app.response_class(webauthn.options_to_json(optionen), mimetype="application/json")

    @app.route("/passkey/anmelden", methods=["POST"])
    def passkey_anmelden():
        aufgabe = _aufgabe_holen("anmelden")
        if not aufgabe:
            return _fehler("Das hat zu lange gedauert. Bitte nochmals versuchen.")
        try:
            antwort = json.loads(request.form.get("antwort", ""))
            pk = Passkey.query.filter_by(schluessel_id=base64url_to_bytes(antwort["id"])).first()
            if pk is None:
                return _fehler("Dieser Passkey ist hier nicht mehr hinterlegt. Bitte mit dem Passwort anmelden.", 401)
            if base64url_to_bytes(antwort["response"]["userHandle"]) != pk.kennung:
                raise ValueError("Kennung passt nicht")
            geprueft = webauthn.verify_authentication_response(
                credential=antwort, expected_challenge=aufgabe, expected_rp_id=HOST, expected_origin=ADRESSE,
                credential_public_key=pk.oeffentlicher_schluessel, credential_current_sign_count=pk.zaehler,
                require_user_verification=True)
        except (WebAuthnException, ValueError, KeyError, TypeError) as e:
            app.logger.warning("Passkey-Anmeldung abgelehnt: %s", e)
            return _fehler("Die Anmeldung mit Passkey hat nicht geklappt. Bitte mit dem Passwort anmelden.", 401)
        if not pk.mitarbeiter.aktiv:
            return _fehler("Dieses Konto ist deaktiviert. Bitte an eine Admin-Person wenden.", 403)
        pk.zaehler = geprueft.new_sign_count
        pk.zuletzt_am = datetime.now(timezone.utc)
        db.session.commit()
        login_user(pk.mitarbeiter, remember=request.form.get("bleiben") == "1")
        flash(f"Willkommen, {pk.mitarbeiter.vorname}.", "success")
        return jsonify(ziel=_ziel(request.form.get("next", "")))

    # -- Verwalten ----------------------------------------------------------
    @app.route("/passkeys")
    @login_required
    def passkeys():
        andere = []
        if current_user.is_admin:
            andere = (Passkey.query.filter(Passkey.mitarbeiter_id != current_user.id)
                      .order_by(Passkey.mitarbeiter_id, Passkey.id).all())
        eigene = Passkey.query.filter_by(mitarbeiter_id=current_user.id).order_by(Passkey.id).all()
        return render_template("passkeys.html", eigene=eigene, andere=andere, adresse=ADRESSE)

    @app.route("/passkeys/neu/start", methods=["POST"])
    @login_required
    def passkey_neu_start():
        eigene = Passkey.query.filter_by(mitarbeiter_id=current_user.id).all()
        kennung = eigene[0].kennung if eigene else secrets.token_bytes(32)
        optionen = webauthn.generate_registration_options(
            rp_id=HOST, rp_name="Aufzeichnungssoftware", user_id=kennung,
            user_name=current_user.benutzername, user_display_name=current_user.voller_name,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=p.schluessel_id) for p in eigene])
        _aufgabe_merken("neu", optionen.challenge)
        session["passkey_kennung"] = bytes_to_base64url(kennung)
        return app.response_class(webauthn.options_to_json(optionen), mimetype="application/json")

    @app.route("/passkeys/neu", methods=["POST"])
    @login_required
    def passkey_neu():
        aufgabe, kennung = _aufgabe_holen("neu"), session.pop("passkey_kennung", None)
        if not aufgabe or not kennung:
            return _fehler("Das hat zu lange gedauert. Bitte nochmals versuchen.")
        try:
            geprueft = webauthn.verify_registration_response(
                credential=request.form.get("antwort", ""), expected_challenge=aufgabe,
                expected_rp_id=HOST, expected_origin=ADRESSE, require_user_verification=True)
        except (WebAuthnException, ValueError, KeyError, TypeError) as e:
            app.logger.warning("Passkey nicht eingerichtet: %s", e)
            return _fehler("Der Passkey konnte nicht eingerichtet werden. Bitte nochmals versuchen.")
        if Passkey.query.filter_by(schluessel_id=geprueft.credential_id).first():
            return _fehler("Dieser Passkey ist schon hinterlegt.")
        db.session.add(Passkey(
            mitarbeiter_id=current_user.id, kennung=base64url_to_bytes(kennung),
            schluessel_id=geprueft.credential_id, oeffentlicher_schluessel=geprueft.credential_public_key,
            zaehler=geprueft.sign_count, name=_geraet()))
        db.session.commit()
        flash("Passkey eingerichtet. Beim nächsten Mal kannst du dich damit anmelden.", "success")
        return jsonify(ziel=url_for("passkeys"))

    @app.route("/passkeys/<int:pid>/loeschen", methods=["POST"])
    @login_required
    def passkey_loeschen(pid):
        pk = db.session.get(Passkey, pid) or abort(404)
        if pk.mitarbeiter_id != current_user.id and not current_user.is_admin:
            abort(404)
        db.session.delete(pk)
        db.session.commit()
        flash("Passkey entfernt. Damit ist keine Anmeldung mehr möglich.", "success")
        return redirect(url_for("passkeys"))
