# Krypto-Radar: Daten, Signale und historische Prüfung

## Bedienung

1. Dashboard öffnen und den Tab **Krypto-Radar** aufrufen.
2. Top 20, 50 oder 100 nach Marktkapitalisierung auswählen.
3. **Top-Coins analysieren** drücken.
4. Die Rangliste ist nach der absoluten Signalstärke absteigend sortiert. Coins ohne Daten oder ausreichende Historie bleiben sichtbar, erhalten aber keine erfundene Prognose.

Der Scan läuft auf ausdrückliche UI-Aktion und verwendet für öffentliche Antworten einen kurzen lokalen Cache. Er filtert Stablecoins und Coins mit weniger als 1 Mio. USD aktuellem 24h-Volumen aus, sendet selbst keine Orders und liest keine Wallets. Der Mehrcoin-Paper-Backtest ist eine getrennte Funktion mit eigenem virtuellen Buch; Details siehe `KRYPTO_PAPER_BACKTEST.md`.

## Datenquellen

- **CoinPaprika:** aktuelles Coin-Verzeichnis, Market-Cap-Rang, USD-Kurs und aggregiertes 24-Stunden-Volumen.
- **Binance öffentliche Spot-Marktdaten:** tägliche OHLCV-Kerzen für eindeutige, handelbare USDT-Paare; nur abgeschlossene Tageskerzen. Für jeden Coin werden bis zu 730 Tage geladen.
- Beide Quellen werden nur über öffentliche HTTP-GET-Aufrufe genutzt. Es werden weder Zugangsdaten noch API-Schlüssel benötigt. Internetzugriff ist erforderlich.
- Ein Top-100-Coin kann fehlen, wenn der Datenanbieter kein verwertbares Market-Cap-Feld liefert, das Ticker-Symbol mehrdeutig ist, Binance kein passendes Spotpaar anbietet oder eine Quelle vorübergehend ausfällt. Das wird als Status angezeigt.
- Marktkapitalisierung/24h-Volumen stammen von einem Aggregator; Candle-OHLCV stammen von einem einzelnen Handelsplatz. Das ist nicht vollständig deckungsgleich und kann sich unterscheiden.

## Indikatoren und Rangfolge

- RSI (14) mit exponentiell geglätteten Gewinnen/Verlusten.
- MACD (12, 26, 9) und MACD-Histogramm.
- SMA (20, 50, 200); Trendbestätigung über Schlusskurs, SMA20 und SMA50.
- Annualisierte Standardabweichung der täglichen Renditen über 20 Tage.
- Volumen relativ zum Durchschnitt der vorherigen 20 abgeschlossenen Tage.
- Der Klassifikator ist scikit-learn LogisticRegression mit StandardScaler und Klassen-Gewichtung. Ziel ist die Richtung des Schlusskurses in 7 Tagen.
- Eine ML-Richtung wird nur als aufwärts/abwärts bezeichnet, wenn der Holdout mindestens 52 % Balanced Accuracy und mindestens 2 Prozentpunkte mehr Treffer als die Mehrheits-Baseline erreicht. Sonst bleibt die Prognose „unklar“; das Modell-P↑/P↓ bleibt zur Einsicht sichtbar.
- Wenn das Modell den Holdout nicht besteht, sortiert die Rangliste nur die technische Bestätigung. Wenn es besteht, kombiniert die Rangstärke ML-Richtung und technische Bestätigung. In beiden Fällen ist sie eine relative Sortierhilfe, keine Kaufempfehlung.
- Wahrscheinlichkeiten aus der einfachen Regression sind nicht kalibriert und kein Maß für die reale Gewinnwahrscheinlichkeit. Die UI zeigt deshalb auch „unklar“.

## Historischer Holdout

Für jeden Coin werden die ersten 70 % der zeitlich geordneten Daten als Trainingsabschnitt und die späteren 30 % als Testabschnitt genutzt. Zwischen beiden Abschnitten liegt mindestens der Prognosehorizont als zeitliche Lücke, damit Trainingslabels nicht in die Zukunft des Testfensters reichen. Es wird nicht zufällig gemischt. Angezeigt werden Trefferquote, Balanced Accuracy, Baseline-Trefferquote und Zahl der Testfälle.

Das ist eine Richtungsprüfung, kein PnL-/Order-Backtest: Gebühren, Slippage, Liquidität, Ausführungspreise und Portfoliokonzentration sind darin nicht enthalten. Die bestehenden Paper-Trading-Risikoregeln bleiben davon getrennt. Zeitreihen sollten chronologisch validiert werden; scikit-learn beschreibt dafür `TimeSeriesSplit` und warnt vor Verfahren, die die Zeitordnung verletzen.

## Grenzen

- Universe und Rankings ändern sich; die Antwort ist eine Momentaufnahme beim Scan.
- Binance-Paare sind USDT-Spotmärkte. Daten sind nicht für jeden Coin verfügbar und keine börsenübergreifende Konsolidierung.
- Keine Intraday-Daten, keine News-/On-chain-/Fundamentaldaten, kein Survivorship-Bias-Ausgleich im aktuellen Holdout.
- Ein Top-100-Scan ist experimentell. Er darf nicht als automatischer Echtgeld- oder Wallet-Bot eingesetzt werden.
- Keine zusätzliche Bibliothek wurde ergänzt. scikit-learn ist bereits in `requirements.txt` enthalten.
