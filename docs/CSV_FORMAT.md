# CSV-Format (Kursdaten)

Die App akzeptiert CSV-Dateien mit **Kopfzeile**. Spaltennamen sind case-insensitive.

## Pflichtspalten

Mindestens diese Spalten müssen vorhanden sein:

- `timestamp` **oder** `date` (alternativ auch `datetime`/`time`)
- `open`
- `high`
- `low`
- `close`
- `volume`

## Beispiel

```csv
timestamp,open,high,low,close,volume
2024-01-01,100.0,101.5,99.5,101.0,1200
2024-01-02,101.0,102.0,100.2,100.8,1100
```

## Validierungsregeln

- Zeitstempel müssen lesbar sein und werden nach UTC normalisiert.
- Zeitstempel müssen eindeutig sein (keine Duplikate).
- Daten werden bei Bedarf aufsteigend sortiert.
- `open/high/low/close/volume` müssen numerisch sein.
- Preise müssen > 0 sein.
- `volume` darf nicht negativ sein.
- `high` muss >= `low` sein.
- `open` und `close` müssen innerhalb von `[low, high]` liegen.
- Fehlende Werte in Pflichtspalten führen zu einer verständlichen Fehlermeldung.

## Hinweise

- Zusätzliche Spalten sind erlaubt, werden aber ignoriert.
- Die Originaldatei wird nicht verändert.
- Bei fehlerhaften Daten werden keine Trades simuliert.
