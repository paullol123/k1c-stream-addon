"""K1C Stream Add-on: startet den Kamera-Stream, solange der Creality K1C druckt."""
import json
import os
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
DEST_NAME = OPTS["destination"]
DEST = {
    "twitch": "rtmp://live.twitch.tv/app",
    "youtube": "rtmp://a.rtmp.youtube.com/live2",
}[DEST_NAME]
RADIO = (OPTS.get("radio_url") or "").strip()
RES = (OPTS.get("resolution") or "").strip()
RATE = int(OPTS["bitrate_kbps"])
STOP_DELAY = int(OPTS["stop_delay_min"]) * 60
OVERLAY = bool(OPTS.get("overlay", True))
OVERLAY_FILE = "/tmp/k1c_overlay.txt"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

X264_PRESET = OPTS.get("x264_preset", "veryfast")
OUTPUT_FPS = int(OPTS.get("output_fps", 3))  # gleichmaessige Ausgabe-Bildrate; passend zur Rechenleistung waehlen
STALL_SECONDS = 20  # so lange ohne neue Daten von ffmpeg => Stream neu starten
SUMMARY_EVERY = 30  # alle 30 s eine Statuszeile ins Protokoll
PRINTING = {1, 5}  # 1 = druckt, 5 = pausiert
STATE_NAMES = {0: "gestoppt", 1: "druckt", 2: "fertig", 3: "fehlgeschlagen", 4: "abgebrochen", 5: "pausiert"}

state = {}
lock = threading.Lock()
proc = None
started_at = 0.0
last_progress_change = 0.0
last_summary = 0.0
latest = {}  # letzte Fortschrittswerte von ffmpeg (-progress)


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def redact(text):
    """Stream-Schluessel aus Log-Zeilen entfernen."""
    return text.replace(KEY, "***") if KEY else text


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

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
           "-progress", "pipe:1", "-nostats",
           "-use_wallclock_as_timestamps", "1",
           "-rw_timeout", "10000000",  # 10 s ohne Bild: ffmpeg beenden
           "-thread_queue_size", "1024",
           "-i", CAMERA]
    if radio:
        # fehlerhafte Audio-Pakete ueberspringen, sonst haengt ffmpeg am Ton
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                "-fflags", "+discardcorrupt", "-err_detect", "ignore_err",
                "-rw_timeout", "10000000",
                "-thread_queue_size", "1024",
                "-i", radio, "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100"]
    else:
        cmd += ["-map", "0:v:0", "-an"]

    filters = [f"fps={OUTPUT_FPS}"]
    if RES and "x" in RES:
        w, h = RES.lower().split("x", 1)
        filters.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease")
    if OVERLAY:
        filters.append(f"drawtext=fontfile={FONT}:textfile={OVERLAY_FILE}:reload=1:expansion=none"
                       ":fontsize=22:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=10"
                       ":x=20:y=h-th-20")

    cmd += ["-vf", ",".join(filters),
            "-c:v", "libx264", "-preset", X264_PRESET,  # ultrafast = wenig CPU, schlechtere Qualitaet
            "-b:v", f"{RATE}k", "-maxrate", f"{RATE}k", "-bufsize", f"{RATE * 2}k",
            "-pix_fmt", "yuv420p", "-g", str(OUTPUT_FPS * 2),
            "-f", "flv", f"{DEST}/{KEY}"]
    return cmd


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def overlay_text():
    """Text fuer das Bild-Overlay aus dem Druckerstatus bauen (leer, wenn nicht gedruckt wird)."""
    with lock:
        s = dict(state)
    if s.get("state") not in PRINTING:
        return ""
    name = (s.get("printFileName") or "").split("/")[-1].replace(".gcode", "")
    progress = int(_num(s.get("printProgress")))
    left_min = int(_num(s.get("printLeftTime")) // 60)
    hours, mins = divmod(left_min, 60)
    rest = f"{hours} h {mins:02d} min" if hours else f"{mins} min"
    layer = int(_num(s.get("layer")))
    total = int(_num(s.get("TotalLayer")))
    nozzle = _num(s.get("nozzleTemp"))
    nozzle_t = int(_num(s.get("targetNozzleTemp")))
    bed = _num(s.get("bedTemp0"))
    bed_t = int(_num(s.get("targetBedTemp0")))
    return (f"{name}   {progress} %   Rest {rest}\n"
            f"Schicht {layer}/{total}   Duese {nozzle:.0f}/{nozzle_t} C   Bett {bed:.0f}/{bed_t} C\n")


def overlay_loop():
    """Schreibt alle 2 s den Overlay-Text; ffmpeg liest die Datei laufend neu."""
    while True:
        tmp = OVERLAY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(overlay_text())
        os.replace(tmp, OVERLAY_FILE)
        time.sleep(2)


def read_stderr(p):
    """ffmpeg-Meldungen ins Add-on-Protokoll schreiben."""
    for line in p.stderr:
        line = line.rstrip()
        if line:
            log("ffmpeg:", redact(line))


def read_progress(p):
    """Fortschritt von ffmpeg lesen und merken, um Haenger zu erkennen."""
    global last_progress_change
    block = {}
    for line in p.stdout:
        if "=" not in line:
            continue
        k, v = line.strip().split("=", 1)
        block[k] = v
        if k == "progress":
            with lock:
                if block.get("out_time_us") != latest.get("out_time_us"):
                    last_progress_change = time.time()
                latest.update(block)
            block = {}


def report():
    with lock:
        p = dict(latest)
    if not p:
        return
    log(f"Stream-Status: Bilder={p.get('frame')} fps={p.get('fps')} speed={p.get('speed')} "
        f"bitrate={p.get('bitrate')} dup={p.get('dup_frames')} drop={p.get('drop_frames')} "
        f"laeuft={int(time.time() - started_at)} s")


def start():
    global proc, started_at, last_progress_change
    if proc and proc.poll() is None:
        return
    if proc is not None:
        log(f"ffmpeg wurde beendet, Exit-Code {proc.returncode}, starte neu")
    with lock:
        latest.clear()
    last_progress_change = time.time()
    log(f"Starte Stream: Ziel {DEST_NAME}, {RATE} kbit/s, Aufloesung {RES or 'Original'}, "
        f"{'mit Radio' if RADIO else 'ohne Ton'}")  # Schluessel wird nicht geloggt
    proc = subprocess.Popen(build_cmd(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    started_at = time.time()
    threading.Thread(target=read_stderr, args=(proc,), daemon=True).start()
    threading.Thread(target=read_progress, args=(proc,), daemon=True).start()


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
    global last_summary
    idle_since = None
    last_printer_state = None
    while True:
        with lock:
            st = state.get("state")
        if st is None:
            time.sleep(5)
            continue
        if st != last_printer_state:
            log(f"Drucker-Status: {STATE_NAMES.get(st, st)} ({st})")
            last_printer_state = st

        running = proc is not None and proc.poll() is None
        if st in PRINTING:
            idle_since = None
            if not running:
                start()
            elif time.time() - last_progress_change > STALL_SECONDS:
                log(f"WARNUNG: keine neuen Daten von ffmpeg seit {STALL_SECONDS} s, starte Stream neu")
                stop()
                start()
            elif time.time() - last_summary > SUMMARY_EVERY:
                report()
                last_summary = time.time()
        elif running:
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
    threading.Thread(target=overlay_loop, daemon=True).start()
    try:
        control_loop()
    finally:
        stop()
