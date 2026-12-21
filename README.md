# ClassMatcher – Schiller-Klassen-Mixer

Web-basiertes Tool zur **Zusammenstellung neuer 5. Klassen** am Schiller-Gymnasium Offenburg. Nimmt die CSV-Liste der Anmeldungen, wertet Freundeswünsche per Fuzzy-Matching aus und verteilt die Kinder anschließend auf Klassen – unter Beachtung von Profilen, Geschlechter­balance, Unvereinbarkeiten und manuell gesetzten Locks.

> **Zielgruppe:** Stufenleitung / Organisations­team, das einmal pro Schuljahr aus den eingegangenen Anmeldungen die neuen 5er-Klassen einteilt.

## Features

- **CSV-Import** aus dem schulinternen Anmeldesystem (Name, Profil, Geschlecht, Freundeswünsche, abgebende Schule, 2. Fremdsprache, …)
- **Fuzzy-Matching** der Freundeswünsche: `"Lena Müller"`, `"Lena M."`, `"lena mueller"` werden dem­selben Schüler zugeordnet. Unklare Fälle landen in einer Liste offener Wünsche zur manuellen Auflösung.
- **Zuweisungs-Algorithmus** per **Simulated Annealing**, gewichtet nach:
  - Freundes­wünsche erfüllen
  - Geschlechter­balance pro Klasse
  - maximale Klassen­größe einhalten
  - „darf nicht mit X in eine Klasse" (Konflikt-Liste)
  - vorhandene Profile (Streicher­klasse, Sprachprofil, …)
- **Drag & Drop** in der Oberfläche: einzelne Kinder fixieren (Lock) oder zwischen Klassen verschieben
- **Eigene Klassen­namen** frei vergeben
- **Alles In-Memory** – keine Daten­bank, keine Datenspeicherung auf dem Server. Schließen = Daten weg (deshalb der Hinweis „CSV sicher aufbewahren / Stand exportieren").

## Architektur

```
Browser (HTML + JS + Drag&Drop)
        │  fetch/JSON
        ▼
Flask-Backend (app.py)            ← REST-Endpunkte, In-Memory-State
        │
        ▼
matcher.py                        ← CSV-Parsing, Fuzzy-Matching,
                                    Simulated Annealing
```

| Datei | Zweck |
|-------|-------|
| `app.py` | Flask-Server, REST-API, hält den Anwendungszustand (`_state`) |
| `matcher.py` | CSV-Parser, Namens-Normalisierung, Fuzzy-Match, Zuweisungs-Algorithmus |
| `static/` | Frontend (HTML, CSS, JS, Logo) |
| `build_dmg.sh` | Baut lokal ein unsigniertes macOS-App-Bundle + DMG (Testzwecke) |
| `macos/notarisieren.sh` | CI: Notarisierung bei Apple + Ticket anheften |
| `build_windows.bat` | Erstellt Windows-Standalone via PyInstaller |
| `build_linux.sh` | Baut die Linux-Fassung als einzelne Programmdatei (`dist/Schiller-Klassen-Mixer`) |
| `Schiller-Klassen-Mixer.spec` | PyInstaller-Spec |

## Lokal starten (Entwicklung)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install flask
python app.py
# → http://localhost:5001
```

## Verteilung an Kolleginnen / Kollegen

### macOS

Die offizielle DMG baut GitHub Actions (`.github/workflows/build.yml`) bei jedem
`v*`-Tag: mit **Developer ID** des Schulteams signiert, mit Hardened Runtime,
von Apple **notarisiert** und mit angeheftetem Ticket (App und DMG). Gatekeeper
fragt beim ersten Start nur einmal „Öffnen?“, ohne Umweg über die Systemeinstellungen.

Dafür braucht das Repo fünf Secrets:

| Secret | Inhalt |
|--------|--------|
| `MACOS_CERT_P12` | Zertifikat „Developer ID Application“ mit privatem Schlüssel, als `.p12` exportiert, **base64** |
| `MACOS_CERT_PASSWORD` | Passwort des `.p12`-Exports |
| `NOTARY_KEY_P8` | App-Store-Connect-API-Schlüssel (`AuthKey_….p8`, Rolle „Developer“), Dateiinhalt unverändert |
| `NOTARY_KEY_ID` | Key-ID dieses Schlüssels |
| `NOTARY_ISSUER_ID` | Issuer-ID des Teams |

Ohne diese Secrets baut `main` weiter unsigniert; ein Release-Tag bricht dann
im Mac-Job ab. Developer-ID-Zertifikate kann nur der Kontoinhaber des
Apple-Entwicklerkontos anlegen; sie laufen nach fünf Jahren ab (Erneuerung =
neues `.p12` in `MACOS_CERT_P12`, bereits ausgelieferte Versionen bleiben gültig).

`./build_dmg.sh` baut lokal eine **unsignierte** DMG (nur zum Testen; Erststart
per Rechtsklick → Öffnen).

### Windows
```cmd
build_windows.bat
```

### Linux
```bash
./build_linux.sh            # braucht flask, pyinstaller, certifi (Pillow fuers Menuesymbol)
```
Die offizielle Datei baut die CI auf Ubuntu 22.04 (glibc 2.35), damit sie auch
auf aelteren Systemen startet. Die Probe `tests/linux_update_probe.py` prueft
das echte Programm samt stillem Update (zwei Builds, der zweite mit
`APP_VERSION 99.0.0`). Die App ersetzt ihre eigene Datei im laufenden
Betrieb, traegt sich beim ersten Start ins Programmmenue ein
(`~/.local/share/applications`) und zieht den Eintrag nach, wenn die Datei
verschoben wurde.

## CSV-Format

Erwartete Spalten (UTF-8, `;` oder `,` getrennt):

| Spalte | Pflicht | Beschreibung |
|--------|---------|--------------|
| `ID` | ✓ | eindeutige Schüler-ID |
| `Name`, `Vorname`, `Rufname` | ✓ | Anzeige-Name wird aus Rufname (oder Vorname) + Name gebildet |
| `Geschlecht` | ✓ | für Balance-Metrik |
| `Profil1` | – | z. B. `5a`, `5z` (Streicherklasse). `NULL` → `5z` |
| `Klassenpartner` | – | Freitextfeld, wird per Fuzzy-Matching aufgelöst |
| `vorhKlasse` | – | vorherige Grundschul­klasse |
| `AbgebendeSchule` | – | für Berichte |
| `Fremdsprache2` | – | 2. Fremdsprache (Profilzuordnung) |
| `Geburtstag` | – | Anzeige |

Die Beispieldatei `Anmeldungen.csv` im Repo zeigt das erwartete Format (anonymisiert/synthetisch).

## Auto-Update

Beim Start prüft die App einmalig, ob auf `https://schiller-offenburg.de/classmatcher/`
eine neuere Version liegt. Falls ja, erscheint oben ein Banner mit Download-Knopf;
die neue Datei landet in `~/Downloads/`, der Datei-Tausch bleibt manuell. Der Check
ist gnädig (offline/Proxy → kein Banner, nie ein Fehler) und lässt sich über
`~/.classmatcher.cfg` mit `update_check=off` abschalten; ein expliziter Proxy geht
dort via `proxy=http://host:port`.

## Datenschutz

Personen­bezogene Daten (Namen, Geburtstage, Wünsche) werden **ausschließlich im Arbeitsspeicher** des lokal laufenden Servers gehalten. Es gibt keine persistente Speicherung, keine Cloud-Anbindung, keine Analytics. Beim Beenden der Anwendung sind alle Daten weg – explizit so entworfen, damit die DSGVO-Anforderungen einer schulischen Anwendung leicht einzuhalten sind.

## Lizenz

Apache License 2.0 – siehe [`LICENSE`](LICENSE).

## Kontext

Interne Verwaltungs­hilfe für das Schiller-Gymnasium Offenburg. Löst ein jährlich wiederkehrendes Puzzle („wer kommt mit wem in welche Klasse?"), das bisher von Hand in Excel gelöst wurde.
