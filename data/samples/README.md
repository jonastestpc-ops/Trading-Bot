# Historische Beispieldaten

Diese täglichen OHLCV-Dateien sind für lokale Paper-Trading- und Backtest-Experimente gedacht. Sie sind **keine Echtzeitdaten** und keine Finanzberatung.

- Quelle: Yahoo Finance öffentliche Chart-Daten, USD-Paare für Kryptowährungen; NVIDIA in USD.
- Intervall: 1 Tag; Daten werden auf den vom Feed gelieferten UTC-Kalendertag abgebildet.
- Zeitraum: ab 2020-01-01 bis zum letzten vom Feed verfügbaren Tagesbalken.
- Felder: `timestamp,open,high,low,close,volume`.
- Kryptomärkte handeln durchgehend; NVDA hat Börsentage und kann daher Lücken an Wochenenden/Feiertagen haben.
- Historische Kurse, Volumen, Anbieter-Korrekturen und fehlende Balken können vom tatsächlichen Börsen-/Handelsplatz abweichen. Die Datenquelle ist öffentlich, unverbindlich und kann ihren Feed ändern.
- `data/sample_prices.csv` bleibt als kleine synthetische Demo erhalten.

Enthaltene Märkte: BTC, ETH, ADA, SOL, XRP, DOGE, BNB, AVAX, DOT, LINK und NVDA. Jede Datei ist einzeln geladen; Assets werden nicht zu einer gemeinsamen Zeitreihe vermischt.

Zum Aktualisieren im Projektordner:

```powershell
.venv\Scripts\python.exe scripts\update_sample_market_data.py
```

Die Aktualisierung nutzt den öffentlichen, nicht offiziell dokumentierten Yahoo-Finance-Chart-Endpunkt ohne API-Schlüssel. Der Abruf kann limitiert werden oder ausfallen. Die bereits gespeicherten CSVs bleiben dann für Offline-Backtests nutzbar.
