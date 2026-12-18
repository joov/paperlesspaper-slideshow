# paperlesspaper-slideshow

Ein Python-Skript, das die Diashow eines paperlesspaper-Rahmens aktuell hält.
Es läuft als Cron-Job auf einem Raspberry Pi und braucht außer Python 3.8 oder
neuer nichts.

## Was das Skript macht

Ein Lauf besteht aus drei Schritten:

1. **Housekeeping:** Liegen mehr Bilder in der Bibliothek als erlaubt
   (`max_images`, Standard 50), löscht das Skript die ältesten Bilder, bis das
   Limit erreicht ist.
2. **Diashow:** Die Diashow mit dem Namen `slideshow_name` (Standard „Diashow“)
   wird auf genau die verbleibenden Bilder gesetzt, in zufälliger Reihenfolge.
   Gibt es keine Diashow mit diesem Namen, legt das Skript sie an.
3. **Laden:** Zeigt der Rahmen ein anderes Bild, zum Beispiel das zuletzt
   hochgeladene, weist das Skript ihm die Diashow wieder zu. Dann lässt es den
   paperlesspaper-Server ein Bild der Diashow vorbereiten, das der Rahmen beim
   nächsten Aufwachen lädt.

Ändert sich nichts, tut das Skript nichts. Das Wechseln der Bilder übernimmt
der paperlesspaper-Server.

## Einrichtung

1. **API-Key anlegen** unter <https://web.paperlesspaper.de/account>.
2. **Konfiguration anlegen:** `paperlesspaper-slideshow.conf.example` nach
   `~/.config/paperlesspaper-slideshow.conf` kopieren, den API-Key eintragen und
   die Datei mit `chmod 600` schützen.
3. **Probelauf starten:** `python3 paperlesspaper_slideshow.py`. Das Skript
   listet auf, was es tun würde, und verändert nichts.
4. **Erste Ausführung:** `python3 paperlesspaper_slideshow.py --apply`.
5. **Cron-Job eintragen** (`crontab -e`), hier alle 15 Minuten:

   ```
   */15 * * * * flock -n /tmp/paperlesspaper-slideshow.lock /usr/bin/python3 /home/pi/paperlesspaper/paperlesspaper_slideshow.py --apply >> /home/pi/paperlesspaper/slideshow.log 2>&1
   ```

   `flock` verhindert, dass zwei Läufe gleichzeitig etwas ändern.

Ohne `--apply` ist jeder Lauf ein Probelauf.

## Einstellungen

Alle Werte stehen in der Konfigurationsdatei oder als Option auf der
Kommandozeile. `python3 paperlesspaper_slideshow.py --help` listet sie auf.

| Einstellung | Standard | Bedeutung |
| --- | --- | --- |
| `api_key` | keine | Der API-Key des Accounts. Alternativ in der Umgebungsvariable `PAPERLESSPAPER_API_KEY`. |
| `max_images` | 50 | Höchstzahl an Bildern in der Bibliothek. |
| `slideshow_name` | Diashow | Name der Diashow in der Bibliothek. |
| `device_id` | automatisch | ID des Rahmens. Nur nötig bei mehreren Rahmen; das Skript nennt die passenden IDs. |
| `organization_id` | automatisch | ID der Organisation. Nur nötig bei mehreren Organisationen. |
| `only_frame_images` | false | Nur Bilder berücksichtigen, die diesem Rahmen zugeordnet sind. |

## Was beim Housekeeping zu wissen ist

- Gelöschte Bilder sind endgültig weg. Wer ein Bild behalten will, darf die
  Bibliothek nicht über `max_images` wachsen lassen.
- Das Housekeeping gilt für die ganze Bibliothek des Accounts. Bei mehreren
  Rahmen schützt `only_frame_images = true` die Bilder der anderen Rahmen.
- Einträge, die keine Bilder sind (Integrationen, Playlists, Diashows), werden
  nie gelöscht.
- Das Bild, das gerade auf einem anderen Rahmen angezeigt wird, bleibt erhalten.
- Die Diashow enthält danach nur Bilder. In der App von Hand hinzugefügte
  Integrationen, etwa ein Kalender, entfernt das Skript aus der Diashow.

## Tests

Die Tests laufen gegen einen nachgebauten API-Server und brauchen keinen
API-Key:

```
python3 -m unittest
```
