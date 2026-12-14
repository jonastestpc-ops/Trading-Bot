# KI-gestuetztes Paper-Trading-Dashboard (nur Simulation)

Dieses Projekt ist ein lokal laufendes Lern- und Experimentierprojekt fuer ein Paper-Trading-Dashboard.
Es simuliert Strategien mit virtuellem Geld auf Basis historischer oder lokal geladener Kursdaten.

## Wichtiger Hinweis

- **Standard ist und bleibt Paper-Trading / Simulation.**
- **Phase 1 hat nur die Architektur fuer einen spaeteren Live-Betrieb geschaffen. Keine echten Live-Orders.**
- **Phase 3 hat eine unabhängige Risiko-Schicht und einen Not-Aus ergänzt. Paper bleibt Standard.**
- **Phase 4 erlaubt nur lesende Sandbox-Prüfung und Order-Vorschau. Kein Testnet-Orderversand.**
- **Phase 5 ergänzt ein sehr strenges, gespeichertes Freigabe-Gate. Es allein erlaubt keine Live-Orders.**
- **Phase 6: kleiner Live-Pilot vorbereitet. Standardmäßig gesperrt; nur Limit-Orders, per-Order-Bestätigung, Kraken, 50 EUR.**
- **Keine Wallet-, Seed-Phrase- oder Private-Key-Unterstuetzung.**
- Ergebnisse sind unsicher und **garantieren keine Gewinne**.
- Das Projekt ist **keine Finanzberatung**.

## Live-Ausbau: Status nach Phase 1

- Die Ausfuehrungsschnittstelle in `src/execution.py` wurde um `place_order`, `cancel_order`,
  `get_order_status`, `get_open_orders`, `get_balances` und `get_positions` erweitert.
- Der ccxt-Adapter liegt getrennt in `src/live/`; Paper-Module wurden nicht mit Live-Code vermischt.
- **Kraken bleibt der Live-Default.** Kraken bietet in ccxt jedoch keinen Spot-Testnet-Endpunkt.
  Sandbox ist daher nur mit einer Boerse erlaubt, die ein echtes Testnet meldet (z. B. Binance).
- **Live-Orders sind in Phase 1 hart deaktiviert** und werden fruehestens in Phase 6 nach Freigabe
  und ausdruecklicher Bestaetigung freigeschaltet.
- Die Live-Gates pruefen: `LIVE_TRADING_ENABLED=true`, die manuelle Bestaetigung
  `ICH BESTÄTIGE LIVE-HANDEL MIT ECHTEM GELD`, das Freigabe-Gate aus Phase 5 und ein gesetztes
  Kapitallimit (Startwert 50 EUR). Das Freigabe-Gate ist heute noch nicht bestanden.
- API-Schluessel werden ausschliesslich aus `.env` gelesen (Vorlage: `.env.example`).
  Sie duerfen **nur handeln, nicht abheben**. Keine Seed-Phrase, kein Private Key.
  Falls die Boerse IP-Whitelist anbietet: vor dem Start aktivieren. Schluessel werden in Fehlermeldungen maskiert.

## Order-Robustheit: Status nach Phase 2

- Alle Orderpfade laufen ueber das generische ccxt-Interface; Strategie- und Risiko-Schicht bleiben
  boersenunabhängig. Es gibt keine Binance-Sonderlogik in der Kernlogik.
- Orders bekommen eine eigene `client_order_id`. Ein erneuter Aufruf mit derselben ID sendet nichts
  erneut, sondern liefert den bekannten Status zurueck.
- Lebenszyklus: `new`, `submitted`, `partially_filled`, `filled`, `canceled`, `rejected`, `expired`,
  `unknown`. Teilfuellungen werden als gefuellte Restmenge weiterverfolgt.
- Vor dem Senden werden Marktregeln (Aktivstatus, Lot-Size, Preis-/Mengenpraezision,
  Mindest-Orderwert) aus ccxt gelesen und gueltige Limit-Orders gebaut. Eine Slippage-Obergrenze
  wird auf den Limit-Preis angewendet; Market-Orders ohne Preisgrenze gibt es nicht.
- Nur fluechtige Netzwerkfehler werden mit exponentiellem Backoff retryt. Nach einem unklaren
  Orderstatus wird zuerst der Status bei der Boerse abgefragt; nie blind erneut gesendet.
- Beim Start und auf Anfrage werden lokale Positionen mit den Boersen-Salden abgeglichen. Bei
  Abweichung wird der Handel gestoppt und ein Alarm ausgelöst. Dafür muss die aufrufende Schicht
  einen `local_positions_provider` uebergeben; ohne diesen ist der Abgleich nicht moeglich.
- Nach Einstiegen wird, sofern ccxt die Boerse als unterstuetzt meldet, eine echte
  Stop-Loss-Order mit `reduceOnly` gesetzt. Ohne Boersenunterstuetzung wird der Grund protokolliert
  und kein stiller Ersatz behauptet.
- Die Tests simulieren Timeout, Teilfuellung, Ablehnung, doppelten Aufruf,
  Verbindungsabbruch mitten in der Order, Regelverstoesse, Retry-Backoff und Reconciliation.
  Das ist kein Nachweis fuer reale Boersenfillings; echte Tests folgen erst in Phase 6.

## Unabhängige Risiko-Schicht: Status nach Phase 3

- `src/live/risk.py` ist deterministisch, importiert keine Boersen-Bibliothek und enthaelt keine
  Zugangsdaten. Die KI-Schicht kann eine Order nicht direkt an die Boerse geben; jede Order muss
  ueber den Adapter und damit durch `guard.authorize(order)`.
- Konservative Startlimits: **max. 15 % pro Coin**, **max. 3 offene Positionen**,
  **max. 1 % Risiko je Trade**, **3 % Tagesverlust**, **8 % Drawdown**,
  **mind. 1 Mio. USD 24h-Volumen** und **max. 0,5 % Spread**.
  Fehlende Marktwerte fuehren zum Blockieren, nicht zum Erlauben.
- Kaeufe brauchen einen Stop-Preis unterhalb des Einstiegs; das 1 %-Risikobudget wird daraus
  berechnet. Verkaeufe sind auf das Reduzieren vorhandener Positionen begrenzt.
- `create_execution_adapter("sandbox", ...)` und `create_guarded_ccxt_adapter(...)` verlangen
  jetzt eine Risiko-Schicht. Die Low-Level-Funktion `create_ccxt_adapter(...)` bleibt nur fuer die
  Phase-1/2-Tests und darf nicht fuer spaeteren Live-Betrieb ohne Guard verwendet werden.
- Der Not-Aus wirkt ueber **beide** Dateien `KILL` im Projektstamm und `data/LIVE_KILL`.
  Jede vorhandene Datei blockiert sofort neue Orders – auch ohne Guard, direkt im Adapter.
  Das gilt auch für boersenzeitige Schutz-Stopps. Beide Dateien sind gitignoriert und enthalten
  keine Geheimnisse.
- Im Dashboard ist der rote **NOT-AUS**-Knopf immer oben sichtbar. Die Freigabe erfordert den
  exakten Satz **`ICH BESTÄTIGE DIE FREIGABE DER RISIKO-SCHICHT`**; ein Tippfehler bleibt wirkungslos.
- Tests decken Allocation, 1 %-Risiko, Positionsanzahl, Volumen, Spread, Tagesverlust, Drawdown,
  Reduzier-Regel, fehlende Daten, Guard-Blockade, Not-Aus und die UI-Freigabe ab.
  Das ist weiterhin **kein Profit-Nachweis** und kein Test auf einer echten Boerse.

## Read-only Sandbox und Order-Vorschau: Status nach Phase 4

- Die Umgebungen bleiben strikt getrennt: `paper` (Standard), `sandbox` (nur lesend), `live`
  (weiter bis Phase 6 gesperrt). Ein Import der Paper-App laedt **kein** ccxt.
- Im Dashboard gibt es **keine Live-Schaltfläche**, keine API-Key-Felder und keine
  Bestätigungs-Checkbox für echten Handel. Der rote Not-Aus bleibt immer oben sichtbar.
- Der Bereich **Sandbox & Order-Vorschau (read-only)** wird nur nach einem expliziten Buttonaufruf
  aktiv. Er liest Marktliste, Ticker, Salden und offene Orders über generische ccxt-Methoden;
  dann werden deterministic `MarketSnapshot`/`RiskState` fuer die Risiko-Schicht gebaut.
- Für die read-only Prüfung ist nur Binance-Testnet freigegeben. Sie verlangt
  `SANDBOX_TRADING_ENABLED=true` und ein positives Kapitallimit. Fehlende Salden oder Marktwerte
  führen zum Blockieren, nicht zu einer angenommenen Freigabe.
- Es werden **keine Orders gesendet, storniert oder geändert**. Die Order-Vorschau zeigt Symbol,
  Seite, Menge, Limitpreis, geschätzten Wert, konservative Gebührenannahme (0,1 %), Stop-Preis
  und die Entscheidung der Risiko-Schicht an.
- Tests decken Modus-Trennung, read-only Gates, ausschliesslich lesende Exchange-Aufrufe,
  fehlgeschlagene Daten, Vorschau und das Dashboard ab. Auch diese Exchange-Doubles sind
  **kein Nachweis für reale Boersenfillings**.

## Freigabe-Gate: Status nach Phase 5

- Das Gate ist **sehr streng** und bewertet ausschliesslich einen chronologischen
  Out-of-Sample-Lauf: mindestens 60 Trainingszeilen und 100 OOS-Zeilen, mindestens
  100 abgeschlossene Verkaufs-Trades, Netto-PnL nach Gebühren/Slippage > 0, maximal
  10 % Drawdown, Profit Factor >= 1,3 und Sharpe >= 0,5.
- Parameter müssen vor dem Test fixiert sein, die Ausführung erfolgt erst im nächsten Bar,
  Gebühren und Slippage müssen gebucht sein. Fehlende oder ungueltige Daten sperren das Gate.
- Die Auswertung läuft in einer **temporären Datenbank** und verändert das historische
  Paper-Konto nicht. Der Bericht wird in SQLite gespeichert (`release_gate_reports`);
  `src/live/gates.py` liest ausschliesslich diesen Bericht. Es gibt **kein manuelles Override**.
- Im Tab **Historischer Backtest → 3. Start & Kontrolle** zeigt das Panel **Freigabe-Gate (Phase 5)**
  die Kriterien und den letzten Bericht. Die Auswertung muss explizit per Button ausgelöst werden;
  eine Bestätigung stellt sicher, dass die Parameter vor dem OOS-Test fixiert wurden.
- Ein bestandenes Gate ist **notwendig, aber nicht hinreichend**: Live-Orders bleiben bis Phase 6
  hart deaktiviert. Auch mit `LIVE_TRADING_ENABLED=true` und korrekter Bestätigung blockiert der
  Adapter weiterhin mit `Phase 6`.
- Es gibt weiterhin keine Live-Schaltfläche und keine API-Key-Felder im Dashboard. Ein bestandenes
  Gate ist **kein Gewinnversprechen** und kein Nachweis für reale Boersenfillings.

## Live-Pilot: Status nach Phase 6

- Phase 6 vorbereitet einen **kleinen, maximal 50 EUR begrenzten** Live-Pfad für Kraken.
- Live ist standardmäßig gesperrt. Aktivierung verlangt `LIVE_TRADING_ENABLED=true`, die exakte
  Prozess-Phrase `ICH BESTÄTIGE LIVE-HANDEL MIT ECHTEM GELD`, ein bestandenes Phase-5-Gate,
  die vorhandene Risiko-Schicht und einen inaktiven Not-Aus.
- Die UI enthält keine API-Key-/Secret-Felder. API-Credentials werden ausschließlich aus `.env`
  gelesen und müssen trade-only sein. IP-Whitelist wird empfohlen.
- Phase 6 erlaubt zunächst **nur Limit-Orders**. Jede Order benötigt zusätzlich die exakte
  Live-Phrase erneut sowie eine eigene Checkbox-Bestätigung.
- Der Live-Pilot sendet in der aktuellen Phase noch keine echte Order. Die UI prüft die Gates,
  erzeugt aber absichtlich keinen Exchange-Client und ruft keine `createLimitOrder`-Methode auf.
- Ein bestehendes Schutz-Stopp-System und die Phase-2-Recovery-/Reconciliation-Regeln bleiben
  verpflichtend. Fehlende Daten, Kill-Dateien oder unvollständige Gates führen zu Blockade.

## Schnellstart (Windows, ohne PowerShell)

Im Projektordner per Doppelklick:

1. `1_START_Dashboard.bat` (startet Dashboard und oeffnet Browser)
2. `2_OEFFNEN_Dashboard.bat` (oeffnet nur die URL, falls schon gestartet)
3. `3_STOPPEN_Dashboard.bat` (stoppt den lokalen Dashboard-Prozess auf Port 8501)

Dashboard-URL: `http://127.0.0.1:8501`

## Start im UI (3 Schritte)

1. In der Sidebar **Daten laden / aktualisieren** klicken (Beispieldaten sind Standard).
2. Im Tab **Einstellungen** Strategie/Risiko pruefen und den Sicherheits-Haken setzen.
3. Oben auf **Start** klicken. **Pause/Fortsetzen** hält den Lauf an einer Kurszeile an; **Stop** beendet ihn nach der aktuellen Zeile.

## Was die App kann

- CSV-Kursdaten laden und validieren
- Optionale oeffentliche Kursquelle ohne API-Key versuchen (nur wenn erreichbar)
- Virtuelles Portfolio verwalten (Einzahlung, Auszahlung, Reset mit Bestaetigung)
- Strategien simulieren: Buy & Hold, SMA-Crossover, einfache ML-Klassifikation
- Backtest mit Gebuehren/Slippage und ohne Look-ahead-Bias (naechster Open/Close)
- Ziel- und Risikoregeln (z. B. Ziel erreicht -> keine neuen Kaeufe, Verlustlimits)
- Kennzahlen, Charts, Trade-Log, Ereignis-Log und CSV-Export
- Neuer **Krypto-Radar**: Top 20/50/100 nach Marktkapitalisierung scannen, technische Indikatoren und 7-Tage-ML-Prognosen sortieren, plus chronologischer historischer Holdout
- Neuer **Live-Paper-Bot**: öffentlicher Binance-Spotkurs, virtuelles Mehrcoin-Konto, laufende Positions-/Trade-Anzeige sowie Start/Pause/Stop; keine Börsenorders oder Zugangsdaten
- Neuer **Mehrcoin-Paper-Backtest**: bis zu 730 Tage, liquide Top-Coins, Stop-Loss, 1%-Risikobudget je Trade, höchstens 3 offene Positionen sowie Tages-/Drawdown-Kill-Switch; separate lokale Paper-Protokolle und CSV-Export
- Mindest-Bargeldreserve, begrenzte Gebühren/Slippage und sichere Wiederholung nach bestätigtem Reset
- Getrennte Ausführungsschnittstelle: Paper ist Standard, Sandbox-Adapter ist vorbereitet, Live-Orders bleiben bis Phase 6 gesperrt

## Krypto-Paper, Radar und Backtests

Die **Startseite** zeigt das virtuelle Krypto-Portfolio; im Tab **Live-Paper** findest du laufende Kurse, gehaltene Positionen, Stopps und ein nachvollziehbares Kauf-/Verkaufsprotokoll. Die Kurse kommen über öffentliche, schreibgeschützte Binance-Spot-Marktdaten. Streamlit aktualisiert die Ansicht alle 15 Sekunden; der Bot fragt Preise standardmäßig alle 30 Sekunden ab. Es gibt keine API-Schlüssel, Wallet- oder Orderverbindung. Der Lauf kann nach einem App-Neustart manuell fortgesetzt werden.

Im Tab **Krypto-Radar** kannst du Top 20, 50 oder 100 nach Marktkapitalisierung scannen. Die Rangliste zeigt liquide Nicht-Stablecoin-Märkte mit Kurs-/Marktdaten, RSI, MACD, gleitenden Durchschnitten, annualisierter 20-Tage-Volatilität, einer Logistic-Regression-Prognose für die nächsten 7 Tage und einer chronologischen Holdout-Trefferquote. Der separate Mehrcoin-Paper-Backtest nutzt eine feste technische Strategie, einen 1%-Risikobudget-Ansatz, Stops und Verlustlimits. Preise und Gebühren sind USDT, keine EUR-Steuerwerte. Details: `docs/KRYPTO_RADAR.md`, `docs/KRYPTO_PAPER_BACKTEST.md` und `docs/KRYPTO_LIVE_PAPER.md`.

Der Radar verwendet ausschließlich öffentliche GET-Marktdaten (CoinPaprika für Universe/Marktkapitalisierung, Binance-Public-Spotdaten für OHLCV). Es gibt keine API-Schlüssel, Wallet- oder Orderverbindung. Märkte ohne eindeutiges handelbares Binance-USDT-Paar oder mit zu wenig Historie werden mit einem Status statt mit einer erfundenen Prognose angezeigt.

## Voraussetzungen

- Windows/macOS/Linux
- Python 3.11+ (getestet lokal mit Python 3.14 + `.venv`)

## Manuelle Installation

```bash
python -m venv .venv
```

Windows:
```bash
.venv\Scripts\activate
```

macOS/Linux:
```bash
source .venv/bin/activate
```

Dann:
```bash
pip install --upgrade pip
pip install -r requirements.txt
```

## Manueller Start

```bash
streamlit run src/app.py
```

## Tests ausfuehren

Windows (empfohlen, wegen lokaler Temp-Berechtigungen):
```powershell
.\.venv\Scripts\python -m pytest -q --basetemp=.tmp_pytest -p no:cacheprovider
```

## Projektstruktur

```text
.
|- 1_START_Dashboard.bat
|- 2_OEFFNEN_Dashboard.bat
|- 3_STOPPEN_Dashboard.bat
|- dashboard_process.ps1 (sicherer Projektprozess-Start/Stop)
|- README.md
|- .env.example (Vorlage ohne echte Werte; .env bleibt gitignoriert)
|- requirements.txt (inkl. ccxt und python-dotenv)
|- pytest.ini
|- .streamlit/
|  `- config.toml
|- data/
|  `- sample_prices.csv
|- docs/
|- src/
|  |- app.py (Einstieg: Tabs + Orchestrierung)
|  |- ui_common.py (gemeinsame UI-Helfer, Konstanten, Datenladen)
|  |- ui_historical.py (Historischer Backtest: Daten/Strategie/Start/Ergebnis)
|  |- ui_crypto.py (Krypto-Radar, Mehrcoin-Backtest, Live-Paper-Panel)
|  |- ui_risk.py (immer sichtbarer Not-Aus und phrase-geschützte Freigabe)
|  |- ui_sandbox.py (read-only Sandbox-Prüfung und Order-Vorschau)
|  |- ui_release_gate.py (Phase-5-Bericht und isolierte OOS-Auswertung)
|  |- execution.py (getrenntes Adapter-Interface; Paper ist Standard)
|  |- live/ (Gates, Config, geschützter ccxt-Adapter; keine Wallet)
|  |  |- config.py (Konfiguration ohne Secrets)
|  |  |- gates.py (Start-Gates fuer Sandbox/Live)
|  |  |- release_gate.py (sehr strenge OOS-Kriterien, kein Orderversand)
|  |  |- release_gate_store.py (SQLite-Bericht, rein lesend fuer die Start-Gates)
|  |  |- adapter.py (generischer ccxt-Adapter, Maskierung, Live-Orders gesperrt)
|  |  |- order_lifecycle.py (Idempotenz und Statusverlauf)
|  |  |- order_validation.py (Lot-Size, Precision, Min-Notional, Slippage-Cap)
|  |  |- retry.py (Backoff und Rate-Limit)
|  |  |- reconciliation.py (Abgleich lokal gegen Boersensalden)
|  |  |- stops.py (boersenzeitige Schutz-Stopps ueber ccxt)
|  |  |- risk.py (deterministische, unabhängige Live-Risiko-Schicht)
|  |  |- kill_switch.py (beide Not-Aus-Pfade, exakter Reset-Satz)
|  |  |- market_data.py (ccxt-Daten zu RiskState/MarketSnapshot; kein ccxt-Import)
|  |  |- sandbox_gates.py (read-only Sandbox-Freigabe aus .env)
|  |  |- sandbox.py (ausschliesslich lesende Testnet-Prüfung, lazy importiert)
|  |  `- preview.py (side-effect-freie Order-Vorschau)
|  |- simulation_control.py
|  |- backtest.py
|  |- data_sources.py
|  |- data_validation.py
|  |- db.py
|  |- features.py
|  |- crypto_market_data.py (öffentliche, schreibgeschützte Marktdaten)
|  |- crypto_indicators.py (RSI, MACD, MAs, Volatilität)
|  |- crypto_ml.py (7-Tage-Prognose und chronologischer Holdout)
|  |- crypto_scanner.py (Top-Markt-Cap-Rangliste)
|  |- crypto_paper.py (Mehrcoin-Simulation, Positionsgrößen, Stops, Kill-Switch, lokales Audit-Log)
|  |- crypto_paper_live.py (laufendes virtuelles Konto, öffentliche Kursabfrage, Start/Pause/Stop)
|  |- metrics.py
|  |- ml_model.py
|  |- portfolio.py
|  |- risk_rules.py
|  |- strategies.py
|  `- utils.py
`- tests/
```

## Bekannte Grenzen

- Oeffentliche Datenquellen koennen verzoegert, limitiert oder nicht erreichbar sein.
- Simulationen vereinfachen reale Maerkte (Liquiditaet, Spreads, Teilfuellungen, News etc.).
- ML-Signale sind einfache Lernmodelle und keine verlaesslichen Prognosen.
- Die Phase-3-Risiko-Schicht begrenzt Risiko, verhindert aber keine Verluste und beweist keine Rendite.
  Sie ist nur wirksam, wenn der Adapter mit einem Guard erstellt wird; Live bleibt bis Phase 6 gesperrt.
- Alte historische Kursdaten können offline simuliert werden; das Kursalter wird angezeigt, blockiert Backtests aber nicht.
- Ein neuer Lauf verlangt nach dem ersten Backtest einen bestätigten Kontoreset, damit Zeitreihen nicht vermischt werden.
- Die Live-Architektur ist Phase 1: keine echten Orders, kein Robustheits-, Kosten- oder Profitnachweis.
- Kraken hat in ccxt keinen Spot-Testnet-Endpunkt; Sandbox braucht eine passende Boerse (z. B. Binance).

Weitere Details: `docs/EINSCHRAENKUNGEN_UND_ANNAHMEN.md` und `docs/ECHTE_HANDELS_SCHNITTSTELLE_PLAN.md`.
