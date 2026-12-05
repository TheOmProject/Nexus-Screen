"""Thumbnail directory for tests that simulate printing Lid_PLA_4h34m.gcode.

The development printer has Moonraker's real thumbnails in ~/printer_data/gcodes/.thumbs; any other machine
(CI, Linux workbench, Windows) does not, and those tests used to fail there for that reason alone. Use the real
directory when it has the file, otherwise a temporary one with a generated 300x300 PNG of the same name.
Needs a QGuiApplication/QApplication to exist before thumbs_dir() is called."""
import glob
import os
import tempfile

from PyQt6.QtGui import QColor, QImage

REAL = os.path.expanduser("~/printer_data/gcodes/.thumbs")
STEM = "Lid_PLA_4h34m"
_tmp = None


def thumbs_dir():
    global _tmp
    if glob.glob(os.path.join(glob.escape(REAL), STEM + "-*x*.png")):
        return REAL
    if _tmp is None:
        _tmp = tempfile.mkdtemp(prefix="nexus-thumbs-")
        img = QImage(300, 300, QImage.Format.Format_RGB32)
        img.fill(QColor("#3b6ea5"))
        img.save(os.path.join(_tmp, STEM + "-300x300.png"), "PNG")
        small = QImage(32, 32, QImage.Format.Format_RGB32)
        small.fill(QColor("#a53b3b"))
        small.save(os.path.join(_tmp, STEM + "-32x32.png"), "PNG")
    return _tmp
