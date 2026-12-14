# Einschränkungen und Annahmen

## Status nach Phase 1 (Live-Architektur)

- Paper ist weiterhin der einzige Default-Modus; bestehende Paper-Ergebnisse sind unveraendert.
- `src/execution.py` definiert jetzt eine gemeinsame Schnittstelle (`place_order`, `cancel_order`,
  `get_order_status`, `get_open_orders`, `get_balances`, `get_positions`). Eine spaetere
  On-Chain-Wallet-/DEX-Anbindung kann hinter dieser Grenze ergaenzt werden; sie existiert nicht.
- Der ccxt-Adapter liegt ausschliesslich in `src/live/`. Live-Orders bleiben in Phase 1 hart
  deaktiviert; Sandbox/Testnet ist nur mit Boersen erlaubt, die einen echten Testnet-Endpunkt melden.
- Kraken ist der Live-Default, bietet in ccxt aber keinen Spot-Sandbox-Endpunkt. Ein Kraken-Sandbox
  Start wird daher sicherheitshalber abgelehnt.
- Die Live-Gates verlangen `LIVE_TRADING_ENABLED=true`, die exakte manuelle Bestaetigung,
  ein bestandenes Phase-5-Gate und ein positives Kapitallimit (Startwert 50 EUR). Das Phase-5-Gate
  wird jetzt aus dem gespeicherten OOS-Bericht gelesen; ohne Bericht bleibt es **nicht bestanden**.
- API-Schluessel kommen nur aus `.env`, werden nie in Konfigurationsobjekte aufgenommen und in
  Fehlermeldungen maskiert. Nur Handelserlaubnis, keine Abhebungsrechte; keine Seed-Phrase und kein
  Private Key. IP-Whitelist wird in der README dokumentiert, falls die Boerse sie anbietet.
- Ein Nachweis über positive Rendite nach Kosten fehlt weiterhin. Das Phase-5-Gate bewertet jetzt
  einen chronologischen OOS-Lauf (siehe unten), ist aber kein Gewinnversprechen.
  Eine unabhängige Live-Risiko-Schicht wurde in Phase 3 ergänzt (siehe unten).

## Status nach Phase 2 (Order-Robustheit)

- Idempotente Orders, Lebenszyklus, Teilfüllungen, lokale Marktregel-Prüfung, Slippage-Cap,
  Retry-Backoff und Reconciliation sind implementiert und mit simulierten Fehlern getestet.
- Die Tests verwenden Exchange-Doubles. Es gibt **keinen** Beweis, dass eine reale Börse diese
  Antworten, Fills oder Stop-Orders identisch liefert; das wird erst in Phase 6 geprüft.
- Der Reconciliation-Abgleich ist nur so gut wie der übergebene `local_positions_provider`.
  Ohne diesen wird kein Abgleich behauptet.
- Boersenzeitige Stopps werden nur gesetzt, wenn ccxt supports meldet. Andernfalls wird der
  Grund gemeldet; ein interner Bot-Stopp ist in dieser Phase noch kein Ersatz dafür.
- Alle Regeln sind boersenunabhängig über ccxt implementiert. Es gibt keine Binance-Sonderlogik
  in Strategie- oder Risiko-Schicht.
- Reale Gebühren, Spread, Orderbuchtiefe, Teilfüllungen und Steuern sind weiterhin nicht
  vollständig modelliert; ein Profit-Nachweis nach Kosten fehlt weiterhin.

## Status nach Phase 3 (unabhängige Risiko-Schicht und Not-Aus)

- `src/live/risk.py` bewertet Orders ausschließlich aus übergebenen, einfachen Werten. Es importiert
  keine Börse, liest keine Zugangsdaten und hat keinen versteckten Zustand. Die KI-Schicht kann eine
  Order nur über den Adapter einreichen; dort wird `guard.authorize(order)` vor dem Senden gerufen.
- Die genehmigten Startwerte sind 15 % pro Coin, 3 offene Positionen, 1 % Risiko je Trade,
  3 % Tagesverlust, 8 % Drawdown, mindestens 1 Mio. USD 24h-Volumen und höchstens 0,5 % Spread.
  Fehlende Marktwerte sperren die Order; sie werden nicht als „unbedenklich“ interpretiert.
- Für Käufe ist ein Stop-Preis unterhalb des Einstiegs nötig. Ohne ihn wird nicht gerechnet und
  nicht gesendet. Verkäufe dürfen nur bestehende Positionen reduzieren.
- Der Not-Aus gilt für `KILL` im Projektstamm **und** `data/LIVE_KILL`. Einzelne vorhandene Datei
  genügt. Auch Schutz-Stopps werden dann nicht mehr an die Börse gesendet. Die Freigabe verlangt
  exakt `ICH BESTÄTIGE DIE FREIGABE DER RISIKO-SCHICHT`.
- `create_execution_adapter("sandbox", ...)` und `create_guarded_ccxt_adapter(...)` verlangen einen
  Guard. Die Low-Level-Fabrik `create_ccxt_adapter(...)` existiert weiter für Phase-1/2-Tests;
  ohne Guard ist sie für eine spätere Live-Anbindung nicht zulässig.
- Die Regeln begrenzen Risiko, garantieren aber keine Gewinne und ersetzen keine echte
  Marktdatenprüfung. Sie wurden mit simulierten Zuständen getestet, nicht auf einer echten Börse.

## Status nach Phase 4 (read-only Sandbox und Vorschau)

- Die Modi bleiben getrennt: `paper` ist Standard, `sandbox` ist in Phase 4 ausschließlich lesend,
  `live` bleibt bis Phase 6 gesperrt. Der Paper-Import lädt kein ccxt.
- Die Sandbox-Prüfung ist nur nach explizitem Buttonaufruf erlaubt und verlangt
  `SANDBOX_TRADING_ENABLED=true`, ein positives Kapitallimit und Binance-Testnet. Es gibt keine
  Live-Schaltfläche, keine API-Key-Felder und keine Order-Versand-Funktion in der UI.
- `src/live/sandbox.py` ruft nur `load_markets`, `fetch_ticker`, `fetch_balance`,
  `fetch_open_orders` und optional `fetch_positions`. Es werden keine Orders erzeugt, storniert
  oder geändert.
- `src/live/market_data.py` baut aus generischen ccxt-Antworten `MarketSnapshot` und `RiskState`.
  Fehlende Werte bleiben fehlend und die Risiko-Schicht blockiert. Tagesrealisiertes PnL und
  Trade-Anzahl sind nicht verfügbar und werden nicht erfunden.
- Die Order-Vorschau ist vollständig nebenwirkungsfrei. Die Gebührenannahme von 0,1 % dient nur
  der Anzeige; sie ist kein Boersenangebot und ersetzt keine echte Kostenrechnung.
- Die Prüfung wurde mit Exchange-Doubles getestet. Ein echter Testnet-Zugriff mit trade-only
  Keys, IP-Whitelist und anschließendem Key-Rotation muss bewusst separat durchgeführt werden.

## Status nach Phase 5 (Freigabe-Gate)

- Das Gate ist bewusst sehr streng: nur chronologischer Out-of-Sample-Test mit mindestens
  60 Trainingszeilen und 100 OOS-Zeilen, mindestens 100 abgeschlossenen Verkaufs-Trades,
  Netto-PnL nach Kosten > 0, maximal 10 % Drawdown, Profit Factor >= 1,3 und Sharpe >= 0,5.
- Parameter müssen vor dem Test fixiert sein, die Ausfuehrung erfolgt erst im naechsten Bar,
  Gebuehren und Slippage müssen gebucht sein. Fehlende Daten bedeuten immer „nicht bestanden“.
- Die Auswertung laeuft in einer temporaeren Datenbank. Das historische Paper-Konto wird nicht
  veraendert; nur der Bericht wird in `release_gate_reports` gespeichert.
- `src/live/gates.py` liest ausschliesslich den neuesten gespeicherten Bericht. Es gibt keinen
  manuellen Override und keine Umgebungsvariable, die ein bestandenes Gate erzwingt.
- Die UI zeigt Kriterien und letzten Bericht und erlaubt nur eine explizite Auswertung. Ein
  bestandenes Gate erlaubt weiterhin **keine** Live-Orders; diese bleiben bis Phase 6 gesperrt.
- Auch ein bestandenes Gate ist kein Beweis fuer reale Boersenfillings, keine Garantie fuer
  zukuenftige Gewinne und keine Finanzberatung. Reale Gebuehren, Spreads, Slippage und Steuern
  koennen abweichen.

## Status nach Phase 6 (Live-Pilot vorbereitet)

- Phase 6 ist als kleiner Kraken-Live-Pilot vorbereitet, aber noch ohne echten Orderversand.
- Die UI enthält keine Live-Schaltfläche ohne `LIVE_TRADING_ENABLED=true` und keine API-Key-/Secret-Felder.
- Eine echte Live-Order müsste Prozess-Phrase, exakte pro-Order-Phrase, Checkbox, bestandenes Phase-5-Gate,
  Risiko-Schicht, 50-EUR-Kapitalgrenze und inaktiven Not-Aus erfüllen. Keine dieser Bedingungen darf umgangen werden.
- Nur Limit-Orders sind vorgesehen; Market-Orders sind nicht freigegeben.
- Der bestehende Adapter ist in der Live-Fabrik weiterhin blockiert, bis ein separater Aktivierungspfad
  konsistent implementiert und geprüft ist. Schutz-Stops, Reconciliation und Recovery bleiben Pflicht.
- Auch nach Aktivierung gibt es keine Gewinn-Garantie und keinen Nachweis realer Fill-/Slippage-/Fee-Bedingungen.

## Wichtige Einschränkungen

- **Nur Paper-Trading/Simulation**: keine echten Orders. Phase 4 erlaubt optional eine lesende
  Binance-Testnet-Prüfung, aber keine Orderversendung.
- **Keine Gewinn-Garantie**: Ergebnisse sind hypothetisch und können stark abweichen.
- **Keine Finanzberatung**: das Projekt dient nur Lernen/Experimentieren.
- **Datenqualität bestimmt Ergebnis**: fehlende, verzögerte oder fehlerhafte Daten beeinflussen Signale und Simulation.
- **Not-Aus stoppt neue Orders**, storniert aber keine bereits an einer Börse offenen Orders.
  Das muss in einer späteren Phase separat geregelt werden.
- **Risiko-Schicht ist nur so gut wie ihre Eingaben**: Equity, Stop-Preis, Volumen und Spread müssen
  von der aufrufenden Schicht geliefert werden; fehlende Werte sperren Orders.
- **Vereinfachtes Marktmodell**:
  - keine Teilfüllungen
  - kein Orderbuch/Spread-Modell außer einfacher Slippage-Annahme
  - keine Liquiditätsprüfung
  - keine Dividenden, Splits, Finanzierungskosten, Steuern (außer explizit simulierte Gebühren/Slippage)

## Annahmen in der Simulation

- Gebühren und Slippage werden als prozentualer Anteil des Handelswerts modelliert.
- Signale werden auf Basis eines abgeschlossenen Bars (`i`) erzeugt und auf dem nächsten Bar (`i+1`) ausgeführt (kein Look-ahead).
- Standard-Ausführungspreis ist der **nächste Open** (konfigurierbar auf nächsten Close).
- Maximal **eine offene Position pro Symbol**.
- Kein Leverage, keine Short-Positionen, kein negatives Bargeld.
- Bei Zielaktion „Position simuliert verkaufen“ wird zum nächsten verfügbaren Ausführungspreis verkauft (nicht garantiert zum Zielzeitpunkt-Preis).

## ML-spezifische Einschränkungen

- Sehr einfaches Modell (Logistic Regression) mit wenigen Features.
- Chronologischer Train/Test-Split; keine zufällige Zeitreihenmischung.
- Kein automatisches Hyperparameter-Tuning.
- Kann bei kleinen Datensätzen nicht trainieren (wird blockiert mit Erklärung).
- Vorhersage ist nur ein Signalbestandteil, keine verlässliche Prognose.

## Betriebsannahmen

- Die App läuft lokal und speichert Daten lokal in SQLite (`data/paper_trading.db`).
- Der historische Lauf verarbeitet die geladene Kursreihe in einem lokalen Hintergrundthread, solange der Streamlit-Prozess läuft. Pause/Fortsetzen und Stop wirken zwischen zwei Kurszeilen.
- Fortschritt und Paper-Konto werden lokal gespeichert. Nach Prozessabbruch kann ein unterbrochener Lauf nicht automatisch fortgesetzt werden; der Kontostatus bleibt sichtbar und muss vor einem neuen Lauf bestätigt zurückgesetzt werden.
- Veraltete historische Daten sind für Offline-Backtests zulässig und werden klar als historisch gekennzeichnet. Das ist keine Freigabe für Live-Orders.
- Für den öffentlichen Kursabruf gelten ein Zeitlimit und eine maximale Antwortgröße; CSV-Dateien sind auf 20 MB und 50.000 Zeilen begrenzt.
- Öffentliche Kursquellen können rate-limitiert, geändert oder nicht erreichbar sein.
