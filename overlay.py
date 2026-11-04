"""The small recording indicator that appears in a screen corner without taking focus."""

import math

from PyQt6.QtCore import Qt, QTimer, QRectF, QPointF
from PyQt6.QtGui import QColor, QCursor, QFont, QPainter, QPainterPath, QPen, QFontMetrics
from PyQt6.QtWidgets import QWidget, QApplication

import theme

BARS = 22
HEIGHT = 56
MIN_WIDTH = 210
MAX_WIDTH = 460
MARGIN = 28
PARTIAL_HEIGHT = 22   # the line of what has been heard so far, under the waveform
GAP = 10        # between two indicators sharing a corner

BG = QColor(22, 24, 29, 238)
BORDER = QColor(255, 255, 255, 28)
TEXT = QColor(235, 237, 242)
MUTED = QColor(150, 156, 168)
REC = QColor(240, 78, 82)
BUSY = QColor(120, 170, 255)
OK = QColor(80, 205, 140)
ERR = QColor(240, 100, 90)
WARN = QColor(240, 180, 80)
THEM = QColor(110, 190, 255)   # the other side of a meeting

ASK = QColor(150, 140, 255)    # recording a command rather than a dictation

LIVE = ("recording", "asking", "meeting")

# The module's own colours as one dictionary, so a themed indicator and a
# system one paint through the same names.
OWN_COLORS = {"base": BG, "border": BORDER, "text": TEXT, "muted": MUTED,
              "accent": BUSY, "rec": REC, "ok": OK, "err": ERR, "warn": WARN,
              "them": THEM, "ask": ASK}


def _themed_colors(name):
    """One of the ported palettes (PORTS.md), as this indicator's colour
    names: the box in the palette's base with this module's translucency,
    the border its own subtle veil over it, and the verdict colours the
    way upstream spells them, lighter on the light palette so they still
    read against white."""
    colors = theme.palette(name)
    base = QColor(colors["base"])
    base.setAlpha(238)
    border = QColor(colors["border"])
    border.setAlpha(60)
    out = {"base": base, "border": border, "text": QColor(colors["text"]),
           "muted": QColor(colors["muted"]), "accent": QColor(colors["accent"])}
    states = (dict(rec="#D52E3F", ok="#187B4B", err="#BD2735", warn="#946000",
                   them="#2460A0", ask="#7048B4") if name == "light" else
              dict(rec="#F04E52", ok="#50CD8C", err="#F0645A", warn="#F0B450",
                   them="#6EBEFF", ask="#968CFF"))
    out.update({key: QColor(value) for key, value in states.items()})
    return out


class Overlay(QWidget):
    """One indicator. Give it `below` and it stacks on top of that one instead
    of covering it, which is what lets a dictation and a command to the agent be
    under way at the same time and still both be visible."""

    def __init__(self, corner="bottom-left", below=None, dismissable=False,
                 screen_name="", theme_name=theme.SYSTEM):
        super().__init__(None)
        self.corner = corner
        # A screen by name, or "" for wherever the mouse is.
        self.screen_name = screen_name
        self.below = below
        # The palette this indicator paints in, or None for this module's
        # own colours, which are the system look.
        self.colors = None
        self.set_theme(theme_name)
        # A job that can run for ten minutes should not have to be watched for
        # ten minutes. Clicking such an indicator puts the progress away; the
        # work carries on and its result still shows up.
        self.dismissable = dismissable
        self.muted = False
        self._stacked = False
        self._below_height = 0   # how tall the one underneath was when this one was placed
        self.state = "idle"
        self.message = ""
        self.levels = [0.0] * BARS
        self.levels2 = [0.0] * BARS   # the other side, while a meeting records
        self.seconds = 0.0
        # A pause is not a state of its own: what is on screen is still the
        # recording, held where the pause found it.
        self.paused = False
        self.partial = ""   # what the live transcriber has heard so far
        # A line of its own under the waveform, shown while nothing has been
        # heard yet: what a question about the selection is sending along.
        self.note = ""
        self._phase = 0.0
        self._concealed = True

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.X11BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # One that can be clicked away has to receive the click, which means it
        # also swallows one aimed at whatever is underneath it. The rest stay
        # transparent to the mouse, as an indicator should be.
        if dismissable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.resize(MIN_WIDTH, HEIGHT)

        self._anim = QTimer(self)
        self._anim.setInterval(33)
        self._anim.timeout.connect(self._tick)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._conceal)

    # ---- public API --------------------------------------------------

    def set_theme(self, name):
        """Paint in one of the ported palettes, or in this module's own
        colours when the name is the system look."""
        self.colors = _themed_colors(name) if name != theme.SYSTEM else None
        self.update()

    def _paint_colors(self):
        return self.colors or OWN_COLORS

    def _accent(self):
        """The colour the current state paints in."""
        colors = self._paint_colors()
        return {"recording": colors["rec"], "asking": colors["ask"],
                "meeting": colors["rec"], "busy": colors["accent"],
                "done": colors["ok"], "warning": colors["warn"],
                "error": colors["err"]}.get(self.state, colors["muted"])

    def show_recording(self, asking=False):
        """The same ribbon either way, in a different colour when what is being
        recorded is a command for Claude rather than something to paste."""
        self.state = "asking" if asking else "recording"
        self.message = ""
        self.seconds = 0.0
        self.paused = False
        self.partial = ""
        self.note = ""
        self.levels = [0.0] * BARS
        self.muted = False   # a new run starts visible, whatever the last one did
        self._hide_timer.stop()
        self._appear()

    def show_meeting(self):
        """Both channels at once: your voice up, the other side down."""
        self.state = "meeting"
        self.message = ""
        self.seconds = 0.0
        # The pause bars and the line of words belong to the dictation
        # before it; a meeting starts with neither.
        self.paused = False
        self.partial = ""
        self.note = ""
        self.levels = [0.0] * BARS
        self.levels2 = [0.0] * BARS
        self._hide_timer.stop()
        self._appear()

    def show_busy(self, message):
        # Muted: the stages keep arriving and are simply not drawn. The state is
        # left alone as well, so nothing repaints the box back onto the screen.
        if self.muted:
            self.message = message
            return
        self.state = "busy"
        self.message = message
        self._hide_timer.stop()
        self._appear()

    def show_done(self, message="", msec=2000):
        self._finish("done", message, msec)

    def show_warning(self, message, msec=9000):
        """Finished, but something the user should know about went wrong."""
        self._finish("warning", message, msec)

    def show_error(self, message, msec=6000):
        self._finish("error", message, msec)

    def _finish(self, state, message, msec):
        """An outcome always shows, even one that was told to be quiet: waving
        the progress away asks not to be watched, not to be kept in the dark."""
        self.muted = False
        self.state = state
        self.message = message
        self._appear()
        self._hide_timer.start(msec)

    def dismiss(self):
        self._hide_timer.stop()
        self._conceal()

    def mousePressEvent(self, event):
        # Only a job in progress can be waved away. A recording is short and
        # ending it by accident would cost the words; an outcome goes on its own.
        if self.dismissable and self.state == "busy":
            self.muted = True
            self.dismiss()
        event.accept()

    @property
    def showing(self):
        """Mapped and actually painting something. The window stays mapped while
        idle, so isVisible() alone would always say yes."""
        return self.isVisible() and not self._concealed

    def push_level(self, level):
        self.levels = self.levels[1:] + [level]

    def push_levels(self, mine, theirs):
        self.levels = self.levels[1:] + [mine]
        self.levels2 = self.levels2[1:] + [theirs]

    def set_seconds(self, seconds):
        self.seconds = seconds

    def set_partial(self, text):
        """What the live transcriber has heard so far, one line under the
        waveform; the ribbon grows a line for it and shows the end of it,
        which is where the words being said are."""
        text = " ".join(str(text or "").split())
        if text == self.partial:
            return
        self.partial = text
        if self.state in LIVE:
            self._resize_to_content()
            self._reposition()
            self.update()

    def set_note(self, text):
        """A line under the waveform for the recording in progress, until
        the live transcriber has words to put there instead."""
        text = " ".join(str(text or "").split())
        if text == self.note:
            return
        self.note = text
        if self.state in LIVE:
            self._resize_to_content()
            self._reposition()
            self.update()

    def set_paused(self, paused):
        """Held, or taken up again. The ribbon and the clock stop of their
        own accord, since nothing feeds them while it is held; the pulse
        in the corner is what says so out loud."""
        self.paused = bool(paused)
        self.update()

    # ---- internals -----------------------------------------------------

    def _appear(self):
        self._resize_to_content()
        self._reposition()
        if not self.isVisible():
            self.show()
        if self._concealed:
            self.raise_()
            self._concealed = False
        if not self._anim.isActive():
            self._anim.start()

    def _conceal(self):
        """Empty the window out instead of unmapping it.

        Unmapping tears the window down and the next dictation builds a new one,
        which makes the compositor repaint whatever sits underneath: on a tiled
        desktop the terminal behind visibly flinches every time the indicator
        goes away. So the window stays mapped and simply paints nothing. It has
        to be a real repaint, not just zero opacity: with the animation stopped
        nothing else damages the surface, and the stale frame would sit on the
        screen until some other event made the compositor redraw it.
        """
        self._anim.stop()
        self.state = "hidden"
        self._concealed = True
        self.repaint()

    def _resize_to_content(self):
        height = HEIGHT
        if self.state in LIVE:
            # A meeting runs long enough to need an hours field.
            width = MIN_WIDTH + (24 if self.state == "meeting" else 0)
            if self.partial or self.note:
                width, height = MAX_WIDTH, HEIGHT + PARTIAL_HEIGHT
        else:
            metrics = QFontMetrics(self._label_font())
            extra = 76 + (18 if self._can_dismiss else 0)
            width = max(MIN_WIDTH,
                        min(MAX_WIDTH, metrics.horizontalAdvance(self.message) + extra))
        self.resize(width, height)

    def _screen(self):
        """The screen this indicator belongs on right now.

        One stacking on another belongs on that one's screen and nowhere
        else: asked for itself it would answer where the mouse is now, which
        is not where the ribbon it stacks on was put a minute ago, and the
        pair would end up a monitor apart with this one raised over nothing.
        Otherwise the one the settings name, when it is plugged in, and
        where the user actually is when none is named or it is not.
        """
        if self.below is not None and self.below.showing:
            return self.below.screen()
        named = next((item for item in QApplication.screens()
                      if self.screen_name and item.name() == self.screen_name),
                     None)
        return (named or QApplication.screenAt(QCursor.pos())
                or QApplication.primaryScreen())

    def _reposition(self):
        area = self._screen().availableGeometry()
        left = "left" in self.corner
        top = "top" in self.corner
        self._stacked = self.below is not None and self.below.showing
        self._below_height = self.below.height() if self._stacked else 0
        # Stack away from the edge the corner sits on, so the pair grows into the
        # screen rather than off it.
        step = (self._below_height + GAP) if self._stacked else 0
        x = area.left() + MARGIN if left else area.right() - self.width() - MARGIN
        y = (area.top() + MARGIN + step if top
             else area.bottom() - self.height() - MARGIN - step)
        self.move(int(x), int(y))

    def _tick(self):
        self._phase += 0.12
        # The one underneath can come and go while this one is up; drop back to
        # the corner when it does rather than leaving a gap where it was.
        if self.below is not None and (
                self.below.showing != self._stacked
                or (self._stacked and self.below.height() != self._below_height)):
            # ...or grows a line of words under its waveform.
            self._reposition()
        if self.state in LIVE:
            # keep the ribbon moving even through a pause in speech
            self.levels = self.levels[1:] + [self.levels[-1] * 0.72]
        if self.state == "meeting":
            self.levels2 = self.levels2[1:] + [self.levels2[-1] * 0.72]
        self.update()

    def _label_font(self):
        font = QFont(self.font())
        font.setPointSizeF(10.5)
        return font

    # ---- painting --------------------------------------------------

    def paintEvent(self, _event):
        if self.state == "hidden":
            return  # translucent window, nothing drawn means nothing shown

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        colors = self._paint_colors()

        path = QPainterPath()
        path.addRoundedRect(rect, 15, 15)
        painter.fillPath(path, colors["base"])
        painter.setPen(QPen(colors["border"], 1))
        painter.drawPath(path)

        accent = self._accent()
        self._draw_indicator(painter, accent)

        if self.state in LIVE:
            self._draw_waveform(painter, accent)
            self._draw_time(painter)
            if self.partial or self.note:
                self._draw_partial(painter)
        else:
            self._draw_message(painter)
            if self._can_dismiss:
                self._draw_dismiss(painter)

    def middle(self):
        """The line the pulse, the waveform and the clock sit on: the middle
        of the ribbon's own band, whether or not a line of words has been
        added under it, so nothing jumps when the line comes and goes."""
        return HEIGHT / 2

    def _draw_indicator(self, painter, accent):
        cx, cy = 26.0, self.middle()
        painter.setPen(Qt.PenStyle.NoPen)
        if self.state in LIVE and self.paused:
            painter.setBrush(accent)
            for x in (cx - 5.0, cx + 1.5):
                painter.drawRoundedRect(QRectF(x, cy - 6.5, 3.5, 13.0), 1.2, 1.2)
        elif self.state in LIVE:
            pulse = 0.62 + 0.38 * (0.5 + 0.5 * math.sin(self._phase * 1.6))
            glow = QColor(accent)
            glow.setAlphaF(0.22 * pulse)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(cx, cy), 13 * pulse, 13 * pulse)
            painter.setBrush(accent)
            painter.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
        elif self.state == "busy":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor(accent), 2.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            span = 100 * 16
            start = int(-self._phase * 320) % (360 * 16)
            painter.drawArc(QRectF(cx - 8, cy - 8, 16, 16), start, span)
        elif self.state == "done":
            pen = QPen(accent, 2.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(
                QPointF(cx - 7, cy), QPointF(cx - 2, cy + 5.5), QPointF(cx + 7.5, cy - 6)
            )
        elif self.state == "warning":
            pen = QPen(accent, 2.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx, cy - 7), QPointF(cx, cy + 1.5))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(QPointF(cx, cy + 6), 1.5, 1.5)
        else:  # error
            pen = QPen(accent, 2.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 6, cy - 6), QPointF(cx + 6, cy + 6))
            painter.drawLine(QPointF(cx + 6, cy - 6), QPointF(cx - 6, cy + 6))

    def _bars(self):
        """(x of the first bar, bar width, distance between two bars)."""
        # A meeting's clock carries an hours field, so it needs more room and
        # the ribbon has to stop earlier.
        left = 46.0
        right = self.width() - (74.0 if self.state == "meeting" else 58.0)
        bar_w = 2.6
        gap = (right - left - BARS * bar_w) / max(1, BARS - 1)
        return left, bar_w, bar_w + gap

    def _bar_colour(self, shaped, accent):
        color = QColor(accent if shaped > 0.04 else self._paint_colors()["muted"])
        color.setAlphaF(0.35 + 0.65 * min(1.0, shaped * 2.2))
        return color

    def _draw_waveform(self, painter, accent=None):
        if accent is None:
            accent = self._accent()
        if self.state == "meeting":
            self._draw_dual_waveform(painter)
            return
        left, bar_w, step = self._bars()
        mid = self.middle()
        painter.setPen(Qt.PenStyle.NoPen)
        for i, level in enumerate(self.levels):
            shaped = min(1.0, level ** 0.55)
            h = 3.0 + shaped * 26.0
            painter.setBrush(self._bar_colour(shaped, accent))
            painter.drawRoundedRect(
                QRectF(left + i * step, mid - h / 2, bar_w, h), 1.3, 1.3
            )

    def _draw_dual_waveform(self, painter):
        """Your microphone above the line, what the speakers play below it.

        Seeing both move is the whole check that a meeting is being captured
        properly: one silent half means that side is not reaching the recording.
        """
        left, bar_w, step = self._bars()
        mid = self.middle()
        colors = self._paint_colors()
        painter.setPen(Qt.PenStyle.NoPen)
        for i, (mine, theirs) in enumerate(zip(self.levels, self.levels2)):
            x = left + i * step
            for level, accent, up in ((mine, colors["rec"], True),
                                      (theirs, colors["them"], False)):
                shaped = min(1.0, level ** 0.55)
                h = 2.0 + shaped * 12.0
                y = mid - 1.5 - h if up else mid + 1.5
                painter.setBrush(self._bar_colour(shaped, accent))
                painter.drawRoundedRect(QRectF(x, y, bar_w, h), 1.3, 1.3)

    def _draw_partial(self, painter):
        font = QFont(self.font())
        font.setPointSizeF(9.0)
        painter.setFont(font)
        painter.setPen(self._paint_colors()["muted"])
        box = QRectF(14, self.height() - PARTIAL_HEIGHT - 2, self.width() - 28,
                     PARTIAL_HEIGHT)
        metrics = QFontMetrics(font)
        # The end rather than the start: the words being said are there. A
        # note is read from its start.
        text = (metrics.elidedText(self.partial, Qt.TextElideMode.ElideLeft,
                                   int(box.width())) if self.partial
                else metrics.elidedText(self.note, Qt.TextElideMode.ElideRight,
                                        int(box.width())))
        painter.drawText(
            box, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text
        )

    def _draw_time(self, painter):
        font = QFont(self.font())
        font.setPointSizeF(10.0)
        font.setFamilies(["monospace"])
        painter.setFont(font)
        painter.setPen(self._paint_colors()["muted"])
        mins, secs = divmod(int(self.seconds), 60)
        hours, mins = divmod(mins, 60)
        text = f"{hours}:{mins:02d}:{secs:02d}" if hours else f"{mins}:{secs:02d}"
        width = 62 if hours else 44
        painter.drawText(
            QRectF(self.width() - width - 12, 0, width, HEIGHT),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
            text,
        )

    @property
    def _can_dismiss(self):
        return self.dismissable and self.state == "busy"

    def _draw_dismiss(self, painter):
        """A faint cross on the right: without it there is nothing to say the
        box can be clicked away, and a feature nobody can see is not one."""
        cx, cy = self.width() - 18.0, self.height() / 2
        pen = QPen(QColor(self._paint_colors()["muted"]), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(cx - 4, cy - 4), QPointF(cx + 4, cy + 4))
        painter.drawLine(QPointF(cx + 4, cy - 4), QPointF(cx - 4, cy + 4))

    def _draw_message(self, painter):
        painter.setFont(self._label_font())
        colors = self._paint_colors()
        painter.setPen({"error": colors["err"], "warning": colors["warn"]}
                       .get(self.state, colors["text"]))
        # Leave the cross its corner rather than running the text under it.
        box = QRectF(46, 0, self.width() - 60 - (18 if self._can_dismiss else 0),
                     self.height())
        metrics = QFontMetrics(self._label_font())
        text = metrics.elidedText(self.message, Qt.TextElideMode.ElideRight, int(box.width()))
        painter.drawText(
            box, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text
        )
