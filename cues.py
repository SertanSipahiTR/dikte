"""Optional, non-blocking notification patterns for dictation and voice asks."""

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication


# Offsets in milliseconds from the first beep. The desktop's normal sound
# follows the user's volume settings and needs no bundled media files.
PATTERNS = {
    "start": (0,),
    "stop": (0, 120),
    "done": (0, 120, 240),
    "failed": (0, 160),
}


class AudioCues:
    """Play one pattern at a time on the Qt application thread, when enabled."""

    def __init__(self, enabled=False):
        self.enabled = bool(enabled)
        self._generation = 0

    def cancel(self):
        """Discard pending beeps without changing the user's preference."""
        self._generation += 1

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.cancel()

    def play(self, name):
        if not self.enabled or name not in PATTERNS:
            return
        if QApplication.instance() is None:
            return
        self.cancel()
        generation = self._generation
        offsets = PATTERNS[name]

        def beep(index):
            if not self.enabled or generation != self._generation:
                return
            QApplication.beep()
            if index + 1 < len(offsets):
                delay = offsets[index + 1] - offsets[index]
                QTimer.singleShot(delay, lambda: beep(index + 1))

        beep(0)
