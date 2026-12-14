# Dashboard-Erklärung

## Sicherheits-/Hinweisbanner (dauerhaft)
- **Paper-Trading – keine echten Trades**
- Keine Broker-Verbindung, keine echten Orders
- Simulationsergebnisse sind unsicher und keine Finanzberatung

## Startseite (Überblick)

### Statusbereich
- **Aktueller/letzter Kurs**: letzter Kurs aus geladenen Daten
- **Symbol**: ausgewähltes Symbol
- **Datenzeitpunkt**: Zeitstempel des letzten Kurses
- **Datenquelle / Datenstatus**: CSV/Beispiel/öffentliche Quelle + Hinweis auf Verzögerung/Fehler
- **Bot-Status**: `Simulation aktiv`, `pausiert`, `Ziel erreicht` oder `Daten fehlen`

### Portfolio-Kacheln
- Portfolio-Gesamtwert (virtuell)
- Virtuelles Bargeld
- Investierter Betrag
- Offene Positionen
- Startguthaben
- Einzahlungen/Auszahlungen (virtuell)
- Realisierter / nicht realisierter Gewinn oder Verlust
- Rendite seit Beginn
- Gebühren/Slippage (simuliert)

## Diagramme
- **Kursverlauf** mit simulierten Kauf-/Verkaufspunkten
- **Portfolio-Wert über Zeit** (Gesamtwert, Bargeld, Positionswert)
- **Drawdown** (Rückgang vom bisherigen Höchststand)

## Detailansicht (Tabs)
- **Trades**: simulierte Transaktionen inkl. Zeit, Preis, Menge, Gebühren, Slippage, Signalgrund
- **Ein-/Auszahlungen**: virtuelle Cashflows mit Zeitstempel
- **Ereignisse**: Start/Pause, Ziel erreicht, Datenfehler, Risikolimits etc.

## Steuerbereich „Simulation & Regeln“
- Strategie auswählen (Buy & Hold / SMA / ML)
- Symbol und Zeitraum über Datenquelle/Startindex steuern
- Gebühren, Slippage, Positionsgröße, Verlustlimits, Zielregeln konfigurieren
- Zusammenfassung vor Start
- Start/Pause/Fortsetzen/Stop mit Fortschritt pro Kurszeile (nur historische Simulation)

## Wichtige Begriffe
- **Vorhersage (ML)**: Modellwahrscheinlichkeit für nächsten Zeitschritt
- **Handelssignal**: BUY/SELL/HOLD aus Strategie-Regeln
- **Simulierte Transaktion**: tatsächlich im Paper-Portfolio ausgeführte Aktion (mit Gebühren/Slippage)
