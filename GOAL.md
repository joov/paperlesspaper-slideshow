# Ziel des Repos

Ich möchte für einen digitalen Bilderrahmen von Paperlesspaper ein Script erstellen, das folgendes macht:

- Es meldet sich über einen API-Key oder eine andere Methode bei meinem Account an
- Es prüft, ob eine Diashow in der Bibliothek gespeichert ist und löscht die
- Es macht ein Housekeeping, das die Zahl der Bilder auf einen einstellbaren Wert begrenzt (z.B. 24)
- Es sammelt alle Bilder, die sich in der Bibliothek erstellt, und erstellt mit den Bildern eine neue Diashow
- Es sorgt dafür, dass die neue Diashow beim nächsten Wakeup des Rahmens geladen wird.

Das Script soll in python geschrieben werden. Es soll so gestaltet sein, dass es als cron-job auf einem Raspberry PI laufen kann.

Zu Perperlesspaper siehe hier: https://github.com/paperlesspaper