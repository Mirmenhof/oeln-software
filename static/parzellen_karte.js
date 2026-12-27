/* Parzellen-Karte: Leaflet + Leaflet-Geoman mit swisstopo-Kacheln.
 *
 * Grundkarten (geo.admin.ch, ohne API-Schlüssel, Quellenangabe „© swisstopo“):
 *   - SWISSIMAGE Luftbild (Standard)
 *   - Landeskarte farbig
 *   - Overlay: amtliche Vermessung (Grundstücksgrenzen, cadastralwebmap)
 *
 * Fläche: WGS84 → LV95 (Näherungsformel swisstopo) und Gausssche Trapezformel —
 * identisch mit parzellen.py, damit Browser und Server dieselbe Zahl zeigen.
 */
(function () {
  "use strict";
  var WMTS = "https://wmts.geo.admin.ch/1.0.0/";
  var ATTR = '&copy; <a href="https://www.swisstopo.admin.ch/" target="_blank" rel="noopener">swisstopo</a>';
  var VIEW_KEY = "parzellenKarteAnsicht";
  var FARBEN = ["#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#42d4f4", "#f032e6", "#bfef45", "#fabed4", "#469990"];

  function lv95(lon, lat) {
    var phi = (lat * 3600 - 169028.66) / 10000, lam = (lon * 3600 - 26782.5) / 10000;
    var e = 2600072.37 + 211455.93 * lam - 10938.51 * lam * phi - 0.36 * lam * phi * phi - 44.54 * Math.pow(lam, 3);
    var n = 1200147.07 + 308807.95 * phi + 3745.25 * lam * lam + 76.63 * phi * phi - 194.56 * lam * lam * phi + 119.79 * Math.pow(phi, 3);
    return [e, n];
  }
  function ringM2(ring) {
    if (!ring || ring.length < 3) return 0;
    var pts = ring.map(function (p) { return lv95(p[0], p[1]); }), s = 0;
    for (var i = 0; i < pts.length; i++) {
      var a = pts[i], b = pts[(i + 1) % pts.length];
      s += a[0] * b[1] - b[0] * a[1];
    }
    return Math.abs(s) / 2;
  }
  function polygone(geo) {
    if (!geo) return [];
    if (geo.type === "FeatureCollection") return [].concat.apply([], geo.features.map(polygone));
    if (geo.type === "Feature") return polygone(geo.geometry);
    if (geo.type === "Polygon") return [geo.coordinates];
    if (geo.type === "MultiPolygon") return geo.coordinates;
    return [];
  }
  function flaecheHa(geo) {
    if (typeof geo === "string") { if (!geo) return null; geo = JSON.parse(geo); }
    var m2 = 0;
    polygone(geo).forEach(function (poly) {
      if (!poly.length) return;
      m2 += ringM2(poly[0]);
      for (var i = 1; i < poly.length; i++) m2 -= ringM2(poly[i]);
    });
    return Math.round(m2 / 10000 * 10000) / 10000;
  }
  function fmtHa(x, stellen) {
    if (x === null || x === undefined || isNaN(x)) return "–";
    return Number(x).toFixed(stellen === undefined ? 2 : stellen);
  }

  function karte(elId, opts) {
    opts = opts || {};
    var map = L.map(elId, { zoomControl: true, maxZoom: 21 });
    var luftbild = L.tileLayer(WMTS + "ch.swisstopo.swissimage/default/current/3857/{z}/{x}/{y}.jpeg",
      { attribution: ATTR, maxNativeZoom: 20, maxZoom: 21 });
    var landeskarte = L.tileLayer(WMTS + "ch.swisstopo.pixelkarte-farbe/default/current/3857/{z}/{x}/{y}.jpeg",
      { attribution: ATTR, maxNativeZoom: 19, maxZoom: 21 });
    var kataster = L.tileLayer(WMTS + "ch.kantone.cadastralwebmap-farbe/default/current/3857/{z}/{x}/{y}.png",
      { attribution: ATTR + " / Kantone (amtl. Vermessung)", maxNativeZoom: 20, maxZoom: 21, minZoom: 14, opacity: 0.8 });
    luftbild.addTo(map);
    L.control.layers({ "Luftbild (SWISSIMAGE)": luftbild, "Landeskarte": landeskarte },
                     { "Grundstücksgrenzen (amtl. Vermessung)": kataster }, { collapsed: true }).addTo(map);
    L.control.scale({ imperial: false }).addTo(map);
    var gespeichert = null;
    try { gespeichert = JSON.parse(localStorage.getItem(VIEW_KEY) || "null"); } catch (e) { gespeichert = null; }
    if (gespeichert && gespeichert.lat) map.setView([gespeichert.lat, gespeichert.lng], gespeichert.z);
    else map.setView([46.8, 8.23], 8);
    map.on("moveend", function () {
      var c = map.getCenter();
      try { localStorage.setItem(VIEW_KEY, JSON.stringify({ lat: c.lat, lng: c.lng, z: map.getZoom() })); } catch (e) { /* egal */ }
    });
    return map;
  }

  /* Beschriftung einer Fläche: beim Darüberfahren immer; fest eingeblendet nur, wenn stark
   * hereingezoomt ist (ab BESCHRIFTUNG_ZOOM) und die Fläche auf dem Bildschirm gross genug ist. */
  var BESCHRIFTUNG_ZOOM = 18;
  function passtBeschriftung(map, l) {
    if (!map._loaded || map.getZoom() < BESCHRIFTUNG_ZOOM || !l.getBounds || !map.hasLayer(l)) return false;
    var b = l.getBounds(), a = map.latLngToLayerPoint(b.getNorthWest()), c = map.latLngToLayerPoint(b.getSouthEast());
    var zeilen = l._pkText.split("\n"), breit = Math.max.apply(null, zeilen.map(function (z) { return z.length; }));
    return (c.x - a.x) >= breit * 7 + 20 && (c.y - a.y) >= zeilen.length * 16 + 14;
  }
  function pruefeBeschriftung(map, l) {
    var fest = passtBeschriftung(map, l), t = l.getTooltip && l.getTooltip();
    var html = l._pkText.split("\n").map(function (z) {
      return z.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }).join("<br>");
    if (t && fest === l._pkFest && t._content === html) return;
    l._pkFest = fest;
    l.unbindTooltip();
    l.bindTooltip(html, fest ? { permanent: true, direction: "center", className: l._pkKlasse }
                                  : { sticky: true, direction: "top", className: l._pkKlasse });
  }
  function beschriftungenPruefen(map) {
    (map._pkBeschriftet || []).forEach(function (l) { pruefeBeschriftung(map, l); });
  }
  function beschriften(map, l, text, klasse) {
    l._pkText = text; l._pkKlasse = klasse || "parz-label";
    if (!map._pkBeschriftet) {
      map._pkBeschriftet = [];
      map.on("zoomend viewreset load", function () { beschriftungenPruefen(map); });
    }
    if (map._pkBeschriftet.indexOf(l) < 0) map._pkBeschriftet.push(l);
    pruefeBeschriftung(map, l);
  }

  /* Parzellen (FeatureCollection) nur anzeigen; Beschriftung „Nr Name (x.xx ha)“ siehe beschriften(). */
  function zeigeParzellen(map, fc, opts) {
    opts = opts || {};
    var layer = L.geoJSON(fc, {
      pmIgnore: true,
      style: function (f) {
        return opts.style ? opts.style(f) : {
          color: f.properties.aktuell === false ? "#9a9a9a" : "#ffd400", weight: 2,
          fillOpacity: 0.12, dashArray: f.properties.aktuell === false ? "4 4" : null
        };
      },
      onEachFeature: function (f, l) {
        var p = f.properties || {};
        if (opts.label !== false) {
          beschriften(map, l, [(p.nummer ? p.nummer + " " : "") + p.name + " (" + fmtHa(p.ha) + " ha)"]
                                .concat(p.zeilen || []).join("\n"),
                      "parz-label" + (p.aktuell === false ? " hist" : ""));
        }
        if (opts.link !== false && p.url) l.on("click", function () { window.location.href = p.url; });
      }
    }).addTo(map);
    if (opts.fit !== false && layer.getLayers().length) map.fitBounds(layer.getBounds(), { padding: [20, 20], maxZoom: 18 });
    beschriftungenPruefen(map);
    return layer;
  }

  /* Zeichnen/Bearbeiten von Schlaggrenzen. teile: [{input, farbe, onChange}], aktiv(): Index des Teils,
   * in den neu gezeichnete Flächen gehen. Ein einfacher Editor ist ein Teil. */
  function editor(map, teile, aktiv, optionen) {
    aktiv = aktiv || function () { return 0; };
    optionen = optionen || {};
    var gruppen = teile.map(function (t, i) {
      t.farbe = t.farbe || (teile.length > 1 ? FARBEN[i % FARBEN.length] : "#ff3b30");
      return L.featureGroup().addTo(map);
    });
    function stil(i) { return { color: teile[i].farbe, weight: 3, fillOpacity: 0.2 }; }
    function aktualisiere() {
      gruppen.forEach(function (g, i) {
        var polys = [];
        g.eachLayer(function (l) {
          if (!map.hasLayer(l)) return;
          var geom = l.toGeoJSON(8).geometry;
          if (geom.type === "Polygon") polys.push(geom.coordinates);
          else if (geom.type === "MultiPolygon") polys = polys.concat(geom.coordinates);
        });
        var wert = "";
        if (polys.length === 1) wert = JSON.stringify({ type: "Polygon", coordinates: polys[0] });
        else if (polys.length > 1) wert = JSON.stringify({ type: "MultiPolygon", coordinates: polys });
        teile[i].input.value = wert;
        var ha = wert ? flaecheHa(wert) : null;
        g.eachLayer(function (l) {
          if (teile[i].label) beschriften(map, l, teile[i].label() + " (" + fmtHa(ha) + " ha)");
        });
        if (teile[i].onChange) teile[i].onChange(ha, wert);
      });
    }
    function registriere(l, i) {
      l.setStyle && l.setStyle(stil(i));
      gruppen[i].addLayer(l);
      l.on("pm:edit pm:dragend pm:rotateend", aktualisiere);
    }
    teile.forEach(function (t, i) {
      if (t.input.value) {
        try {
          L.geoJSON(JSON.parse(t.input.value)).eachLayer(function (l) { l.addTo(map); registriere(l, i); });
        } catch (e) { /* ungültiger Inhalt wird ignoriert */ }
      }
    });
    if (map.pm.setLang) map.pm.setLang("de");
    function werkzeuge() {
      map.pm.addControls({
        position: "topleft", drawMarker: false, drawCircleMarker: false, drawPolyline: false,
        drawRectangle: true, drawCircle: false, drawText: false, drawPolygon: true,
        editMode: true, dragMode: true, cutPolygon: true, removalMode: true, rotateMode: false
      });
    }
    if (!optionen.gesperrt) werkzeuge();   // gesperrt: fester Umriss, erst nach „Umriss bearbeiten“
    map.pm.setGlobalOptions({ snappable: true, snapDistance: 15, allowSelfIntersection: false });
    map.on("pm:create", function (e) {
      if (e.shape === "Line") return;                     // Schnittlinien gehören nicht zu einem Schlag
      registriere(e.layer, aktiv()); aktualisiere();
    });
    map.on("pm:remove", function (e) { gruppen.forEach(function (g) { g.removeLayer(e.layer); }); aktualisiere(); });
    map.on("pm:cut", function (e) {
      gruppen.forEach(function (g, i) {
        if (g.hasLayer(e.originalLayer)) { g.removeLayer(e.originalLayer); registriere(e.layer, i); }
      });
      aktualisiere();
    });
    var alle = L.featureGroup(gruppen);
    if (alle.getLayers().some(function (g) { return g.getLayers().length; })) {
      map.fitBounds(alle.getBounds(), { padding: [30, 30], maxZoom: 18 });
    }
    aktualisiere();
    beschriftungenPruefen(map);
    return {
      leeren: function (i) { gruppen[i || 0].eachLayer(function (l) { map.removeLayer(l); }); gruppen[i || 0].clearLayers(); aktualisiere(); },
      aktualisiere: aktualisiere,
      entsperren: werkzeuge,
      gruppen: gruppen
    };
  }

  /* Schnittlinien zeichnen: Klicks setzen Punkte, Doppelklick (oder fertig()) beendet die Linie.
   * Die Linien stehen als [[[lon, lat], …], …] im Feld input; onChange() nach jeder Änderung. */
  function schnittlinien(map, input, onChange) {
    var stil = { color: "#111111", weight: 4, dashArray: "10 6", opacity: 0.95 };
    var gruppe = L.featureGroup().addTo(map);
    function schreiben() {
      var linien = [];
      gruppe.eachLayer(function (l) { linien.push(l.toGeoJSON(8).geometry.coordinates); });
      input.value = linien.length ? JSON.stringify(linien) : "";
    }
    try {
      (JSON.parse(input.value || "[]")).forEach(function (koord) {
        L.polyline(koord.map(function (p) { return [p[1], p[0]]; }), Object.assign({ pmIgnore: true }, stil)).addTo(gruppe);
      });
    } catch (e) { /* ungültig → ohne Linien */ }
    map.on("pm:create", function (e) {
      if (e.shape !== "Line") return;
      e.layer.setStyle(stil);
      gruppe.addLayer(e.layer);
      map.doubleClickZoom.enable();
      schreiben();
      if (onChange) onChange();
    });
    map.on("pm:drawend", function () { map.doubleClickZoom.enable(); });
    return {
      starten: function () {
        map.doubleClickZoom.disable();
        map.pm.enableDraw("Line", { finishOn: "dblclick", snappable: false, templineStyle: stil, hintlineStyle: stil, pathOptions: stil });
      },
      fertig: function () {
        var d = map.pm.Draw && map.pm.Draw.Line;
        if (d && d._enabled && d._layer && d._layer.getLatLngs().length >= 2) d._finishShape();
        else map.pm.disableDraw();
      },
      letzteWeg: function () {
        var ls = gruppe.getLayers(); if (!ls.length) return;
        gruppe.removeLayer(ls[ls.length - 1]); schreiben(); if (onChange) onChange();
      },
      alleWeg: function () { gruppe.clearLayers(); schreiben(); if (onChange) onChange(); },
      anzahl: function () { return gruppe.getLayers().length; }
    };
  }

  /* Ortssuche über die öffentliche Suche von geo.admin.ch (Orte, Adressen, Parzellennummern). */
  function suche(map, input, liste) {
    var t = null;
    function leeren() { liste.innerHTML = ""; liste.hidden = true; }
    input.addEventListener("input", function () {
      clearTimeout(t);
      var q = input.value.trim();
      if (q.length < 3) { leeren(); return; }
      t = setTimeout(function () {
        fetch("https://api3.geo.admin.ch/rest/services/api/SearchServer?type=locations&sr=4326&limit=8&searchText=" + encodeURIComponent(q))
          .then(function (r) { return r.json(); })
          .then(function (d) {
            liste.innerHTML = "";
            (d.results || []).forEach(function (r) {
              var a = r.attrs || {}, li = document.createElement("li"), tmp = document.createElement("div");
              tmp.innerHTML = a.label || "";
              li.textContent = tmp.textContent;
              li.addEventListener("click", function () {
                if (a.lat && a.lon) map.setView([a.lat, a.lon], a.origin === "parcel" ? 18 : 17);
                leeren(); input.value = li.textContent;
              });
              liste.appendChild(li);
            });
            liste.hidden = !liste.children.length;
          })
          .catch(function () { leeren(); });
      }, 300);
    });
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); var f = liste.querySelector("li"); if (f) f.click(); } });
    document.addEventListener("click", function (e) { if (e.target !== input) leeren(); });
  }

  window.PK = { karte: karte, zeigeParzellen: zeigeParzellen, editor: editor, suche: suche,
                schnittlinien: schnittlinien, beschriften: beschriften,
                flaecheHa: flaecheHa, fmtHa: fmtHa, FARBEN: FARBEN };
})();
