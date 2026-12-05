"""Control main page (sidebar + top bar). Approved. Links the control and calibration
screens; screens not built yet are shown disabled."""
from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QPainter
from PyQt6.QtWidgets import QWidget

from nexus import theme
from nexus.config import sx, sy, smin, cx
from nexus.screens.addon_common import place_buttons
from nexus.widgets import icons
from nexus.widgets.panels import ActionTile

CONTROL = [("move", "Move", "Jog axes and home", icons.control),
           ("temperature", "Temperature", "Heaters and presets", icons.thermometer),
           ("fans", "Fans", "Part and auxiliary fans", icons.fan),
           ("lighting", "Lighting", "LEDs, brightness, colour", icons.bulb),
           ("extruder", "Extruder", "Motor, flow, pressure advance", icons.filament),
           ("macros", "Macros", "Run printer macros", icons.terminal),
           ("webcam", "Webcam", "Live camera view", icons.camera),
           ("timelapse", "Timelapse", "Recording settings", icons.clock)]
CALIBRATION = [("z_offset", "Z Offset", "Nozzle-to-bed distance", icons.z_arrows),
               ("bed_screws", "Bed Screws", "Manual bed levelling", icons.corner),
               ("bed_mesh", "Bed Mesh", "Probe and view the mesh", icons.mesh_grid),
               ("calibrate", "Calibrate", "All calibration tools", icons.crosshair)]


SUBTITLE = "Motion, temperature, fans, lighting and calibration"


def control_notice(data, commands_enabled):
    """Why controls inside these screens may be greyed out, or None when they follow the printer state.
    Keeps three different situations apart: no link to Moonraker, commands switched off on purpose
    (view-only install), and Klipper not ready (only recovery actions)."""
    if not data.get("connected"):
        return "Disconnected from Moonraker — controls return automatically when it answers"
    if not commands_enabled:
        return "View-only mode — printer commands are disabled on this screen"
    if data.get("state") == "error":
        return "Klipper is not ready — only recovery actions are available"
    if data.get("capabilities_ready") is False:
        return "Reading printer capabilities…"
    return None


class ControlPage(QWidget):
    """Main page: keeps the sidebar (Control active) and the flat top bar."""
    section = "control"
    open_screen = pyqtSignal(str)

    def __init__(self, available, parent=None):
        super().__init__(parent)
        self.notice = None
        self._commands = True
        self.tiles = {}
        for key, title, sub, icon in CONTROL + CALIBRATION:
            t = ActionTile(icon, title, sub, parent=self)
            t.clicked.connect(lambda _=False, k=key: self.open_screen.emit(k))
            t.setEnabled(key in available)
            self.tiles[key] = t
        place_buttons([self.tiles[k] for k, *_ in CONTROL], QRectF(cx(8), sy(82), cx(704), sy(180)), 4, 0)
        place_buttons([self.tiles[k] for k, *_ in CALIBRATION], QRectF(cx(8), sy(300), cx(704), sy(90)), 4, 0)

    def set_data(self, data, commands_enabled=None):
        # the main window passes the command mode; generic refreshes (current screen) keep the last one
        if commands_enabled is not None:
            self._commands = commands_enabled
        notice = control_notice(data, self._commands)
        if notice != self.notice:
            self.notice = notice
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(theme.font(theme.TITLE, QFont.Weight.Bold))
        p.setPen(theme.FG)
        p.drawText(QRectF(sx(14), sy(6), sx(500), sy(34)), Qt.AlignmentFlag.AlignVCenter, "Control")
        p.setFont(theme.font(theme.SUBTITLE, QFont.Weight.Medium))
        p.setPen(theme.AMBER if self.notice else theme.DIM)
        p.drawText(QRectF(sx(15), sy(37), cx(700), sy(18)), Qt.AlignmentFlag.AlignVCenter, self.notice or SUBTITLE)
        p.setPen(theme.DIM)
        p.setFont(theme.font(theme.CAPS, QFont.Weight.DemiBold, 0.6))
        for y, label in ((sy(64), "CONTROLS"), (sy(282), "CALIBRATION")):
            p.drawText(QRectF(sx(15), y, sx(300), sy(18)), Qt.AlignmentFlag.AlignVCenter, label)
        p.end()
