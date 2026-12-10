"""K1C Stream Add-on: startet den Kamera-Stream, solange der Creality K1C druckt."""
import json
import signal
import subprocess
import sys
import threading
import time
import urllib.request

import websocket  # websocket-client

OPTS = json.load(open("/data/options.json"))
PRINTER = OPTS["printer_host"]
CAMERA = OPTS["camera_url"]
KEY = OPTS["stream_key"]
DEST = {
    "twitch": "rtmp://live.twitch.tv/app",
    "youtube": "rtmp://a.rtmp.youtube.com/live2",
}[OPTS["destination"]]
RADIO = (OPTS.get("radio_url") or "").strip()
RES = (OPTS.get("resolution") or "").strip()
RATE = int(OPTS["bitrate_kbps"])
STOP_DELAY = int(OPTS["stop_delay_min"]) * 60

OUTPUT_FPS = 5  # Kamera liefert nur ca. 1-2 fps, daher gleichmaessig auf 5 fps bringen
PRINTING = {1, 5}  # 1 = druckt, 5 = pausiert
STATE_NAMES = {0: "gestoppt", 1: "druckt", 2: "fertig", 3: "fehlgeschlagen", 4: "abgebrochen", 5: "pausiert"}

state = {}
lock = threading.Lock()
proc = None


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def resolve_radio(url):
    """Playlists (.pls/.m3u) auf die echte Stream-Adresse aufloesen."""
    if not url.lower().split("?")[0].endswith((".pls", ".m3u")):
        return url
    text = urllib.request.urlopen(url, timeout=10).read().decode("utf-8", "replace")
    for line in text.splitlines():
        if line.strip().startswith("File1="):
            return line.strip()[6:].strip()
    for line in text.splitlines():
        if line.strip().startswith("http"):
            return line.strip()
    return ""


def build_cmd():
    radio = ""
    if RADIO:
        try:
            radio = resolve_radio(RADIO)
        except Exception as e:
            log("Radio-URL konnte nicht geladen werden, Stream ohne Ton:", e)

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
           "-use_wallclock_as_timestamps", "1",
           "-rw_timeout", "10000000",  # 10 s ohne Bild: ffmpeg beenden, Add-on startet neu
           "-i", CAMERA]
    if radio:
        # fehlerhafte Audio-Pakete ueberspringen, sonst haengt ffmpeg am Ton
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                "-fflags", "+discardcorrupt", "-err_detect", "ignore_err",
                "-rw_timeout", "10000000",
                "-i", radio, "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100"]
    else:
        cmd += ["-map", "0:v:0", "-an"]

    filters = [f"fps={OUTPUT_FPS}"]
    if RES and "x" in RES:
        w, h = RES.lower().split("x", 1)
        filters.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease")

    cmd += ["-vf", ",".join(filters),
            "-c:v", "libx264", "-preset", "veryfast",
            "-b:v", f"{RATE}k", "-maxrate", f"{RATE}k", "-bufsize", f"{RATE * 2}k",
            "-pix_fmt", "yuv420p", "-g", str(OUTPUT_FPS * 2),
            "-f", "flv", f"{DEST}/{KEY}"]
    return cmd


def start():
    global proc
    if proc and proc.poll() is None:
        return
    log("Starte Stream")  # Schluessel wird bewusst nicht ins Log geschrieben
    proc = subprocess.Popen(build_cmd(), stdin=subprocess.DEVNULL)


def stop():
    global proc
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log("Stream gestoppt")
    proc = None


def websocket_loop():
    """Liest den Druckstatus vom Drucker (WebSocket Port 9999)."""
    while True:
        try:
            ws = websocket.create_connection(f"ws://{PRINTER}:9999", timeout=5)
            log("Mit dem Drucker verbunden")
            last_beat = 0.0
            while True:
                if time.time() - last_beat > 5:
                    ws.send(json.dumps({"ModeCode": "heart_beat", "msg": "ping"}))
                    last_beat = time.time()
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw or raw == "ok":
                    continue
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    with lock:
                        state.update(data)
        except Exception as e:
            log("Verbindung zum Drucker verloren, neuer Versuch in 10 s:", e)
            time.sleep(10)


def control_loop():
    idle_since = None
    while True:
        with lock:
            st = state.get("state")
        if st is None:
            time.sleep(5)
            continue
        if st in PRINTING:
            idle_since = None
            if proc is None or proc.poll() is not None:
                start()
        elif proc and proc.poll() is None:
            if idle_since is None:
                idle_since = time.time()
                log(f"Drucker ist {STATE_NAMES.get(st, st)}, Stream endet in {STOP_DELAY // 60} min")
            elif time.time() - idle_since >= STOP_DELAY:
                stop()
                idle_since = None
        time.sleep(5)


def on_term(*_):
    stop()
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_term)
    threading.Thread(target=websocket_loop, daemon=True).start()
    try:
        control_loop()
    finally:
        stop()
