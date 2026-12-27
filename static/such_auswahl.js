/* Durchsuchbare Auswahllisten: ein <select data-such> wird durch ein Textfeld mit
 * Vorschlagsliste ersetzt (Nummer oder Name tippen statt lange Liste scrollen).
 * Das <select> bleibt (versteckt) bestehen, wird synchron gehalten und abgeschickt.
 * Mit data-naehe="lon,lat" und window.PARZ_ZENTREN ({id: [lon, lat]}) stehen die
 * nächstgelegenen Parzellen zuoberst, mit ungefährer Distanz. */
(function () {
  var listen = {}, NAH = 5, zaehler = 0;
  function distanz(a, b) {
    var dx = (b[0] - a[0]) * 111320 * Math.cos(a[1] * Math.PI / 180), dy = (b[1] - a[1]) * 110574;
    return Math.sqrt(dx * dx + dy * dy);
  }
  function fmtDist(m) { return m < 1000 ? "≈ " + Math.round(m / 10) * 10 + " m" : "≈ " + (m / 1000).toFixed(1) + " km"; }
  // eigene Vorschlagsliste: die nächsten Parzellen zuerst
  function naeheListe(sel, punkt) {
    var zentren = window.PARZ_ZENTREN || {};
    var opts = [].filter.call(sel.options, function (o) { return o.value; });
    var mitDist = opts.filter(function (o) { return zentren[o.value]; })
      .map(function (o) { return { o: o, d: distanz(punkt, zentren[o.value]) }; })
      .sort(function (a, b) { return a.d - b.d; }).slice(0, NAH);
    var nah = mitDist.map(function (x) { return x.o; });
    var dl = sel._naeheListe;
    if (!dl) { dl = document.createElement("datalist"); dl.id = "such-naehe-" + (zaehler++); document.body.appendChild(dl); sel._naeheListe = dl; }
    dl.innerHTML = "";
    mitDist.forEach(function (x) { var o = document.createElement("option"); o.value = x.o.text; o.label = "in der Nähe, " + fmtDist(x.d); dl.appendChild(o); });
    opts.forEach(function (o) { if (nah.indexOf(o) === -1) { var e = document.createElement("option"); e.value = o.text; dl.appendChild(e); } });
    return dl.id;
  }
  function datalist(sel) {
    var texte = [].map.call(sel.options, function (o) { return o.value ? o.text : null; }).filter(Boolean);
    var key = texte.join("\n");
    if (!listen[key]) {
      var dl = document.createElement("datalist");
      dl.id = "such-liste-" + Object.keys(listen).length;
      texte.forEach(function (t) { var o = document.createElement("option"); o.value = t; dl.appendChild(o); });
      document.body.appendChild(dl);
      listen[key] = dl.id;
    }
    return listen[key];
  }
  function suche(sel, text) {
    var q = text.trim().toLowerCase();
    if (!q) return "";
    var opts = [].filter.call(sel.options, function (o) { return o.value; });
    var genau = opts.filter(function (o) { return o.text.toLowerCase() === q; });
    if (genau.length) return genau[0].value;
    var anfang = opts.filter(function (o) { return o.text.toLowerCase().indexOf(q) === 0; });
    if (anfang.length === 1) return anfang[0].value;
    var enthalten = opts.filter(function (o) { return o.text.toLowerCase().indexOf(q) !== -1; });
    return enthalten.length === 1 ? enthalten[0].value : null;     // null = (noch) nicht eindeutig
  }
  function aufwerten(sel) {
    var inp = document.createElement("input");
    inp.type = "text"; inp.className = "such-auswahl";
    var naehe = sel.dataset.naehe && sel.dataset.naehe.split(",").map(Number);
    inp.setAttribute("list", naehe && window.PARZ_ZENTREN ? naeheListe(sel, naehe) : datalist(sel));
    sel._suchFeld = inp;
    inp.placeholder = sel.dataset.such || "Nummer oder Name tippen …";
    inp.autocomplete = "off";
    function anzeigen() { var o = sel.options[sel.selectedIndex]; inp.value = o && o.value ? o.text : ""; inp.classList.remove("unklar"); }
    anzeigen();
    function uebernehmen(endgueltig) {
      var v = suche(sel, inp.value);
      if (v === null) { inp.classList.toggle("unklar", endgueltig); return; }
      inp.classList.remove("unklar");
      if (sel.value !== v) { sel.value = v; sel.dispatchEvent(new Event("change", { bubbles: true })); }
      if (endgueltig) anzeigen();
    }
    inp.addEventListener("input", function () { uebernehmen(false); });
    inp.addEventListener("change", function () { uebernehmen(true); });
    inp.addEventListener("focus", function () { inp.select(); });
    sel.addEventListener("change", anzeigen);           // z. B. „Vorschlag übernehmen“
    sel.hidden = true;
    sel.parentNode.insertBefore(inp, sel);
  }
  function alle() { document.querySelectorAll("select[data-such]").forEach(aufwerten); }
  // von aussen: Nähe neu setzen (z. B. Mittelpunkt der ausgewählten Flächen)
  window.SuchAuswahl = {
    naehe: function (sel, punkt) {
      if (!sel._suchFeld) return;
      sel._suchFeld.setAttribute("list", punkt && window.PARZ_ZENTREN ? naeheListe(sel, punkt) : datalist(sel));
    }
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", alle); else alle();
})();
