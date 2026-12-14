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
  ist heute bewusst **nicht bestanden**.
- API-Schluessel kommen nur aus `.env`, werden nie in Konfigurationsobjekte aufgenommen und in
  Fehlermeldungen maskiert. Nur Handelserlaubnis, keine Abhebungsrechte; keine Seed-Phrase und kein
  Private Key. IP-Whitelist wird in der README dokumentiert, falls die Boerse sie anbietet.
- Es gibt noch **keinen** Nachweis über positive Rendite nach Kosten, keine unabhängige
  Live-Risiko-Schicht und kein Freigabe-Gate.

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

## Wichtige Einschränkungen

- **Nur Paper-Trading/Simulation**: keine echten Orders, keine Broker-Anbindung.
- **Keine Gewinn-Garantie**: Ergebnisse sind hypothetisch und können stark abweichen.
- **Keine Finanzberatung**: das Projekt dient nur Lernen/Experimentieren.
- **Datenqualität bestimmt Ergebnis**: fehlende, verzögerte oder fehlerhafte Daten beeinflussen Signale und Simulation.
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
