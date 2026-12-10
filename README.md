# K1C Stream – Home Assistant Add-on

Streamt die Kamera eines Creality K1C automatisch zu Twitch oder YouTube, solange der Drucker druckt. Der Stream startet beim Druckbeginn und endet einige Minuten nach Druckende.

## Installation

1. In Home Assistant **Einstellungen → Add-ons → Add-on-Store** öffnen.
2. Oben rechts die drei Punkte → **Repositories** → diese Adresse eintragen:
   `https://github.com/paullol123/k1c-stream-addon`
3. Das Add-on **K1C Stream** installieren.
4. Unter **Konfiguration** eintragen:
   - `printer_host`: IP-Adresse des Druckers
   - `camera_url`: Kamera-Stream, meist `http://<IP>:8080/?action=stream`
   - `destination`: `twitch` oder `youtube`
   - `stream_key`: dein Stream-Schlüssel
   - optional `radio_url`, `resolution`, `bitrate_kbps`, `stop_delay_min`
5. Starten und „Start beim Booten“ aktivieren.

## Hinweise

- Die Kamera des K1C liefert nur ca. 1–2 Bilder pro Sekunde. Das Add-on sendet mit 5 fps.
- Der Stream-Schlüssel wird nicht ins Log geschrieben.
- Der Druckstatus kommt über den WebSocket des Druckers (Port 9999).
