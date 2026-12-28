"""Bounded MPEG-TS playout for the Linux container."""
import os
import select
import subprocess
import threading
import time
from collections import deque
from urllib.parse import urlsplit

LIMIT = 16 * 1024 * 1024
lock = threading.Lock()
active = {}
history = deque(maxlen=6)


def snapshot():
    with lock:
        return dict(active=[s.copy() for s in active.values()], recent=list(history))


class Clock:
    """Track relative play time from MPEG-TS PCR, including 33-bit wrap."""
    def __init__(self):
        self.tail = b""
        self.last = None
        self.seconds = 0.

    def feed(self, chunk):
        data = self.tail + chunk
        end = len(data) // 188 * 188
        self.tail = data[end:]
        for i in range(0, end, 188):
            if (data[i] == 71 and data[i+3] & 32 and data[i+4] >= 7 and data[i+5] & 16):
                tick = (int.from_bytes(data[i+6:i+10], "big") << 1) | (data[i+10] >> 7)
                if self.last is not None:
                    delta = (tick - self.last) % (1 << 33)
                    if delta < 180000:
                        self.seconds += delta / 90000
                self.last = tick
        return self.seconds


def command(url, preview, fast=True):
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist",
           "https,tls,tcp,crypto", "-tls_verify", "1", "-rw_timeout", "8000000",
           "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1",
           "-reconnect_on_http_error", "408,429,5xx", "-reconnect_max_retries", "3",
           "-reconnect_delay_max", "3", "-reconnect_delay_total_max", "6"]
    if not preview and fast:
        cmd += ["-analyzeduration", "1500000", "-probesize", "4000000"]
    if urlsplit(url).path.lower().endswith(".m3u8"):
        cmd += ["-seg_max_retry", "2"]
    cmd += ["-i", url, "-sn", "-c", "copy"]
    if preview:
        cmd += ["-movflags", "frag_keyframe+empty_moov+default_base_moof",
                "-bsf:a", "aac_adtstoasc", "-f", "mp4"]
    else:
        cmd += ["-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts"]
    return cmd + ["pipe:1"]


def pump(h, proc, state, start, preview):
    # Linux select watches the client even when FFmpeg is blocked on HLS.
    clock = Clock()
    queue = deque()
    target = state["target"]
    pending = 0
    sent = 0
    first = last = epoch = None
    eof = False
    while True:
        now = time.monotonic()
        if not queue and eof:
            return
        if not eof and now - (last or start) > 20:
            raise TimeoutError
        ready = queue and (epoch is not None or not target or clock.seconds >= target
                           or pending >= LIMIT or eof or now - first > target + 1)
        wait = .1
        if ready:
            stamp, chunk = queue[0]
            if epoch is None:
                h.send_response(200)
                h.send_header("Content-Type", "video/mp4" if preview else "video/mpeg")
                h.send_header("Connection", "close")
                h.send_header("Cache-Control", "no-store")
                h.end_headers()
                state.update(status="Live", startup=round(now-start, 2))
                # Give Plex an initial burst, then pace using the source clock.
                epoch = now - min(1.5, target / 2)
            due = epoch + stamp if target else now
            if due <= now:
                if now - due > 1.6:
                    epoch = now - stamp
                h.wfile.write(chunk)
                queue.popleft()
                pending -= len(chunk)
                sent += len(chunk)
                state.update(buffer=round(clock.seconds-stamp, 2),
                             mb=round(sent/1e6, 2))
                continue
            wait = min(wait, due-now)
        readers = [h.connection]
        if not eof and pending < LIMIT:
            readers.append(proc.stdout)
        readable, _, _ = select.select(readers, [], [], wait)
        if h.connection in readable:
            raise ConnectionAbortedError
        if proc.stdout in readable:
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                eof = True
                continue
            now = time.monotonic()
            if last is not None:
                state["gap"] = max(state["gap"], round(now-last, 2))
            else:
                first = now
                state.update(first=round(now-start, 2), status="Puffert")
            last = now
            pending += len(chunk)
            stamp = clock.feed(chunk) if target else 0
            queue.append((stamp, chunk))
            if epoch is None:
                state["buffer"] = round(stamp, 2)


def serve(h, row, preview, seconds):
    start = time.monotonic()
    state = dict(name=row["name"], mode="Vorschau" if preview else "Tuner",
                 target=0 if preview else seconds, status="Verbindet", first=None,
                 startup=None, buffer=0, gap=0, mb=0, retries=0)
    with lock:
        active[id(h)] = state
    try:
        h.connection.settimeout(8)
        for attempt in range(2):
            state.update(retries=attempt, buffer=0)
            with subprocess.Popen(command(row["url"], preview, not attempt),
                                  stdout=subprocess.PIPE) as proc:
                try:
                    pump(h, proc, state, start, preview)
                finally:
                    proc.kill()
            # Never splice a fresh TS timeline into an established response.
            if state["startup"] is not None or time.monotonic()-start > 12:
                break
        state["status"] = "Quelle beendet"
        if state["startup"] is None:
            h.send_error(502, "Stream unavailable")
    except TimeoutError:
        state["status"] = "Zeitüberschreitung"
        if state["startup"] is None:
            h.send_error(504)
    except ConnectionError:
        state["status"] = "Client getrennt"
    except OSError:
        state["status"] = "Ein-/Ausgabefehler"
        if state["startup"] is None:
            h.send_error(502)
    finally:
        with lock:
            active.pop(id(h))
            history.appendleft(state)
