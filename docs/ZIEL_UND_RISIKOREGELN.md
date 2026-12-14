# Ziel- und Risikoregeln (Paper-Trading)

## 1) Zielregeln

Der Nutzer kann konfigurieren:
- **Zielgröße**:
  - `Portfolio-Gesamtwert` (Bargeld + Positionswert), oder
  - `Nur virtuelles Bargeld`
- **Zielwert** (z. B. 100 €)
- **Aktion bei Zielerreichung**:
  1. **Neue Käufe stoppen / pausieren** (Standard)
  2. **Nur Positionen verwalten** (keine neuen Käufe, aber Verkaufs-Signale können Position schließen)
  3. **Position simuliert verkaufen** und als Bargeld halten (nur nach Bestätigung)

### Wichtige Klarstellung
- Ein **Portfolio-Wert von 100 €** bedeutet **nicht automatisch 100 € risikofrei verfügbares Bargeld**.
- Wenn ein Teil investiert ist, kann der Wert nach Zielerreichung wieder fallen.
- Die Zielregel ist nur eine Simulationsregel und **keine Gewinn-Garantie**.

## 2) Risikoregeln

Konfigurierbar sind u. a.:
- Maximaler Portfolioanteil pro Trade
- Maximaler Orderwert
- Tagesverlustlimit (realisiert)
- Gesamtverlustlimit (realisiert)
- Maximale Trades pro Tag
- Mindestabstand zwischen Trades
- Gebühren und Slippage
- Mindest-Bargeldreserve nach simulierten Käufen (einschließlich Gebühren/Slippage)
- Datenalter-Hinweis für historische Kursreihen; alte Offline-Daten werden angezeigt, aber nicht als Echtzeit interpretiert

### Verhalten bei Limit-/Datenproblemen
- Neue Käufe werden blockiert
- Bot-Status wird angepasst (z. B. `pausiert` / `Daten fehlen`)
- Ereignis wird protokolliert
- Keine automatische Fortsetzung ohne Nutzeraktion

## 3) Schutzmechanismen im Code (Simulation)

- Keine negativen Bargeldbestände
- Keine Käufe ohne ausreichendes virtuelles Bargeld
- Maximal eine offene Position pro Symbol (vereinfachte Lernversion)
- Keine Hebel/Kreditaufnahme
- Keine Look-ahead-Bias bei Signalen (Signal auf Bar `i`, Ausführung auf Bar `i+1`)
- Ungültige oder fehlende Daten blockieren den Start. Alte historische Daten dürfen nur als Offline-Backtest verwendet werden.
- Vor einer späteren Live-Anbindung muss eine separate Daten-Frischeprüfung auf Broker-/Marktdatenebene umgesetzt und getestet werden.

## 4) Was diese Regeln NICHT sind
- Keine Garantie gegen Verluste
- Keine echte Broker-Risikosteuerung
- Keine Finanzberatung
