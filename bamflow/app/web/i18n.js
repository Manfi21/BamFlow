// English texts are the keys; German is used for German browsers.
const DE = {
  "Print": "Drucken", "Pipeline": "Pipeline", "Filament": "Filament", "Account": "Konto", "Model": "Modell",
  "Choose or drop an STL / 3MF file": "STL- / 3MF-Datei wählen oder hierher ziehen",
  "Search MakerWorld": "MakerWorld durchsuchen", "MakerWorld URL": "MakerWorld-Link", "Load": "Laden",
  "Open the MakerWorld website": "MakerWorld-Webseite öffnen", "Plate and printer": "Platte und Drucker", "Plate": "Platte",
  "Printer": "Drucker", "Copies (arranged automatically)": "Kopien (automatisch angeordnet)", "Read AMS again": "AMS neu einlesen",
  "More settings": "Weitere Einstellungen", "Machine preset": "Druckerprofil", "Process preset": "Prozessprofil",
  "Bed type": "Druckplatte", "Print options": "Druckoptionen", "Bed leveling": "Druckbett nivellieren",
  "Flow calibration": "Flusskalibrierung", "Vibration calibration": "Vibrationskalibrierung",
  "First layer inspection": "Erste Schicht prüfen", "Timelapse": "Zeitraffer", "Save as defaults": "Als Standard speichern",
  "Saved.": "Gespeichert.", "Add to pipeline": "In die Pipeline", "Print now (plate is empty)": "Jetzt drucken (Platte ist leer)",
  "Slice only": "Nur slicen", "Slice jobs": "Slice-Aufträge", "Filament library": "Filamentbibliothek", "Refresh": "Aktualisieren",
  "Bambu account": "Bambu-Konto", "E-mail": "E-Mail", "Password": "Passwort", "Region": "Region", "Log in": "Anmelden",
  "Confirm": "Bestätigen", "Log out": "Abmelden", "Search": "Suchen", "My favorites": "Meine Favoriten", "Close": "Schließen",
  "More results": "Mehr Ergebnisse", "Logged in as {email}": "Angemeldet als {email}",
  "Not logged in. Needed for synced presets, MakerWorld downloads and the filament library.":
    "Nicht angemeldet. Nötig für eigene Profile, MakerWorld-Downloads und die Filamentbibliothek.",
  "Authenticator code": "Code aus der Authenticator-App", "Code from e-mail": "Code aus der E-Mail", "Default": "Standard",
  "From 3MF": "Aus der 3MF", "Filament {n}": "Filament {n}", "empty": "leer", "External": "Extern",
  "No AMS trays found.": "Keine AMS-Fächer gefunden.", "Choose a tray.": "Bitte ein Fach wählen.",
  "⚠ Filaments {ids} have different colors but use the same tray ({tray}): printed in one color.":
    "⚠ Die Filamente {ids} haben verschiedene Farben, nutzen aber dasselbe Fach ({tray}) und werden einfarbig gedruckt.",
  "Uploading…": "Wird hochgeladen…", "Downloading from MakerWorld…": "Wird von MakerWorld geladen…", "Loading…": "Lädt…",
  "Loading print profiles…": "Druckprofile werden geladen…", "Loading 3D preview…": "3D-Vorschau wird geladen…",
  "Drag to rotate, scroll or pinch to zoom.": "Ziehen zum Drehen, Scrollen oder zwei Finger zum Zoomen.",
  "3D preview not available: {error}": "3D-Vorschau nicht verfügbar: {error}",
  "{n} models": "{n} Modelle", "downloading needs the Bambu login": "Download erst nach Anmeldung (Tab Konto)",
  "{n} downloads": "{n} Downloads", "{title}: choose a print profile": "{title}: Druckprofil wählen",
  "{n} filament(s)": "{n} Filament(e)", "{n} plate(s)": "{n} Platte(n)", "{n} object(s)": "{n} Objekt(e)", "plate {n}": "Platte {n}",
  "Needs the Bambu login (tab Account).": "Nur mit Anmeldung (Tab Konto).", "{n} spool(s) in the Bambu account": "{n} Spule(n) im Bambu-Konto",
  "{net} of {total} g left": "noch {net} von {total} g", "No jobs yet.": "Noch keine Aufträge.", "Download": "Herunterladen",
  "Remove": "Entfernen", "Plate is empty: print next": "Platte ist leer: nächsten Druck starten",
  "Plate is empty: resume with next": "Platte ist leer: mit nächstem Druck fortsetzen", "Nothing is waiting.": "Nichts in der Warteschlange.",
  "Layer {a} / {b}": "Schicht {a} / {b}", "{time} left": "noch {time}", "Nozzle {t} °C": "Düse {t} °C", "Bed {t} °C": "Bett {t} °C",
  "No printer found in the Bambu Lab integration.": "Kein Drucker in der Bambu-Lab-Integration gefunden.",
  // printer states
  "idle": "bereit", "prepare": "bereitet vor", "slicing": "slict", "running": "druckt", "pause": "pausiert", "finish": "fertig",
  "failed": "fehlgeschlagen", "offline": "offline", "unknown": "unbekannt", "init": "startet",
  // pipeline and job states
  "waiting": "wartet auf Freigabe", "uploading": "überträgt", "printing": "druckt", "halted": "angehalten",
  "queued": "eingereiht", "sliced": "gesliced", "done": "fertig", "error": "Fehler",
};
// Messages of the server.
const DE_SERVER = [
  [/^preparing presets$/, "Profile werden vorbereitet"], [/^slicing( .*)?$/, "wird gesliced$1"],
  [/^copies cannot be arranged, one print per copy$/, "Kopien passen nicht zusammen auf eine Platte, je Kopie ein Druck"],
  [/^(\d+) plate\(s\) added to the pipeline of (.*?)(?:, (first print starting|not started: .*))?$/,
    (_, n, p, rest) => `${n} Platte(n) in der Pipeline von ${p}` + (rest ? `, ${tr(rest)}` : "")],
  [/^first print starting$/, "erster Druck startet"], [/^not started: (.*)$/, (_, m) => `nicht gestartet: ${tr(m)}`],
  [/^other prints are waiting$/, "andere Drucke warten"],
  [/^(.*) is not ready \(status: (.*)\)$/, (_, p, s) => `${p} ist nicht bereit (Status: ${t(s)})`],
  [/^a print of the pipeline is still running$/, "ein Druck der Pipeline läuft noch"], [/^pipeline is empty$/, "die Pipeline ist leer"],
  [/^print stopped \(status: (.*)\)$/, (_, s) => `Druck gestoppt (Status: ${t(s)})`],
  [/^printer did not start the print$/, "der Drucker hat den Druck nicht gestartet"],
  [/^print start failed: (.*)$/s, (_, m) => `Druckstart fehlgeschlagen: ${tr(m)}`],
  [/^app restarted during the print start, check the printer$/, "App wurde während des Druckstarts neu gestartet, bitte Drucker prüfen"],
  [/^every used filament needs a tray$/, "jedes verwendete Filament braucht ein Fach"],
  [/^mixing external spool and AMS is not supported$/, "externe Spule und AMS lassen sich nicht mischen"],
  [/^(.*): (\d+) g needed, (\d+) g left on the spool$/, "$1: $2 g nötig, nur noch $3 g auf der Spule"],
  [/^filament library not checked: (.*)$/s, "Filamentbibliothek nicht geprüft: $1"],
  [/^MakerWorld download needs a Bambu account login$|^needs a Bambu account login$/, "Dafür ist die Anmeldung im Tab Konto nötig"],
  [/^Bambu cloud token rejected, please log in again$/, "Bambu-Anmeldung abgelaufen, bitte neu anmelden"],
  [/^login failed: (.*)$/s, "Anmeldung fehlgeschlagen: $1"], [/^(2FA )?code rejected: (.*)$/s, "Code abgelehnt: $2"],
  [/^not a MakerWorld model URL.*$/, "kein Link zu einem MakerWorld-Modell (erwartet: …/models/<Nummer>…)"],
  [/^print profile of the URL not found in this model$/, "Druckprofil aus dem Link gibt es bei diesem Modell nicht"],
  [/^only \.stl and \.3mf files$/, "nur .stl- und .3mf-Dateien"], [/^cannot read (.*)$/s, "nicht lesbar: $1"],
  [/^uploaded file not found$/, "Datei nicht mehr vorhanden, bitte neu laden"],
  [/^copies must be (\d+) to (\d+)$/, "Kopien: $1 bis $2"], [/^printer required$/, "bitte einen Drucker wählen"],
  [/^model too large for the 3D preview$/, "Modell zu groß"], [/^print status sensor of ha-bambulab not found or disabled$/,
    "Statussensor von ha-bambulab fehlt oder ist deaktiviert"],
];
const LANG = navigator.language.toLowerCase().startsWith("de") ? "de" : "en";

function t(text, values = {}) {
  return ((LANG === "de" && DE[text]) || text).replace(/\{(\w+)\}/g, (m, k) => values[k] ?? m);
}
function tr(message) {
  if (LANG !== "de") return message;
  if (DE[message]) return DE[message];
  const rule = DE_SERVER.find(([pattern]) => pattern.test(message));
  return rule ? message.replace(rule[0], rule[1]) : message;
}

document.documentElement.lang = LANG;
document.querySelectorAll("[data-t]").forEach(e => { e.textContent = t(e.textContent); });
document.querySelectorAll("[data-t-label]").forEach(e => {
  e.setAttribute("aria-label", t(e.dataset.tLabel));
  if (e.type === "text") e.placeholder = t(e.dataset.tLabel);
});
