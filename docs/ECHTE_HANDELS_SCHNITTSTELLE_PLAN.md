# Future Wallet Trading Interface (Live Disabled)

> **Status in this build:** `src/execution.py` defines an order boundary and local SQLite paper adapter only. No wallet connection, live implementation, or credential input exists. The factory rejects every mode except `paper` before any simulated order is written.

## Prepared adapter status

`src/execution.py` defines an `ExecutionOrder` and an `ExecutionAdapter` boundary. The only implementation is the local SQLite paper adapter. The factory rejects every mode except `paper`; there is no wallet connection, live implementation, or credential input. Never place seed phrases or private keys in this Streamlit process, source tree, logs, or SQLite database.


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
- Keine echte Broker-Anbindung in dieser Codebasis
- Keine Aktivierungs-Checkbox für Live-Trading in der UI
- Keine Felder für API-Key/Secret
- Keine automatische Ausführung echter Orders

## Security references

- [OWASP Transaction Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)
- [OWASP Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)
