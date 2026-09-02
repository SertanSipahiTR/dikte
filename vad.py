"""Deciding whether a recording actually contains speech.

Absolute thresholds don't travel between machines: one laptop's built-in mic
sits at -70 dBFS when the room is quiet, another clips the same room at -35.
So the main test is relative: speech has to rise clearly above *this
recording's own* noise floor, and it has to last long enough to be a word.

The transcription models are the reason this matters: fed near-silence they
don't return an empty string, they invent one. Whisper is famous for it
("Thanks for watching", "Altyazı M.K."), which is what the phrase list below
catches as a second line of defence.
"""

import math
import re
import unicodedata

# Stock phrases the models produce when handed silence. Kept deliberately
# narrow: only sentences nobody dictates on purpose in a two-second clip.
HALLUCINATIONS = {
    "altyazi mk", "altyazi m k", "altyazi", "altyazilar",
    "abone olmayi unutmayin", "izlediginiz icin tesekkurler",
    "izlediginiz icin tesekkur ederim", "izlediginiz icin tesekkur ederiz",
    "kanalima abone olmayi unutmayin", "altyazi mk altyazi mk",
    "thanks for watching", "thank you for watching", "thanks for watching!",
    "please subscribe", "subscribe to my channel", "you", "bye",
    "mbc masr", "sous titres realises par la communaute damara org",
    "amara org community", "sous titrage st 501",
}
_PUNCTUATION = re.compile(r"[^\w\s]", re.UNICODE)
_SPACES = re.compile(r"\s+")


def to_db(value):
    return 20 * math.log10(value) if value > 0 else -120.0


def _percentile(values, fraction):
    if not values:
        return 0.0
    index = min(len(values) - 1, max(0, int(len(values) * fraction)))
    return values[index]


def analyse(rms_values, chunk_seconds, margin_db=10.0):
    """Turn per-chunk RMS levels into the numbers the decision needs."""
    if not rms_values:
        return {"noise_db": -120.0, "speech_db": -120.0,
                "dynamic_db": 0.0, "voiced_seconds": 0.0}

    ordered = sorted(rms_values)
    noise = _percentile(ordered, 0.10)
    speech = _percentile(ordered, 0.90)
    noise_db, speech_db = to_db(noise), to_db(speech)

    # Anything this far above the recording's own floor counts as voice.
    gate_db = noise_db + margin_db
    voiced = sum(1 for value in rms_values if to_db(value) >= gate_db)

    return {
        "noise_db": noise_db,
        "speech_db": speech_db,
        "dynamic_db": speech_db - noise_db,
        "voiced_seconds": voiced * chunk_seconds,
    }


# A word begins quietly, so a span keeps a little of what came before it;
# cutting on the first loud frame takes the consonant off the front. And a
# breath between two sentences is not a gap worth cutting: the join costs more
# than the fifth of a second it saves.
SPAN_PAD = 0.30
SPAN_MIN_GAP = 0.70


def voiced_spans(rms_values, chunk_seconds, margin_db=10.0,
                 silence_db=-55.0, pad=SPAN_PAD, min_gap=SPAN_MIN_GAP):
    """[(start, end)] in seconds, where somebody is speaking.

    is_silent answers for a whole recording, which is enough to skip one
    outright. This says which parts of one are worth sending: a meeting is
    two channels of equal length, each quiet for as long as the other side
    is talking, so what is paid for is twice the meeting however little was
    actually said.

    The gate is the relative one used everywhere here - so far above this
    recording's own floor - because an absolute threshold does not travel
    between microphones. But a recording whose level never moves has no
    floor to speak of: somebody talking without pause reads as flat as a
    silent room does, and a relative gate on it finds nothing at all. There
    the absolute one decides, the same way is_silent does it.
    """
    if not rms_values:
        return []
    ordered = sorted(rms_values)
    noise_db = to_db(_percentile(ordered, 0.10))
    speech_db = to_db(_percentile(ordered, 0.90))
    if speech_db - noise_db < margin_db:
        loud = (list(range(len(rms_values))) if speech_db >= silence_db else [])
    else:
        gate_db = noise_db + margin_db
        loud = [index for index, value in enumerate(rms_values)
                if to_db(value) >= gate_db]
    if not loud:
        return []

    duration = len(rms_values) * chunk_seconds
    spans = []
    for index in loud:
        start = max(0.0, index * chunk_seconds - pad)
        end = min(duration, (index + 1) * chunk_seconds + pad)
        if spans and start - spans[-1][1] <= min_gap:
            spans[-1][1] = end
        else:
            spans.append([start, end])
    return [(start, end) for start, end in spans]


# How far under the far side a block of the microphone has to sit before it
# is echo rather than somebody talking over them. The speakers playing the
# far side back land on the loopback some 30 dB above the copy the mic picks
# up of it (a healthy loopback reads -21.5 dBFS where the echo in the mic
# reads -55), while a person speaking dominates their own microphone and
# lands within a few dB of whatever their speakers are playing. Ten dB sits
# between the two, and being a difference it does not care how either
# volume knob is set.
ECHO_ATTEN_DB = 10.0


def _their_gate(theirs, margin_db, silence_db):
    """The level the far side's channel has to reach to count as talking."""
    ordered = sorted(theirs)
    noise_db = to_db(_percentile(ordered, 0.10))
    speech_db = to_db(_percentile(ordered, 0.90))
    if speech_db - noise_db < margin_db:
        # A level that never moves is its own floor (voiced_spans does the
        # same), so only the absolute floor can say whether it is speech.
        return silence_db if speech_db >= silence_db else math.inf
    return noise_db + margin_db


def echo_gated(mine, theirs, margin_db=10.0, silence_db=-55.0,
               atten_db=ECHO_ATTEN_DB):
    """The mic's block levels with its echo of the far side held down.

    A microphone hearing the other side through the speakers puts the same
    speech on both channels, and both of them are paid for before the
    transcript drops ours. Energy says which blocks of ours hold nothing
    but that echo: the far side is talking there, and the mic sits far
    below it - the same window-plus-copy shape the text-level echo test
    asks for, read off the levels instead of the words.

    Held down means down to the mic's own floor, not to zero: a floor
    dragged to zero by the masking would drag the speech gate down with it
    and let quiet noise back in as speech. Landing on the floor can only
    lift the percentile, never lower it, so the gate stays a remover.

    The trade the rule makes: a quiet talker sitting more than ten dB
    under a talking far side reads as echo, is held to the floor and so
    ends up absent from the minutes - flip meeting_echo_gate off to keep
    them.
    """
    if not mine or not theirs:
        return list(mine)
    gate_db = _their_gate(theirs, margin_db, silence_db)
    # The floor is the mic's own quiet, and the blocks that show it are the
    # ones where the far side is not talking: a mostly-echo mic never gets
    # ten quiet percent of the whole channel, so a global percentile lands
    # on the echo itself and holds the gate open. Where the far side never
    # stops, no such block exists and the whole channel stands in.
    quiet = [mic for mic, their in zip(mine, theirs) if to_db(their) < gate_db]
    floor = _percentile(sorted(quiet or mine), 0.10)
    out = []
    for mic_value, their_value in zip(mine, theirs):
        their_db = to_db(their_value)
        if (their_db >= gate_db and to_db(mic_value) < their_db - atten_db
                and mic_value > floor):
            out.append(floor)
        else:
            out.append(mic_value)
    return out


# How much of the recent past the live floor is read from. A few seconds:
# long enough that a pause between sentences keeps the room's own quiet as
# the floor, short enough that a room gone quiet for good does not carry
# the last sentence's level around with it.
FLOOR_WINDOW_SECONDS = 3.0

# The same floor window has a blind spot: a talker who does not pause fills
# it with nothing but their own voice, the floor rises to the speech, and
# the margin test stops passing - which would stop the recording on the
# middle of a sentence. So a level also counts as voice while it stays
# this close to the loudest recent voiced level: a talker holding a
# sentence together keeps within a few dB of their own peak, while the
# room after the last word drops thirty and more under it. The half dB
# over six keeps the comparison off the float edge, the way the tests'
# half-dB margins do.
SUSTAIN_DB = 6.5
SUSTAIN_WINDOW_SECONDS = 8.0

# How long the absolute floor stands in for a floor the recording has not
# shown yet: speech from the very first sample leaves no quiet to measure,
# and without a stand-in the first word would never count.
SEED_SECONDS = 1.0


class SilenceWatch:
    """Decides, while a recording is still going, when the silence is final.

    Everything else in this module answers after the fact, on a recording
    that was already stopped. Hands-free dictation needs the same relative
    test live: the user said everything they wanted, and the quiet after
    the last word is the second keypress they did not have to press.

    The floor is the quietest of the last few seconds - a minimum, the
    same trick analyse() uses, because a window speech passed through says
    nothing about how quiet the room is - and voice is a level rising the
    margin above it, or holding within SUSTAIN_DB of the loudest voice
    the recent past still remembers: a talker who never pauses fills the
    floor window with their own voice, and the margin alone would cut
    them off mid-sentence. A recording where nothing ever rose that far
    is not this class's to stop: it holds no speech, and is_silent
    already discards those once they end on their own.

    Each sample carries its own time, so nothing here cares how often the
    meter pushes a level.
    """

    def __init__(self, margin_db=10.0, stop_seconds=0.0, silence_db=-55.0):
        self.margin_db = margin_db
        self.stop_seconds = stop_seconds
        self.silence_db = silence_db
        self._recent = []       # (seconds, dB) inside the floor window
        self._voiced = []       # (seconds, dB) of voice, inside its window
        self._last_voiced = None

    def feed(self, level, seconds):
        """One level sample, 0..1 as the meter pushes it, at seconds in."""
        db = to_db(level)
        self._recent = [(stamp, value) for stamp, value in self._recent
                        if seconds - stamp <= FLOOR_WINDOW_SECONDS]
        self._recent.append((seconds, db))
        floor_db = min(value for _stamp, value in self._recent)
        if seconds <= SEED_SECONDS:
            # Speech from the very start leaves the window no quiet to be
            # its floor; the absolute one stands in until some can exist,
            # and only by going under it, never over a quiet already there.
            floor_db = min(floor_db, self.silence_db)
        self._voiced = [(stamp, value) for stamp, value in self._voiced
                        if seconds - stamp <= SUSTAIN_WINDOW_SECONDS]
        sustained = bool(self._voiced) and db >= max(
            value for _stamp, value in self._voiced) - SUSTAIN_DB
        if db >= floor_db + self.margin_db or sustained:
            self._last_voiced = seconds
            self._voiced.append((seconds, db))

    def should_stop(self, elapsed_seconds):
        """True when the gap since the last voiced moment is long enough."""
        if self.stop_seconds <= 0 or self._last_voiced is None:
            return False
        return elapsed_seconds - self._last_voiced >= self.stop_seconds


def is_silent(stats, silence_db=-55.0, margin_db=10.0, min_voiced_seconds=0.3):
    """True when the recording holds no speech worth sending to the API.

    Three independent reasons, any one of which is enough:
      * the loud end of the recording is below the absolute floor
      * nothing rose far enough above the noise floor for long enough
      * the level never moved, meaning steady hiss, hum or fan noise
    """
    if stats["speech_db"] < silence_db:
        return True
    if stats["voiced_seconds"] < min_voiced_seconds:
        return True
    # Only distrust flat dynamics near the floor; a loud, evenly-spoken
    # sentence legitimately has a narrow range.
    if stats["speech_db"] < silence_db + 12 and stats["dynamic_db"] < margin_db * 0.6:
        return True
    return False


def _normalise(text):
    folded = unicodedata.normalize("NFKD", text.lower())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    folded = folded.replace("ı", "i").replace("ş", "s").replace("ğ", "g")
    return _SPACES.sub(" ", _PUNCTUATION.sub("", folded)).strip()


def looks_like_hallucination(text, duration_seconds, max_duration=6.0):
    """A stock phrase returned for a short clip is almost certainly invented."""
    if duration_seconds > max_duration:
        return False
    normalised = _normalise(text)
    if not normalised:
        return True
    if normalised in HALLUCINATIONS:
        return True
    # "Altyazı M.K. Altyazı M.K. Altyazı M.K.": the same stock line repeated.
    words = normalised.split()
    for phrase in HALLUCINATIONS:
        parts = phrase.split()
        if len(parts) >= 2 and words and len(words) % len(parts) == 0:
            if " ".join(words) == " ".join(parts * (len(words) // len(parts))):
                return True
    return False
