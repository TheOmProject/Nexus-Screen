"""Handover from a boot splash player to the main window.

Protocol (/run/nexus-splash): the player writes player.pid when it starts drawing, Nexus Screen creates
`ready` when it can be shown, the player stops and creates `released`.

Splash players: Nexus Screen's own splash/player.py and Nexus Video's nexus-video/player.py. Only the first
used to be recognised; with Nexus Video Nexus Screen therefore showed its window at once, never wrote `ready`,
the video kept drawing over the UI until its time limit, and the last video frame stayed on screen (Qt's
linuxfb backend only repaints regions that change). Hence, besides recognising both players:

* `Handover` (a splash is on screen at start): window hidden until the player has released the screen; a
  player that ignores `ready` for RELEASE_MS is stopped (SIGTERM; it is our own user's process) and the window
  is shown anyway, then fully repainted.
* `SplashWatch` (window already visible): a player that appears later is asked to stop at once, and the
  window is fully repainted when it is gone, so no frame of it can stay on screen.
"""
import os
import signal

from PyQt6.QtCore import QObject, QTimer

RUN_DIR = os.environ.get("NEXUS_SPLASH_DIR", "/run/nexus-splash")
# Hand-over protocol this release answers. Nexus Video's player reads this line (it does not import the module)
# and refuses to draw when it is missing or lower than it needs, so updating Nexus Video before Nexus Screen
# never leaves a video frame frozen over the UI. 2 = recognises nexus-video/player.py (v0.2.0-beta.7).
HANDOVER_PROTOCOL = 2
# command-line markers of the splash players that implement the protocol (keep in sync with deploy/precheck.sh)
PLAYER_MARKERS = (b"splash/player.py", b"nexus-video/player.py")


def is_player_cmdline(cmd):
    return any(m in cmd for m in PLAYER_MARKERS)


def _player_pid(run_dir):
    """PID in player.pid if that process is alive and is a splash player (guards against PID reuse)."""
    try:
        pid = int(open(os.path.join(run_dir, "player.pid")).read().strip())
        cmd = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ")
    except (OSError, ValueError):
        return None
    return pid if is_player_cmdline(cmd) else None


def splash_pid(run_dir=RUN_DIR):
    """PID of a live splash player that has not released the screen yet, else None."""
    pid = _player_pid(run_dir)
    return pid if pid and not os.path.exists(os.path.join(run_dir, "released")) else None


def _ask_to_stop(run_dir):
    try:
        open(os.path.join(run_dir, "ready"), "w").close()
    except OSError:
        pass  # run dir gone: the splash has already ended


def full_repaint(window):
    """Repaint every widget: after a splash, regions Qt considers unchanged may still show splash pixels."""
    if window is None:
        return
    from PyQt6.QtWidgets import QWidget
    window.update()
    for child in window.findChildren(QWidget):
        child.update()


class Handover(QObject):
    POLL_MS = 40
    RELEASE_MS = 2000  # the player stops within one frame; never wait longer than this

    def __init__(self, show, run_dir=RUN_DIR, timeout_ms=30000, parent=None, repaint=None):
        super().__init__(parent)
        self._show, self.run_dir, self._repaint = show, run_dir, repaint
        self.state = "waiting"  # waiting -> releasing -> shown
        self.stopped_player = None  # pid terminated because it ignored `ready`
        self._waited = 0
        QTimer.singleShot(timeout_ms, self.ready)  # disconnected printer: show anyway

    def on_data(self, data):
        if data.get("connected"):
            QTimer.singleShot(0, self.ready)  # after this snapshot has reached the screens

    def ready(self):
        if self.state != "waiting":
            return
        self.state = "releasing"
        _ask_to_stop(self.run_dir)
        self._poll()

    def _poll(self):
        released = os.path.exists(os.path.join(self.run_dir, "released")) or splash_pid(self.run_dir) is None
        if not released and self._waited >= self.RELEASE_MS:
            pid = splash_pid(self.run_dir)
            if pid:  # recovery: the player did not hand over; never leave the UI hidden behind it
                try:
                    os.kill(pid, signal.SIGTERM)
                    self.stopped_player = pid
                    print(f"nexus: splash player {pid} ignored 'ready' for {self.RELEASE_MS} ms — stopped",
                          flush=True)
                except OSError as exc:
                    print(f"nexus: splash player {pid} could not be stopped: {exc}", flush=True)
            released = True
        if released:
            self.state = "shown"
            self._show()
            for ms in (0, 300, 1500):  # once shown, and again after the player's last frame may have landed
                QTimer.singleShot(ms, lambda: self._repaint and self._repaint())
            return
        self._waited += self.POLL_MS
        QTimer.singleShot(self.POLL_MS, self._poll)


class SplashWatch(QObject):
    """Window already visible: stop any splash player that is (or starts) drawing, repaint when it is gone.
    Watches for `duration_ms` after start (the boot window), then stops polling."""
    POLL_MS = 250

    def __init__(self, repaint, run_dir=RUN_DIR, duration_ms=180_000, parent=None):
        super().__init__(parent)
        self._repaint, self.run_dir = repaint, run_dir
        self._left = duration_ms
        self.seen = None   # pid of a splash player seen while the window was visible
        self.repaints = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(self.POLL_MS)
        self._tick()

    def _tick(self):
        pid = splash_pid(self.run_dir)
        if pid:
            if pid != self.seen:
                self.seen = pid
                print(f"nexus: splash player {pid} drawing while the UI is visible — asking it to stop", flush=True)
            _ask_to_stop(self.run_dir)
        elif self.seen is not None:
            self.seen = None
            self.repaints += 1
            self._repaint()
            QTimer.singleShot(300, self._repaint)
        self._left -= self.POLL_MS
        if self._left <= 0 and self.seen is None:
            self._timer.stop()
