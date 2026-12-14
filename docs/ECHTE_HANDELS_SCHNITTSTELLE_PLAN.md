# Future Wallet Trading Interface (Live Disabled)

> **Status after Phase 4:** Paper remains the default and unchanged. `src/execution.py` defines the full execution boundary; `src/live/` contains guarded, idempotent ccxt order handling with lifecycle tracking, market-rule validation, retry/backoff, reconciliation and exchange-side protective stops. A separate deterministic risk layer (`src/live/risk.py`) can block every adapter order, and a dual-path file kill switch (`src/live/kill_switch.py`) is wired into both the adapter and the always-visible dashboard control. Phase 4 adds a strictly read-only Binance-testnet probe (`src/live/sandbox.py`) plus a side-effect-free order preview (`src/live/preview.py`); no testnet order is sent, and the paper app never imports ccxt. There is no live activation control or credential field in the UI. **Live orders are still disabled until Phase 6.**

## Prepared adapter status

`src/execution.py` defines an `ExecutionOrder` and an `ExecutionAdapter` boundary with order lifecycle methods. Implementations: the local SQLite paper adapter and the separate ccxt adapter in `src/live/adapter.py`. There is no wallet connection and no seed/private-key support. Credentials are read from `.env` only, are kept out of config objects/logs, must be trade-only (never withdraw), and should be IP-whitelisted where supported. The Phase 5 release gate is currently a deliberate placeholder returning „nicht bestanden“. Never place seed phrases or private keys in this Streamlit process, source tree, logs, or SQLite database.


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

## Was bewusst fehlt (und fehlen soll)
- Keine echte Live-Order-Ausführung in Phase 1
- Keine Aktivierungs-Checkbox für Live-Trading in der UI
- Keine Felder für API-Key/Secret in der UI (nur `.env`, nie Code/DB/Logs)
- Keine Wallet-, Seed-Phrase- oder Private-Key-Unterstuetzung
- Kein bestandenes Freigabe-Gate und kein Profit-Nachweis
- Kein automatisches Stornieren offener Boersenorders beim Not-Aus (nur Stopp neuer Orders)
- Kein Testnet-Orderversand in Phase 4 (nur lesende Pruefung und Vorschau)
- Keine Live-Schaltflaeche und keine API-Key-Eingabefelder in der UI

## Security references

- [OWASP Transaction Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)
- [OWASP Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)
