# Plan-Triage 2026-07-19 (Nachzuegler)

Diese Repos fehlten in der Haupt-Triage vom selben Tag; der neue
Repo-Drift-Check hat sie am ersten Lauf gefunden. Verfahren identisch:
Klassifikation gegen den CODE, jedes DONE adversarial gegengeprueft.

## docs/superpowers/plans/2026-05-14-classmatcher-auto-update.md

**Urteil: DONE** (Konfidenz high)

Plan für die Auto-Update-Funktion von ClassMatcher (Update-Modul, Flask-Routen, Frontend-Banner, CI-Publish per FTP, Doku). Refutations-Versuch fehlgeschlagen: jeder substanzielle Deliverable existiert im Code, das Feature ist seit v1.6.0 live und wurde bis v1.6.26 weiterentwickelt (SHA-256-Prüfsummen, Windows-Auto-Replace, CI-Guards).

Belege: Alle Plan-Deliverables im aktuellen Baum verifiziert: /home/neo/projects/ClassMatcher/update.py (check_for_update Z.125, download_update Z.178, update_check=off Z.139, MANIFEST_URL Z.39), tests/test_update.py läuft mit 24/24 grün (Plan sah 9 vor, wurde erweitert, u.a. Path-Traversal-Test), app.py Routen /api/check-update Z.223 + /api/download-update Z.240, static/index.html #update-banner Z.12-15 UND Hilfe-Modal-FAQ-Zeile Z.403-404, static/app.js checkUpdate Z.132 / downloadUpdate Z.136 / checkForUpdate() Z.1290 / init()-Aufruf Z.1380, static/style.css #update-banner Z.1163ff, .github/workflows/build.yml publish-Job Z.169, README.md "## Auto-Update" Z.86, APP_VERSION "1.6.26". Voraussetzungen (FTP-Secrets, Webspace, Test-Release) belegt durch laufende Releases: Tags bis v1.6.9+ und Commits 595df1a (SHA-256 in version.json), 9792f91 (Post-Publish-Smoke-Check), 27653ec/37afaea (Updater-QA v1.6.26), 6b473eb (Update-Kette absichern).

## docs/superpowers/plans/2026-06-16-schueler-hinzufuegen.md

**Urteil: DONE** (Konfidenz high)

Der Plan beschreibt das Feature "Schüler:in manuell hinzufügen" (Sidebar-Button, modus-adaptives Modal, POST /api/add-student, additives Wunsch-Update, sofortige Einsortierung, Tests, Version-Bump). Der Refutations-Versuch fand kein einziges ungeliefertes Deliverable: jede geplante Funktion, jedes UI-Element und jeder geplante Test existiert im aktuellen Code, die Implementierung übertrifft den Plan sogar (State-Rollback bei Zuweisungsfehler plus Extra-Tests), und alle Tests inkl. Golden-Master laufen heute grün.

Belege: Backend: /home/neo/projects/ClassMatcher/matcher.py:183 _student_wishes, :234 add_student_wishes, :279 build_manual_student; app.py:80 _pending_count, :494 _assignment_payload (pendingCount :542), :572 Route /api/add-student mit allen Plan-Validierungen plus deepcopy-Rollback (Commit 3c004ba). Frontend: static/index.html:55 #btn-add-student, :238 #add-student-modal, 8 data-mode-Attribute, :23 Version-Span; static/app.js:58 api.addStudent, :906/:915/:942 validateAddStudentForm/openAddStudentModal/collectAddStudentForm, init-Verdrahtung ab :1533; static/style.css:1188-1201 as-form-Styles. Tests: tests/test_add_student.py enthält alle 14 geplanten Tests (Zeilen 19-248) plus 2 Extras. Live ausgeführt am 19.07.: test_add_student.py 19 passed, gesamte Suite 43 passed, tests/run_golden.py PASS 6/6 (Exit 0). Commits ffe64fa..a4e81cc decken Tasks 1-9 ab, a4e81cc bumpt APP_VERSION auf 1.6.24 (aktuell 1.6.26 durch Folge-Releases fc5f880/27653ec).
