# Mehrcoin-Paper-Backtest

## Bedienung

1. Im Tab **Krypto-Radar** die Top 20, 50 oder 100 wählen.
2. 365 oder 730 Tage Historie und virtuelles Startkapital wählen.
3. Mindest-24h-Volumen kontrollieren (Standard: 1 Mio. USD).
4. **Mehrcoin-Paper-Backtest starten** anklicken.
5. Rendite, Drawdown, Buy-&-Hold-Vergleich, Positionen und Ereignisse prüfen; den Trade-Log bei Bedarf als CSV herunterladen.

Der Lauf ist ein endlicher historischer Test und kein dauerhafter Hintergrund-Bot. Er ändert das bestehende Einzelmarkt-Paper-Konto nicht. Jeder Lauf, seine Trades und tägliche Equity-Werte werden separat in `data/paper_trading.db` gespeichert.

## Daten und Strategie

- CoinPaprika liefert die aktuelle Marktkapitalisierung und das aktuelle 24-Stunden-Volumen.
- Binance Public Spot liefert abgeschlossene tägliche OHLCV-Kerzen für eindeutige USDT-Handelspaare.
- Stablecoins werden aus dem Handelssignal-Universum ausgeschlossen. Standardmäßig müssen Coins mindestens 1 Mio. USD aktuelles 24-Stunden-Volumen haben.
- Ein Einstieg benötigt `Kurs > SMA20 > SMA50`, positives MACD-Histogramm, RSI 50–68 und relatives Volumen von mindestens 0,5.
- Ein abgeschlossener Tagesbalken erzeugt frühestens am nächsten Open einen Einstieg oder trendbasierten Ausstieg. Das ML-Modell darf keine Order allein auslösen und ist nicht Teil dieser festen Backtest-Strategie.
- Der Stop liegt initial zwei ATR unter dem Ausführungspreis, begrenzt auf 2–8 %. Bei einer Kurslücke unter dem Stop wird das nächste Open angesetzt. Gebühren und Slippage kommen zusätzlich dazu.
- Buy & Hold wird gleichgewichtet über dieselben verfügbaren Coins ohne Rebalancing berechnet; Ein- und Ausstiegskosten werden berücksichtigt. Wenn einzelne Coins unterschiedlich lange Historien haben, weichen deren Kauf-/Verkaufszeiträume ab; der Vergleich ist dann nur eine grobe Referenz.
- Die Equity-Kurve wird zusätzlich in nicht überlappende UTC-Quartale aufgeteilt. Die Einstiegssignale bleiben kausal und verwenden nur Vergangenheitsdaten; das ist eine Phasenübersicht, kein unabhängiger Walk-forward-Neutrainings-Test.

## Feste Sicherheitsgrenzen

- höchstens 1 % des aktuellen Portfolio-Werts als geschätztes Verlustrisiko je Einstieg, einschließlich angenommener Ein-/Ausstiegskosten am Stop
- höchstens 35 % Portfolioanteil pro Coin (bei einem Anstieg wird am nächsten verfügbaren Open auf den Anteil zurückgeführt) und höchstens drei gleichzeitige Positionen
- Mindestorderwert 5 USDT
- 0,1 % Gebühr und 0,1 % Slippage je Seite im Standardlauf
- bei 5 % Verlust an einem UTC-Tag oder 15 % Drawdown vom Höchststand werden weitere Käufe für den Rest dieses Laufs gesperrt; Schutzverkäufe bleiben möglich
- kein Short, Margin, Leverage, Futures, Wallet- oder Brokerzugriff

Das 1%-Budget ist eine Schätzung, keine garantierte Verlustobergrenze: Gaps, reale Slippage, nicht handelbare Preise und OHLC-Annahmen können Verluste über den Stop hinaus vergrößern. Der neue Lauf startet nur nach einem ausdrücklichen Klick erneut.

## Interpretation und Grenzen

- Es handelt sich um einen historischen Portfolio-Test auf Basis des heutigen Top-Coins-Universums. Delistete Coins und frühere Universumszusammensetzungen fehlen (Survivorship Bias).
- Die Datenhistorie kann kürzer als angefragt sein. Die App verwendet nur Märkte mit mindestens 60 Kerzen; verschiedene Coins können verschiedene Zeitfenster haben.
- Die Ausführung verwendet Tageskerzen, kein Orderbuch, keine Teilfüllungen und keine echte Liquiditäts-/Spread-Simulation.
- Das Ergebnis ist keine Out-of-sample-Erfolgsgarantie und die festen Regeln wurden nicht automatisch optimiert. Erst mehrere unabhängige Walk-forward-/Marktphasen-Tests könnten etwas über Robustheit aussagen.
- Das Konto rechnet in USDT. Der CSV-Export enthält UTC-Zeit, simulierte Order-ID, Handelspaar, Seite, Menge, Kurs, Gebühr, Slippage und Quote-Währung. Er enthält keine EUR-Bewertung und ist keine österreichische Steueraufstellung.
- ML-Wahrscheinlichkeiten sind nicht kalibriert. Die im Radar angezeigten Modellwerte bleiben experimentell und steuern diesen Paper-Backtest nicht.

Es ist keine zusätzliche Bibliothek erforderlich. Das Modul nutzt pandas, NumPy und scikit-learn, die bereits in `requirements.txt` stehen.
