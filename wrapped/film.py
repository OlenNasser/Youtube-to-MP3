"""Turn the page into a story video, so that it can be watched in Jellyfin.

Chrome draws every frame (driven over a pipe, no extra packages) and ffmpeg joins them,
with the year's top songs as the soundtrack.
"""
import base64
import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
FPS = 30
LIVELY = 2200     # the entrance animations of a slide are over by then
WIDTH, HEIGHT, SCALE = 432, 768, 2.5   # 1080x1920
WORKERS = 4


class FilmError(Exception):
    pass


class Chrome:
    """One headless Chrome with one page, spoken to over file descriptors 3 and 4."""

    def __init__(self, folder):
        binary = next((p for p in map(shutil.which, CHROMES) if p), None)
        if not binary:
            raise FilmError("Google Chrome is not installed, so the video cannot be made")
        high = lambda fd: fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 20)
        ends = [*os.pipe(), *os.pipe()]
        theirs_in, self.out, self.inn, theirs_out = map(high, ends)
        for fd in ends:
            os.close(fd)
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        args = [binary, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
                "--disable-background-networking", "--disable-extensions", "--mute-audio",
                f"--user-data-dir={folder}", "--remote-debugging-pipe", "about:blank"]
        null = os.open(os.devnull, os.O_RDWR)
        try:
            self.pid = os.posix_spawn(binary, args, env, setsid=True, file_actions=[
                *((os.POSIX_SPAWN_DUP2, null, fd) for fd in (0, 1, 2)),
                (os.POSIX_SPAWN_DUP2, theirs_in, 3), (os.POSIX_SPAWN_DUP2, theirs_out, 4)])
        finally:
            for fd in (null, theirs_in, theirs_out):
                os.close(fd)
        self.buffer, self.last, self.session = b"", 0, None
        try:
            pages = self.call("Target.getTargets")["targetInfos"]
            target = next((t["targetId"] for t in pages if t["type"] == "page"), None) \
                or self.call("Target.createTarget", url="about:blank")["targetId"]
            self.session = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            self.call("Emulation.setDeviceMetricsOverride", width=WIDTH, height=HEIGHT,
                      deviceScaleFactor=SCALE, mobile=False)
        except BaseException:
            self.close()
            raise

    def call(self, method, **params):
        self.last += 1
        message = {"id": self.last, "method": method, "params": params}
        if self.session:
            message["sessionId"] = self.session
        os.write(self.out, json.dumps(message).encode() + b"\0")
        deadline = time.monotonic() + 30
        while True:
            head, found, rest = self.buffer.partition(b"\0")
            if found:
                self.buffer = rest
                answer = json.loads(head)
                if answer.get("id") == self.last:
                    if "error" in answer:
                        raise FilmError(f"Chrome refused {method}: {answer['error'].get('message')}")
                    return answer["result"]
                continue
            if not select.select([self.inn], [], [], max(0, deadline - time.monotonic()))[0]:
                raise FilmError(f"Chrome did not answer {method}")
            data = os.read(self.inn, 1 << 20)
            if not data:
                raise FilmError("Chrome stopped unexpectedly")
            self.buffer += data

    def run(self, script):
        answer = self.call("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in answer:
            raise FilmError(f"the page failed: {answer['exceptionDetails'].get('text')}")
        return answer["result"].get("value")

    def open(self, page):
        self.call("Page.navigate", url=page.resolve().as_uri() + "#film")
        for _ in range(100):
            if self.run("document.readyState === 'complete' && !!window.film"):
                self.run("Promise.all([document.fonts.ready, ...[...document.images].map(i => i.decode().catch(() => 0))]).then(() => 1)")
                return self.run("window.film.lengths")
            time.sleep(0.1)
        raise FilmError("the page did not open")

    def picture(self):
        return base64.b64decode(self.call("Page.captureScreenshot", format="jpeg", quality=93,
                                          optimizeForSpeed=True)["data"])

    def close(self):
        for fd in (self.out, self.inn):
            os.close(fd)
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.pid, 0)


def _slide(chrome, number, length, target):
    """One slide as a silent clip. Every frame is drawn at an exact time, so nothing stutters."""
    encoder = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS),
         "-i", "pipe:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
         "-r", str(FPS), "-threads", "3", str(target)], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        chrome.run(f"window.film.show({number})")
        spinning = chrome.run("window.film.spins()")
        frame, frames, image = 0, round(length * FPS / 1000), None
        while frame < frames:
            ms = frame * 1000 / FPS
            chrome.run(f"window.film.at({ms})")
            image = chrome.picture()
            step = 1 if ms < LIVELY or spinning else 5   # then only the progress bar moves
            step = min(step, frames - frame)
            encoder.stdin.write(image * step)
            frame += step
        error = encoder.communicate(timeout=120)[1]
        if encoder.returncode:
            raise FilmError(f"ffmpeg: {error.decode(errors='replace').strip()[-200:]}")
        return image
    except BrokenPipeError:
        raise FilmError("ffmpeg stopped while drawing")
    finally:
        if encoder.poll() is None:
            encoder.kill()
            encoder.wait()


def _soundtrack(songs, seconds):
    """ffmpeg arguments that play a part of each top song, blended into each other."""
    songs = [s for s in songs if os.path.isfile(s)][:5]
    if not songs:
        return [], []
    blend, part = 1.5, (seconds + 1.5 * (len(songs) - 1)) / len(songs)
    inputs, graph = [], []
    for i, song in enumerate(songs, 1):
        known = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", song],
                               capture_output=True, text=True, timeout=30).stdout.strip()
        length = float(known) if known.replace(".", "", 1).isdigit() else 0
        start = max(0, min(length * 0.25, length - part))   # past the intro
        inputs += ["-ss", f"{start:.2f}", "-t", f"{part:.2f}", "-i", song]
        graph.append(f"[{i}:a:0]aresample=44100,aformat=channel_layouts=stereo,loudnorm=I=-15,"
                     f"aresample=44100,apad=whole_dur={part:.2f}[s{i}]")
    joined = "s1"
    for i in range(2, len(songs) + 1):
        graph.append(f"[{joined}][s{i}]acrossfade=d={blend}[j{i}]")
        joined = f"j{i}"
    graph.append(f"[{joined}]afade=t=in:d=0.6,afade=t=out:st={seconds - 3:.2f}:d=3[sound]")
    return inputs, ["-filter_complex", ";".join(graph), "-map", "[sound]", "-c:a", "aac", "-b:a", "192k"]


def make(page, songs, out, title):
    """Write out (.mp4) and a cover picture next to it. Existing files are replaced only when done."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wrapped-") as folder:
        folder = Path(folder)

        def worker(n):
            chrome = Chrome(folder / f"chrome{n}")
            try:
                lengths = chrome.open(page)
                return lengths, {i: _slide(chrome, i, lengths[i], folder / f"{i:03}.mp4")
                                 for i in range(n, len(lengths), WORKERS)}
            finally:
                chrome.close()
        with ThreadPoolExecutor(WORKERS) as pool:
            results = list(pool.map(worker, range(WORKERS)))
        lengths = results[0][0]
        pictures = {k: v for _, part in results for k, v in part.items()}
        (folder / "list").write_text("".join(f"file '{i:03}.mp4'\n" for i in range(len(lengths))))
        seconds = sum(round(x * FPS / 1000) for x in lengths) / FPS
        inputs, sound = _soundtrack(songs, seconds)
        part = out.with_name(f".{out.name}.part")   # hidden from Jellyfin until complete
        try:
            done = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-i", str(folder / "list"), *inputs, *sound,
                 "-map", "0:v", "-c:v", "copy", "-t", f"{seconds:.2f}", "-metadata", f"title={title}",
                 "-movflags", "+faststart", "-f", "mp4", str(part)], capture_output=True, text=True, timeout=300)
            if done.returncode:
                raise FilmError(f"ffmpeg: {done.stderr.strip()[-200:]}")
            cover = out.with_name(f".{out.stem}.jpg.part")
            cover.write_bytes(pictures[len(lengths) - 1])
            for file in (part, cover):
                file.chmod(0o644)
            os.replace(cover, out.with_suffix(".jpg"))
            os.replace(part, out)
        finally:
            part.unlink(missing_ok=True)
    return out
