# Einschränkungen und Annahmen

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
