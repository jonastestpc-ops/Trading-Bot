# Future Wallet Trading Interface (Live Disabled)

> **Status after Phase 5:** Paper remains the default and unchanged. `src/execution.py` defines the full execution boundary; `src/live/` contains guarded, idempotent ccxt order handling with lifecycle tracking, market-rule validation, retry/backoff, reconciliation and exchange-side protective stops. A separate deterministic risk layer (`src/live/risk.py`) can block every adapter order, and a dual-path file kill switch (`src/live/kill_switch.py`) is wired into both the adapter and the always-visible dashboard control. Phase 4 adds a strictly read-only Binance-testnet probe (`src/live/sandbox.py`) plus a side-effect-free order preview (`src/live/preview.py`); no testnet order is sent, and the paper app never imports ccxt. There is no live activation control or credential field in the UI. Phase 5 adds a very strict, SQLite-backed out-of-sample release gate (`src/live/release_gate.py`, `src/live/release_gate_store.py`) with a dashboard report; the startup gates read only that stored report and there is no manual override. **Live orders are still disabled until Phase 6.**

## Prepared adapter status

`src/execution.py` defines an `ExecutionOrder` and an `ExecutionAdapter` boundary with order lifecycle methods. Implementations: the local SQLite paper adapter and the separate ccxt adapter in `src/live/adapter.py`. There is no wallet connection and no seed/private-key support. Credentials are read from `.env` only, are kept out of config objects/logs, must be trade-only (never withdraw), and should be IP-whitelisted where supported. The Phase 5 release gate evaluates a chronological out-of-sample paper run in a temporary database and stores only its report in SQLite; it never authorizes an order. Never place seed phrases or private keys in this Streamlit process, source tree, logs, or SQLite database.


## Ziele für eine spätere Erweiterung (separates Modul/Modus)

1. **Strikte Trennung der Umgebungen**
   - `simulation` (Standard)
   - `broker_sandbox` (Testnet/Sandbox)
   - `broker_live` (echtes Geld) – nur separat aktivierbar

2. **Sicherheitsprinzipien**
   - API-Schlüssel nur über Umgebungsvariablen oder Secret Store (niemals im Code/Repo/UI speichern)
   - Minimale Berechtigungen (nur Trading, keine Abhebungsrechte)
   - Schlüssel rotation/revocation dokumentieren
   - Keine Secrets in Logs

3. **Aktivierung echter Orders (mehrstufig)**
   - Expliziter Konfigurationsschalter außerhalb der Standard-UI
   - Sandbox/Testnet-Pflicht vor Live
   - Manuelle Bestätigung vor dem ersten echten Trade
   - Pro Trade eine Order-Vorschau (Symbol, Seite, Menge, Limit/Market, geschätzter Wert, Gebührenannahme)

4. **Risikokontrollen (zusätzlich zur Simulation)**
   - Maximale Ordergröße (hart)
   - Tagesverlustgrenze / Kill-Switch
   - Max. Anzahl Orders pro Zeitraum
   - Nur whitelisted Symbole
   - Preis-/Slippage-Schutz (Limit/Guardrails)
   - Not-Aus-Schalter (sofortiger Stopp neuer Orders + optional Cancel-Open-Orders)

5. **Order-Lebenszyklus & Robustheit**
   - Idempotenz-Key pro Order (Schutz vor Doppelorders)
   - Vor dem Senden prüfen, ob gleiche Client-Order-ID bereits existiert
   - Zustände protokollieren: `created`, `submitted`, `accepted`, `partially_filled`, `filled`, `canceled`, `rejected`, `unknown`
   - Bei Timeout/Netzfehler: Orderstatus beim Broker abfragen, bevor erneut gesendet wird
   - Reconciliation-Job für offene/unklare Orders

6. **Monitoring & Audit**
   - Vollständiges Audit-Log (Request/Response-Metadaten ohne Secrets)
   - Alerts bei Fehlern, Ablehnungen, Drawdown-Limit, Verbindungsproblemen
   - Täglicher Report über simulierte vs. echte Ausführung (falls später vorhanden)

7. **Technische Schnittstelle (Beispiel)**
   - `BrokerAdapter` Interface (separat): `get_balance()`, `get_positions()`, `place_order()`, `cancel_order()`, `get_order_status()`
   - Konkrete Adapter je Broker (z. B. Sandbox zuerst)
   - Einheitliche Fehlerbehandlung + Retry-Policy mit Backoff (nur für sichere/idempotente Operationen)

## Phase 6: Live-Pilot (vorbereitet, keine echte Order)

- Live-Default: Kraken; Sandbox bleibt nur Binance-Testnet.
- Minimaler Pilot: maximal 50 EUR Gesamtkapitallimit; nur Limit-Orders.
- Prozess-Aktivierung verlangt `LIVE_TRADING_ENABLED=true`, exakte Live-Phrase und bestandenes Phase-5-Gate.
- Jede einzelne Live-Limit-Order verlangt dieselbe exakte Live-Phrase erneut und eine separate UI-Checkbox.
- API-Credentials kommen nur aus `.env`, trade-only, niemals Abheben; IP-Whitelist empfohlen.
- Risiko-Schicht, Not-Aus, Status-first-Recovery, Reconciliation und Schutz-Stops bleiben Pflicht.
- Der aktuelle Pilot sendet absichtlich keine echte Order; Exchange-Erzeugung und `createLimitOrder` erfolgen erst nach separater Live-Implementierungsfreigabe.

## Phase 5: Freigabe-Gate (sehr streng)

- Nur chronologischer Out-of-Sample-Lauf: mindestens 60 Trainingszeilen und 100 OOS-Zeilen.
- Mindestens 100 abgeschlossene Verkaufs-Trades im OOS-Zeitraum.
- Netto-PnL nach Gebuehren und Slippage > 0; maximal 10 % Drawdown.
- Profit Factor >= 1,3 und Sharpe >= 0,5.
- Parameter vor dem Test fixiert, Ausfuehrung erst im naechsten Bar, Kosten gebucht.
- Fehlende oder ungueltige Daten fuehren immer zu „nicht bestanden“.
- Auswertung in temporaerer Datenbank; nur der Bericht wird in `release_gate_reports` gespeichert.
- UI zeigt Kriterien und letzten Bericht; Auswertung nur per explizitem Button.
- Ein bestandenes Gate ist notwendig, aber nicht hinreichend: Live-Orders bleiben bis Phase 6 gesperrt.

## Was bewusst fehlt (und fehlen soll)
- Keine echte Live-Order-Ausführung in Phase 1
- Keine Aktivierungs-Checkbox für Live-Trading in der UI
- Keine Felder für API-Key/Secret in der UI (nur `.env`, nie Code/DB/Logs)
- Keine Wallet-, Seed-Phrase- oder Private-Key-Unterstuetzung
- Kein bestandenes Freigabe-Gate und kein Profit-Nachweis
- Kein automatisches Stornieren offener Boersenorders beim Not-Aus (nur Stopp neuer Orders)
- Kein Testnet-Orderversand in Phase 4 (nur lesende Pruefung und Vorschau)
- Keine Live-Schaltflaeche und keine API-Key-Eingabefelder in der UI
- Kein manuelles Ueberschreiben des Phase-5-Gates; nur der gespeicherte OOS-Bericht zaehlt
- Kein Orderversand durch ein bestandenes Phase-5-Gate (Live bleibt bis Phase 6 gesperrt)

## Security references

- [OWASP Transaction Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)
- [OWASP Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)
