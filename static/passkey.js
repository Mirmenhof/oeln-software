// Passkey anmelden / einrichten. Knöpfe: data-passkey="anmelden|neu", data-host, data-start, data-fertig, data-token.
(function () {
  function zuBytes(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/");
    return Uint8Array.from(atob(s + "===".slice((s.length + 3) % 4)), function (c) { return c.charCodeAt(0); });
  }
  function zuText(b) {
    return btoa(String.fromCharCode.apply(null, new Uint8Array(b)))
      .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  async function senden(url, felder) {
    var f = new FormData();
    Object.keys(felder).forEach(function (k) { f.append(k, felder[k]); });
    var r = await fetch(url, { method: "POST", body: f, credentials: "same-origin" });
    var j = await r.json().catch(function () { return {}; });
    if (!r.ok) throw { text: j.fehler || "Bitte die Seite neu laden und nochmals versuchen." };
    return j;
  }
  function alsJson(c) {
    var r = c.response, a = { clientDataJSON: zuText(r.clientDataJSON) };
    if (r.attestationObject) {
      a.attestationObject = zuText(r.attestationObject);
      if (r.getTransports) a.transports = r.getTransports();
    } else {
      a.authenticatorData = zuText(r.authenticatorData);
      a.signature = zuText(r.signature);
      if (r.userHandle) a.userHandle = zuText(r.userHandle);
    }
    return JSON.stringify({ id: c.id, rawId: zuText(c.rawId), type: c.type, response: a, clientExtensionResults: {} });
  }
  function meldung(e, neu) {
    if (e && e.text) return e.text;
    if (e && e.name === "NotAllowedError") return neu ? "Abgebrochen, es wurde kein Passkey eingerichtet."
      : "Abgebrochen, oder auf diesem Gerät ist noch kein Passkey eingerichtet.";
    if (e && e.name === "InvalidStateError") return "Auf diesem Gerät ist schon ein Passkey eingerichtet.";
    return neu ? "Der Passkey konnte nicht eingerichtet werden." : "Die Anmeldung mit Passkey hat nicht geklappt.";
  }

  document.querySelectorAll("[data-passkey]").forEach(function (knopf) {
    var d = knopf.dataset, neu = d.passkey === "neu", bereich = knopf.closest(".passkey-bereich");
    var text = bereich.querySelector(".passkey-text");
    if (!window.PublicKeyCredential || location.hostname !== d.host) {
      var hinweis = bereich.querySelector(".passkey-nicht-hier");
      knopf.hidden = true;
      if (hinweis) { hinweis.hidden = false; bereich.hidden = false; }
      return;
    }
    bereich.hidden = false;
    knopf.addEventListener("click", async function () {
      knopf.disabled = true;
      text.textContent = "";
      try {
        var o = await senden(d.start, { csrf_token: d.token });
        o.challenge = zuBytes(o.challenge);
        if (neu) {
          o.user.id = zuBytes(o.user.id);
          (o.excludeCredentials || []).forEach(function (c) { c.id = zuBytes(c.id); });
        } else {
          (o.allowCredentials || []).forEach(function (c) { c.id = zuBytes(c.id); });
        }
        var c = neu ? await navigator.credentials.create({ publicKey: o })
                    : await navigator.credentials.get({ publicKey: o });
        var bleiben = document.querySelector("input[name=bleiben]");
        var r = await senden(d.fertig, { csrf_token: d.token, antwort: alsJson(c), next: d.next || "",
          bleiben: bleiben && bleiben.checked ? "1" : "" });
        location.href = r.ziel;
      } catch (e) {
        text.textContent = meldung(e, neu);
        knopf.disabled = false;
      }
    });
  });
})();
