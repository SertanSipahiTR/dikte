"""The tray icon, drawn rather than looked up.

Icon themes are a freedesktop arrangement: a name like audio-input-microphone
is resolved against the theme the desktop is running. Windows runs none, so
every one of those names comes back null there and the tray is handed a blank
square - QIcon.themeName() is "" and there is nothing to search.

So the theme is still asked first, because on a desktop that has one its icons
belong with everything else on the panel, and what is drawn here is what
answers when it has nothing. Drawn rather than shipped as files for the same
reason the overlay is: three shapes at four sizes is less to carry than twelve
images, and it stays sharp at whatever size the tray asks for.
"""

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)

# What the tray asks for at 100%, 125%, 150% and 200% scaling.
SIZES = (16, 24, 32, 64)

# Windows hands a tray icon to the taskbar and tints nothing, so one shade
# cannot serve both: rendered at tray sizes, a dark grey microphone is
# invisible against the dark taskbar Windows 11 ships with. The two coloured
# states carry their own meaning and read on either.
DARK_INK = QColor(0x3C, 0x3C, 0x3C)
LIGHT_INK = QColor(0xE8, 0xE8, 0xE8)
RECORDING = QColor(0xC0, 0x39, 0x2B)
WORKING = QColor(0x1F, 0x6F, 0xEB)


def _scheme():
    """Light or dark, as the desktop currently has it."""
    return QGuiApplication.styleHints().colorScheme()


def _ink(scheme):
    return LIGHT_INK if scheme == Qt.ColorScheme.Dark else DARK_INK


def _microphone(painter, edge):
    """A capsule on a stand: what the tray shows while nothing is happening."""
    ink = _ink(_scheme())
    painter.setPen(QPen(ink, edge * 0.09, cap=Qt.PenCapStyle.RoundCap))
    painter.setBrush(ink)
    body = QRectF(edge * 0.36, edge * 0.14, edge * 0.28, edge * 0.44)
    painter.drawRoundedRect(body, edge * 0.14, edge * 0.14)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    cradle = QRectF(edge * 0.26, edge * 0.30, edge * 0.48, edge * 0.44)
    painter.drawArc(cradle, 180 * 16, 180 * 16)
    painter.drawLine(QPointF(edge * 0.50, edge * 0.74),
                     QPointF(edge * 0.50, edge * 0.86))


def _record(painter, edge):
    """A filled circle: the one shape everything uses for "this is running"."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(RECORDING)
    painter.drawEllipse(QPointF(edge * 0.5, edge * 0.5), edge * 0.30, edge * 0.30)


def _working(painter, edge):
    """An arc with a head on it: turning, without being able to turn."""
    painter.setPen(QPen(WORKING, edge * 0.13, cap=Qt.PenCapStyle.RoundCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    ring = QRectF(edge * 0.20, edge * 0.20, edge * 0.60, edge * 0.60)
    painter.drawArc(ring, 90 * 16, -260 * 16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(WORKING)
    head = QPainterPath()
    head.moveTo(edge * 0.50, edge * 0.06)
    head.lineTo(edge * 0.50, edge * 0.34)
    head.lineTo(edge * 0.76, edge * 0.20)
    painter.drawPath(head)


# The names dikte.py asks the tray for, and what each looks like here. A name
# that is not in it still gets an icon: a blank tray is worse than the wrong
# picture in it.
SHAPES = {
    "audio-input-microphone": _microphone,
    "media-record": _record,
    "view-refresh": _working,
}


def _pixmap(draw, edge):
    pixmap = QPixmap(edge, edge)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw(painter, float(edge))
    finally:
        painter.end()
    return pixmap


def drawn(name):
    """An icon for `name`, at every size a tray is likely to ask for."""
    draw = SHAPES.get(name, _microphone)
    icon = QIcon()
    for edge in SIZES:
        icon.addPixmap(_pixmap(draw, edge))
    return icon


def icon(name):
    """The desktop's icon for `name`, or the one drawn here when it has none."""
    from_theme = QIcon.fromTheme(name)
    return from_theme if not from_theme.isNull() else drawn(name)


# --- the application's own icon -------------------------------------------
#
# A different job from the tray's. That one is a symbol on somebody else's
# taskbar and has to read at 16 pixels in whichever shade it finds itself
# against. This one sits in the Start Menu and the taskbar at 48 and up,
# beside other applications, and is meant to be picked out of them - so it
# brings its own background rather than floating on nothing.

TILE_TOP = QColor(0x3B, 0x82, 0xF6)
TILE_BOTTOM = QColor(0x1D, 0x4E, 0xD8)
# Every size Windows asks for: the taskbar, the Start Menu, Explorer's large
# view, and the tray if it ever reaches for this one.
APPLICATION_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _tile(painter, edge):
    """A rounded square in the application's colour, filling the icon."""
    gradient = QLinearGradient(0.0, 0.0, 0.0, edge)
    gradient.setColorAt(0.0, TILE_TOP)
    gradient.setColorAt(1.0, TILE_BOTTOM)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gradient)
    painter.drawRoundedRect(QRectF(0.0, 0.0, edge, edge),
                            edge * 0.22, edge * 0.22)

    # The same shape as the tray's, in white on the tile and a little heavier:
    # what carries at 16 pixels on a taskbar is thicker than what looks right
    # at 256.
    white = QColor(0xFF, 0xFF, 0xFF)
    painter.setPen(QPen(white, edge * 0.085, cap=Qt.PenCapStyle.RoundCap))
    painter.setBrush(white)
    painter.drawRoundedRect(
        QRectF(edge * 0.395, edge * 0.22, edge * 0.21, edge * 0.34),
        edge * 0.105, edge * 0.105)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(edge * 0.31, edge * 0.36, edge * 0.38, edge * 0.34),
                    180 * 16, 180 * 16)
    painter.drawLine(QPointF(edge * 0.5, edge * 0.70),
                     QPointF(edge * 0.5, edge * 0.79))


def application():
    """The icon for the application itself, at every size Windows asks for."""
    icon = QIcon()
    for edge in APPLICATION_SIZES:
        icon.addPixmap(_pixmap(_tile, edge))
    return icon
