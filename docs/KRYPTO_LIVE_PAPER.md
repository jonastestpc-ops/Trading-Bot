# Laufender Krypto-Paper-Bot

## Oberfläche

- **Startseite:** Gesamtwert, freies virtuelles Guthaben, aktueller Positionswert, offene Coins und die letzten Aktionen.
- **Live-Paper:** Kontosteuerung, Equity-Verlauf, vollständige offene Positionen, Paper-Trade-Tabelle und Ereignisprotokoll.
- **Krypto-Radar:** Markt-Rangliste, ML-Holdout und historischer Mehrcoin-Backtest.
- **Historischer Backtest:** bisherige Einzelmarkt-Simulation mit ihren eigenen Start/Pause/Stop-Schaltflächen.

Die neue Krypto-Simulation startet separat auf der Startseite oder im Live-Paper-Tab. Sicherheitsbestätigung „Nur Simulation“ erforderlich. Das Startkapital wird in Euro eingegeben und angezeigt. Die interne Simulationsrechnung bleibt in der Marktnotierung; die Oberfläche rechnet Geldwerte mit dem aktuellen öffentlichen EUR-Wechselkurs in Euro um. Das Universum kann Top 20/50/100 und einen Mindestumsatz von 1/5/10 Mio. € ungefähr nutzen. Kurse werden standardmäßig alle 30 Sekunden abgefragt; die Oberfläche aktualisiert sich alle 15 Sekunden.

## Öffentliche Daten und simulierte Ausführung

- CoinPaprika liefert Top-Ränge und aktuelles 24-Stunden-Volumen.
- Binance liefert Tageskerzen und aktuelle Preise über die öffentliche Spot Market Data API. Verwendet werden nur öffentliche GET-Daten; es werden keine Zugangsdaten, Wallets, Kontostände oder Order-Endpunkte angesprochen.
- Signale beruhen auf abgeschlossenen Tageskerzen. RSI, SMA20/SMA50, MACD und relatives Volumen müssen den festen Einstieg bestätigen; ML ist kein eigenständiger Auslöser.
- Virtuelle Kauf-/Verkaufspreise basieren auf dem aktuellen abgerufenen Spotkurs, mit 0,1 % Gebühr und 0,1 % angenommener Slippage pro Seite.
- Der Stop wird anhand von 2 ATR initial gesetzt (auf 2–8 % begrenzt) und während des Laufs am aktuellen öffentlichen Kurs überwacht. Bei Kurslücken, Datenverzögerungen oder Ausfall kann die Simulation anders als echte Ausführung sein.

## Schutzregeln

- maximal geschätztes Verlustrisiko von 1 % des aktuellen Portfolio-Werts je Einstieg (inklusive erwarteter Kosten am Stop)
- maximal 35 % Portfolioanteil pro Coin, am nächsten Kurszyklus nach einem starken Anstieg zurückgeführt
- höchstens 3 offene Coins und eine Mindestorder von 5 Einheiten der internen Marktnotierung (in der Oberfläche als Euro-Gegenwert angezeigt)
- Tagesverlustlimit 5 % und maximaler Drawdown 15 %; danach werden neue Käufe gesperrt, bestehende Stop-/Ausstiegssignale bleiben aktiv
- keine Hebel, Futures, Margin, Leerverkäufe oder Abhebungen
- `Pause` stoppt Kursabfragen/Entscheidungen; `Stop` beendet den Hintergrundlauf und erhält virtuelle Positionen/Protokoll. Der nächste Lauf wird erst nach bestätigtem Reset gestartet.

Das 1%-Limit ist keine garantierte Verlustobergrenze. Öffentliche Kursausfälle, plötzliche Preisbewegungen, ungefähre Gebühren und die Polling-Verzögerung können die angezeigte Simulation deutlich von einem Marktfill unterscheiden.

## Verlauf und Neustart

Konto, Positionen, UTC-Kurszeiten, Gebühren, Trade-IDs und Ereignisse werden lokal in `data/paper_trading.db` gespeichert. Nach einem App-Neustart wird ein noch als laufend gespeicherter Worker sicher pausiert; auf der Startseite kann er manuell fortgesetzt werden. CSV-Exporte enthalten Euro-Gegenwerte zum aktuellen Wechselkurs beziehungsweise zum beim historischen Lauf gespeicherten Umrechnungskurs. Sie sind keine österreichische Steueraufstellung.

## Start

1. `1_START_Dashboard.bat` starten.
2. `http://127.0.0.1:8501` öffnen.
3. Auf der **Startseite** „Nur Simulation“ bestätigen und **Paper-Bot starten** wählen.
4. Positionen und Verlauf live verfolgen. Mit **Pause** oder **Stop** anhalten.

Das Projekt baut keine Echtgeld-Anbindung vorab ein. Eine spätere Börsenintegration wäre eine separat zu prüfende Änderung.
