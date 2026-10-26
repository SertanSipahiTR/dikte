"""Level metering, the WAV writer, and what pactl is asked for.

The device list is where a platform port lands first, so the parsing is pinned
here: a source that is not a monitor is an input, one that is belongs to the
speakers, and neither list may go missing when pactl is absent.
"""

import array
import contextlib
import getpass
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
import wave
from unittest import mock

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication

import audio
from i18n import t
from tests.support import (
    DikteTest,
    FakeCompleted,
    linux_only,
    only_these_tools,
    pcm,
    restricting_for_real,
    silence,
    speech,
    stereo,
    tone,
    windows_only,
)
from tests.test_config import acl_entries

# One application for the whole run; Qt allows no second one. A stop hands
# its finishing to a thread of its own, and what that thread announces is
# queued for the thread of whoever connected - delivered there by an event
# loop, which a test has to pump for itself.
_app = QApplication.instance() or QApplication([])

# What ffmpeg prints when asked to list DirectShow devices, copied from a
# machine rather than invented: the names are localised, they arrive on stderr,
# and each one is followed by the alternative name that is unique where the
# friendly one is not.
OPENAL_LISTING = (
    "[in#0 @ 0000] List of OpenAL capture devices on this system:\n"
    "[in#0 @ 0000]   OpenAL Soft on Mikrofon Dizisi (Intel® Smart Sound)\n"
    "[in#0 @ 0000]   OpenAL Soft on Kulaklık (AirPods Pro)\n"
    "Error opening input file dummy.\n"
)

DSHOW_LISTING = (
    '[in#0 @ 0000] "Integrated Camera" (video)\n'
    '[in#0 @ 0000]   Alternative name "@device_pnp_\\\\?\\usb#vid_5986&pid_215d"\n'
    '[in#0 @ 0000] "Mikrofon Dizisi (Intel® Smart Sound)" (audio)\n'
    '[in#0 @ 0000]   Alternative name "@device_cm_{33D9A762}\\wave_{0FEFD438}"\n'
    '[in#0 @ 0000] "Headset (WH-1000XM4)" (audio)\n'
    '[in#0 @ 0000]   Alternative name "@device_cm_{33D9A762}\\wave_{9AB11C22}"\n'
    "Error opening input file dummy.\n"
)


class ChunkLevels(unittest.TestCase):
    def test_silence(self):
        self.assertEqual(audio.chunk_levels(silence(0.1)), (0.0, 0.0))

    def test_nothing_at_all(self):
        self.assertEqual(audio.chunk_levels(b""), (0.0, 0.0))

    def test_half_a_sample_is_not_a_sample(self):
        self.assertEqual(audio.chunk_levels(b"\x00"), (0.0, 0.0))

    def test_an_odd_trailing_byte_is_ignored_rather_than_fatal(self):
        peak, _ = audio.chunk_levels(pcm([16384, 16384]) + b"\x7f")
        self.assertAlmostEqual(peak, 0.5, places=3)

    def test_the_peak_is_the_loudest_sample_either_way(self):
        peak, _ = audio.chunk_levels(pcm([0, 0, -32768, 100]))
        self.assertEqual(peak, 1.0)

    def test_the_rms_of_a_constant_signal_is_that_constant(self):
        _, rms = audio.chunk_levels(pcm([16384] * 100))
        self.assertAlmostEqual(rms, 0.5, places=3)

    def test_the_rms_sits_below_the_peak_for_a_tone(self):
        peak, rms = audio.chunk_levels(tone(0.1, amplitude=16384))
        self.assertLess(rms, peak)
        self.assertGreater(rms, 0.0)

    def test_neither_number_ever_passes_one(self):
        peak, rms = audio.chunk_levels(pcm([-32768] * 100))
        self.assertEqual(peak, 1.0)
        self.assertEqual(rms, 1.0)


class StereoLevels(unittest.TestCase):
    def test_the_channels_are_read_apart(self):
        left, right = audio.stereo_levels(stereo(pcm([16384] * 50),
                                                 pcm([0] * 50)))
        self.assertAlmostEqual(left, 0.5, places=3)
        self.assertEqual(right, 0.0)

    def test_nothing_at_all(self):
        self.assertEqual(audio.stereo_levels(b""), (0.0, 0.0))

    def test_a_partial_frame_is_ignored(self):
        self.assertEqual(audio.stereo_levels(b"\x00\x01\x00"), (0.0, 0.0))

    def test_a_meeting_with_both_sides_talking(self):
        left, right = audio.stereo_levels(stereo(pcm([8192] * 50),
                                                 pcm([-16384] * 50)))
        self.assertAlmostEqual(left, 0.25, places=3)
        self.assertAlmostEqual(right, 0.5, places=3)


class WriteWav(DikteTest):
    def test_the_header_says_what_the_recorder_captured(self):
        path = audio.write_wav(silence(0.5))
        self.addCleanup(os.unlink, path)
        with contextlib.closing(wave.open(path, "rb")) as wav:
            self.assertEqual(wav.getnchannels(), audio.CHANNELS)
            self.assertEqual(wav.getsampwidth(), audio.SAMPLE_WIDTH)
            self.assertEqual(wav.getframerate(), audio.RATE)
            self.assertEqual(wav.getnframes(), int(audio.RATE * 0.5))

    def test_the_samples_survive(self):
        path = audio.write_wav(pcm([1000, -1000, 2000]))
        self.addCleanup(os.unlink, path)
        with contextlib.closing(wave.open(path, "rb")) as wav:
            samples = array.array("h")
            samples.frombytes(wav.readframes(3))
        self.assertEqual(list(samples), [1000, -1000, 2000])

    def test_a_meeting_is_written_at_two_channels(self):
        path = audio.write_wav(stereo(silence(0.1), silence(0.1)), channels=2)
        self.addCleanup(os.unlink, path)
        with contextlib.closing(wave.open(path, "rb")) as wav:
            self.assertEqual(wav.getnchannels(), 2)


SOURCES = [
    {"name": "alsa_input.pci-0000_00_1f.3.analog-stereo",
     "description": "Built-in Audio Analog Stereo"},
    {"name": "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
     "description": "Monitor of Built-in Audio"},
    {"name": "bluez_input.AA_BB.headset", "description": ""},
]


@linux_only
class Devices(DikteTest):
    @contextlib.contextmanager
    def pactl(self, sources=None, sink=None, tools=("pactl",)):
        payloads = {
            "list": FakeCompleted(stdout=json.dumps(
                SOURCES if sources is None else sources)),
            "get-default-sink": FakeCompleted(stdout=(sink or "") + "\n"),
        }

        def run(cmd, **kwargs):
            return payloads["get-default-sink" if "get-default-sink" in cmd
                            else "list"]

        with only_these_tools(*tools), \
                mock.patch.object(subprocess, "run", side_effect=run):
            yield

    def test_no_pactl_installed(self):
        with only_these_tools():
            self.assertEqual(audio.list_sources(), [])
            self.assertEqual(audio.list_monitors(), [])
            self.assertEqual(audio.default_monitor(), "")

    def test_inputs_leave_the_monitors_out(self):
        with self.pactl():
            names = [name for name, _ in audio.list_sources()]
        self.assertEqual(names, [SOURCES[0]["name"], SOURCES[2]["name"]])

    def test_monitors_are_the_other_half(self):
        with self.pactl():
            self.assertEqual([name for name, _ in audio.list_monitors()],
                             [SOURCES[1]["name"]])

    def test_a_device_with_no_description_is_shown_by_its_name(self):
        with self.pactl():
            sources = dict(audio.list_sources())
        self.assertEqual(sources[SOURCES[2]["name"]], SOURCES[2]["name"])

    def test_pactl_output_that_is_not_json(self):
        with only_these_tools("pactl"), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted(stdout="not json")):
            self.assertEqual(audio.list_sources(), [])

    def test_pactl_that_will_not_run(self):
        with only_these_tools("pactl"), \
                mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            self.assertEqual(audio.list_sources(), [])

    def test_pactl_that_exits_non_zero(self):
        with only_these_tools("pactl"), \
                mock.patch.object(subprocess, "run",
                                  side_effect=subprocess.CalledProcessError(1, "pactl")):
            self.assertEqual(audio.list_sources(), [])

    def test_the_default_output_is_found_by_its_monitor(self):
        with self.pactl(sink="alsa_output.pci-0000_00_1f.3.analog-stereo"):
            self.assertEqual(audio.default_monitor(),
                             SOURCES[1]["name"])

    def test_a_default_sink_with_no_monitor_of_its_own(self):
        with self.pactl(sink="alsa_output.usb-something"):
            self.assertEqual(audio.default_monitor(), "")

    def test_no_default_sink_at_all(self):
        with self.pactl(sink=""):
            self.assertEqual(audio.default_monitor(), "")

    def test_a_monitor_is_trusted_when_the_list_is_empty(self):
        """pactl answered about the sink but not about the sources."""
        with self.pactl(sources=[], sink="alsa_output.usb-something"):
            self.assertEqual(audio.default_monitor(),
                             "alsa_output.usb-something.monitor")


class FakeProcess:
    """A pw-record that hands over a fixed buffer and then ends."""

    def __init__(self, data):
        self.stdout = io.BytesIO(data)
        self.stderr = io.BytesIO(b"")
        self.signals = []
        self.terminated = False
        self.returncode = 0
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def send_signal(self, sig):
        self.signals.append(sig)
        self._alive = False

    def terminate(self):
        self.terminated = True
        self._alive = False

    def wait(self, timeout=None):
        self._alive = False
        return 0

    def kill(self):
        self._alive = False


class StubbornProcess:
    """A recorder that ignores the polite stop and has to be killed.

    Records every call made on it, in order, with the wait's timeout.
    """

    def __init__(self):
        self.calls = []

    def poll(self):
        return None  # it never ends on its own

    def send_signal(self, sig):
        self.calls.append("interrupt")

    def terminate(self):
        self.calls.append("interrupt")

    def wait(self, timeout=None):
        self.calls.append(("wait", timeout))
        if "kill" in self.calls:
            return 0
        raise subprocess.TimeoutExpired("pw-record", timeout)

    def kill(self):
        self.calls.append("kill")


class SlowToLeaveProcess(FakeProcess):
    """A recorder that takes its time leaving, the way ffmpeg does while it
    flushes what it has: the asking is instant, the leaving is not, and it
    was the leaving that a stop held the interface for.

    It stays gone only until released - and never for longer than five
    seconds on its own, so nothing hangs for good either way.
    """

    def __init__(self, data):
        super().__init__(data)
        self.released = threading.Event()

    def wait(self, timeout=None):
        self.released.wait(timeout=5)
        self._alive = False
        return 0


def settle(recorder):
    """Wait out the finisher a stop left running, and hear what it said.

    The waiting, the copy and the WAV write belong to a stop's finishing
    thread, so there is nothing to read until that thread has ended; and it
    says what it says cross-thread, which reaches a plain Python slot
    through the event queue, which no test has a loop running for.
    """
    finisher = recorder._finisher
    if finisher is not None:
        finisher.join(timeout=5)
    _app.processEvents()


class Interrupting(DikteTest):
    """How the capture process is told to stop, which is not the same call on
    both platforms and is on the path every single recording ends through."""

    def test_linux_interrupts_it_so_it_flushes_what_it_has(self):
        proc = FakeProcess(b"")
        audio._interrupt_linux(proc)
        self.assertEqual(proc.signals, [signal.SIGINT])

    def test_windows_terminates_it_because_there_is_no_sigint_to_send(self):
        """Popen.send_signal(SIGINT) raises ValueError here, and ValueError is
        not among the exceptions the caller was written to survive, so the
        Linux call does not fail quietly: it takes stop() down with it."""
        proc = FakeProcess(b"")
        audio._interrupt_windows(proc)
        self.assertEqual(proc.signals, [])
        self.assertTrue(proc.terminated)


class Reaping(DikteTest):
    """A recorder that had to be killed is also waited for, or it sits
    unreaped - a zombie - until the whole tray app exits."""

    def ordered_calls(self, recorder):
        recorder._proc = proc = StubbornProcess()
        recorder._terminate()
        return proc, [c if isinstance(c, str) else c[0] for c in proc.calls]

    def test_dictation_waits_for_the_recorder_it_kills(self):
        proc, kinds = self.ordered_calls(audio.Recorder())
        self.assertEqual(kinds, ["interrupt", "wait", "kill", "wait"])
        self.assertIsNotNone(proc.calls[-1][1])  # a bounded wait, not a forever one

    def test_a_meeting_waits_for_the_recorder_it_kills(self):
        proc, kinds = self.ordered_calls(audio.MeetingRecorder())
        self.assertEqual(kinds, ["interrupt", "wait", "kill", "wait"])
        self.assertIsNotNone(proc.calls[-1][1])


@linux_only
class RecordingCommand(DikteTest):
    """Which program captures the microphone, and how it is asked to."""

    def test_parec_is_preferred(self):
        """It speaks to PulseAudio and to PipeWire's compatibility service, so
        it is the one that works on both desktops."""
        with only_these_tools("parec", "pw-record"):
            self.assertEqual(audio.recording_command()[0], "parec")

    def test_pw_record_is_the_fallback(self):
        with only_these_tools("pw-record"):
            self.assertEqual(audio.recording_command()[0], "pw-record")

    def test_neither_is_installed(self):
        with only_these_tools():
            self.assertEqual(audio.recording_command(), [])

    def test_both_capture_the_format_the_rest_of_the_code_expects(self):
        for tool in ("parec", "pw-record"):
            with self.subTest(tool=tool), only_these_tools(tool):
                cmd = audio.recording_command()
                joined = " ".join(cmd)
                self.assertIn(str(audio.RATE), joined)
                self.assertIn(str(audio.CHANNELS), joined)
                self.assertIn("s16", joined)

    def test_parec_is_asked_for_the_level_meter_s_own_chunk(self):
        """Left alone it buffers about two seconds, which the waveform shows as
        a still bar that jumps once a second, and which can cost the tail of a
        recording when the process is asked to stop."""
        with only_these_tools("parec"):
            self.assertIn(f"--latency-msec={audio.CHUNK_LATENCY_MS}",
                          audio.recording_command())

    def test_the_latency_asked_for_is_the_chunk_the_meter_reads(self):
        self.assertEqual(audio.CHUNK_LATENCY_MS,
                         round(audio.CHUNK_FRAMES / audio.RATE * 1000))

    def test_a_chosen_microphone_reaches_either_one(self):
        with only_these_tools("parec"):
            self.assertIn("--device=alsa_input.usb", audio.recording_command(
                "alsa_input.usb"))
        with only_these_tools("pw-record"):
            self.assertIn("--target=alsa_input.usb", audio.recording_command(
                "alsa_input.usb"))

    def test_no_microphone_named_means_no_device_flag(self):
        for tool, flag in (("parec", "--device="), ("pw-record", "--target=")):
            with self.subTest(tool=tool), only_these_tools(tool):
                self.assertFalse([arg for arg in audio.recording_command()
                                  if arg.startswith(flag)])


class WindowsDeviceList(DikteTest):
    """Parsing what ffmpeg says its DirectShow devices are.

    This is the list the settings window offers and the names a recording is
    started against, so it is worth pinning the same way the pactl parsing is.
    """

    def setUp(self):
        super().setUp()
        for cache in ("_dshow_sources", "_openal_sources", "_openal_present"):
            self.patch_attr(audio, cache, None)

    def listing(self, text=DSHOW_LISTING):
        # ffmpeg prints the list while failing to open the device it was given,
        # so the output arrives on stderr and the exit code is not zero.
        self.patch_attr(audio.subprocess, "run",
                        lambda *a, **k: FakeCompleted(stdout="", stderr=text,
                                                      returncode=1))

    def test_the_microphones_are_listed_and_the_camera_is_not(self):
        self.listing()
        with only_these_tools("ffmpeg"):
            found = audio._list_sources_dshow(refresh=True)
        self.assertEqual([label for _, label in found],
                         ["Mikrofon Dizisi (Intel® Smart Sound)",
                          "Headset (WH-1000XM4)"])

    def test_a_device_is_named_by_the_name_that_cannot_repeat(self):
        """Two identical headsets carry one friendly name between them, and the
        alternative name is what tells them apart."""
        self.listing()
        with only_these_tools("ffmpeg"):
            found = audio._list_sources_dshow(refresh=True)
        self.assertEqual(found[0][0], "@device_cm_{33D9A762}\\wave_{0FEFD438}")

    def test_without_ffmpeg_the_list_is_empty_rather_than_an_error(self):
        with only_these_tools():
            self.assertEqual(audio._list_sources_dshow(refresh=True), [])

    def test_the_listing_is_read_as_utf8(self):
        """ffmpeg writes device names in UTF-8 and Windows hands a program the
        machine's code page, so a name with anything but ASCII in it comes back
        mangled and goes on to be shown that way in the settings window."""
        seen = {}

        def remember(*args, **kwargs):
            seen.update(kwargs)
            return FakeCompleted(stdout="", stderr=DSHOW_LISTING, returncode=1)

        self.patch_attr(audio.subprocess, "run", remember)
        with only_these_tools("ffmpeg"):
            audio._list_sources_dshow(refresh=True)
        self.assertEqual(seen.get("encoding"), "utf-8")
        self.assertEqual(seen.get("errors"), "replace")

    def test_asking_twice_only_asks_ffmpeg_once(self):
        """Enumerating costs about a second, and a dictation that has to wait
        for it before recording starts is a dictation with its first word cut
        off."""
        calls = []

        def counted(*args, **kwargs):
            calls.append(args)
            return FakeCompleted(stdout="", stderr=DSHOW_LISTING, returncode=1)

        self.patch_attr(audio.subprocess, "run", counted)
        with only_these_tools("ffmpeg"):
            audio._list_sources_dshow(refresh=True)
            audio._list_sources_dshow()
            audio._list_sources_dshow()
        self.assertEqual(len(calls), 1)


@windows_only
class WindowsRecordingCommand(DikteTest):
    """The DirectShow command, which is what a build without OpenAL falls to."""

    def setUp(self):
        super().setUp()
        for cache in ("_dshow_sources", "_openal_sources", "_openal_present"):
            self.patch_attr(audio, cache, None)
        self.patch_attr(audio, "_has_openal", lambda refresh=False: False)

    def sources(self, *found):
        self.patch_attr(audio, "_list_sources_dshow",
                        lambda refresh=False: list(found))

    def test_it_captures_the_format_the_rest_of_the_code_expects(self):
        self.sources(("@device_cm_{a}", "Mikrofon"))
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command()
        joined = " ".join(cmd)
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("dshow", cmd)
        self.assertIn(str(audio.RATE), joined)
        self.assertIn("s16le", joined)

    def test_a_chosen_microphone_is_the_one_opened(self):
        self.sources(("@device_cm_{a}", "Mikrofon"), ("@device_cm_{b}", "Headset"))
        with only_these_tools("ffmpeg"):
            self.assertIn("audio=@device_cm_{b}",
                          audio.recording_command("@device_cm_{b}"))

    def test_it_is_asked_to_hand_over_each_block_as_it_has_it(self):
        """The counterpart of what parec is asked for on the other platform:
        left to buffer, the waveform stands still and jumps, and the tail of a
        recording can be lost on the way out."""
        self.sources(("@device_cm_{a}", "Mikrofon"))
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command()
        self.assertIn("-flush_packets", cmd)
        self.assertEqual(cmd[cmd.index("-blocksize") + 1], str(audio.CHUNK_BYTES))

    def test_with_none_named_the_first_one_is_opened(self):
        """DirectShow has no notion of a default device: one has to be named,
        so the list decides when the settings have not."""
        self.sources(("@device_cm_{a}", "Mikrofon"), ("@device_cm_{b}", "Headset"))
        with only_these_tools("ffmpeg"):
            self.assertIn("audio=@device_cm_{a}", audio.recording_command())

    def test_no_capture_device_at_all_records_nothing(self):
        self.sources()
        with only_these_tools("ffmpeg"):
            self.assertEqual(audio.recording_command(), [])

    def test_without_ffmpeg_there_is_nothing_to_capture_with(self):
        self.sources(("@device_cm_{a}", "Mikrofon"))
        with only_these_tools():
            self.assertEqual(audio.recording_command(), [])

    def test_the_missing_program_named_is_one_that_exists_here(self):
        """pulseaudio-utils and pipewire-audio are not things to go and
        install on Windows, and a message naming them is a dead end."""
        self.sources()
        failures = []
        recorder = audio.Recorder()
        recorder.failed.connect(failures.append)
        with only_these_tools():
            recorder.start()
        self.assertEqual(len(failures), 1)
        self.assertIn("ffmpeg", failures[0])
        self.assertNotIn("pipewire", failures[0].lower())


@windows_only
class WindowsMeeting(DikteTest):
    """The half of a meeting that is everyone else.

    WASAPI hands over what is being played to an output without any driver
    being installed for it, so the loopback of every speaker is a device a
    meeting can record from. ffmpeg has no input here that carries it, which
    is a fact about ffmpeg rather than about Windows.
    """

    class FakeSpeaker:
        def __init__(self, name):
            self.name = name
            self.isloopback = True

        def recorder(self, **kwargs):
            return mock.MagicMock()

    def soundcard(self, speakers=("Headphones", "Speakers"), default="Speakers"):
        module = mock.Mock()
        module.all_speakers.return_value = [self.FakeSpeaker(n) for n in speakers]
        module.default_speaker.return_value = self.FakeSpeaker(default)
        self.patch_attr(audio, "_soundcard", lambda: module)
        return module

    def test_every_output_can_be_recorded_from(self):
        self.soundcard()
        self.assertEqual([name for name, _ in audio.list_monitors()],
                         ["Headphones", "Speakers"])

    def test_the_default_is_the_output_the_sound_is_going_to(self):
        self.soundcard(default="Headphones")
        self.assertEqual(audio.default_monitor(), "Headphones")

    def test_without_the_library_there_is_nothing_to_offer(self):
        self.patch_attr(audio, "_soundcard", lambda: None)
        self.assertEqual(audio.list_monitors(), [])
        self.assertEqual(audio.default_monitor(), "")

    def test_starting_one_without_the_library_says_what_is_missing(self):
        self.patch_attr(audio, "_soundcard", lambda: None)
        recorder = audio.MeetingRecorder()
        failures = []
        recorder.failed.connect(failures.append)
        recorder.start(str(self.path("meeting.wav")))
        self.assertEqual(len(failures), 1)
        self.assertIn("soundcard", failures[0])
        self.assertFalse(recorder.active)

    def strict_soundcard(self, known):
        """A soundcard that answers for `known` and refuses everything else.

        Matching the real one, measured rather than guessed: what is asked
        for has to be part of the device's name, so a partial name is found
        and a name with something in front of it is not. It raises rather
        than falling back to a default, so a name it does not hold ends the
        meeting.
        """
        module = self.soundcard()

        def get_microphone(target, include_loopback=False):
            if include_loopback:
                return self.FakeSpeaker(target)
            for name in known:
                if target in name:
                    return self.FakeSpeaker(name)
            raise IndexError(f"no device with id {target}")

        module.get_microphone.side_effect = get_microphone
        return module

    def test_a_microphone_chosen_in_the_settings_window_can_be_recorded_from(self):
        """The boxes there are filled from list_sources, which names a device
        the way the recorder that captures dictation does: OpenAL puts its own
        name in front of it. soundcard has never heard of that name and says
        so, so every choice but "Default microphone" ended the meeting before
        it started - including one made only for dictation, since the meeting
        falls back to it."""
        stored = "OpenAL Soft on Kulaklık (AirPods Pro)"
        self.patch_attr(audio, "list_sources",
                        lambda refresh=False: [(stored, "Kulaklık (AirPods Pro)")])
        self.strict_soundcard({"Kulaklık (AirPods Pro)"})
        capture = audio._open_capture_windows(stored, "Speakers")
        self.addCleanup(capture.wait, 1)
        self.addCleanup(capture.terminate)
        self.assertIsNotNone(capture)

    def test_a_name_soundcard_gave_us_is_still_taken_as_it_is(self):
        """list_monitors fills the speaker box from soundcard itself, and a
        microphone id could be stored the same way one day. A translation
        that only understood the other list would break those."""
        self.patch_attr(audio, "list_sources", lambda refresh=False: [])
        self.strict_soundcard({"Kulaklık (AirPods Pro)"})
        capture = audio._open_capture_windows("Kulaklık (AirPods Pro)", "Speakers")
        self.addCleanup(capture.wait, 1)
        self.addCleanup(capture.terminate)
        self.assertIsNotNone(capture)

    def test_a_microphone_that_is_gone_is_reported_rather_than_guessed_at(self):
        self.patch_attr(audio, "list_sources", lambda refresh=False: [])
        self.strict_soundcard({"Kulaklık (AirPods Pro)"})
        with self.assertRaises(OSError):
            audio._open_capture_windows("Webcam nobody plugged in", "Speakers")

    def test_starting_one_without_numpy_says_what_is_missing_too(self):
        """It was imported inside the thread that drains the streams, whose
        `except Exception` is there to end quietly when a device goes away.
        An ImportError landed in it too: the thread stopped, the meeting came
        back with nothing in it, and nothing anywhere said why. A build that
        failed to collect numpy behaves exactly like that."""
        self.soundcard()
        self.patch_attr(audio, "_numpy", lambda: None)
        recorder = audio.MeetingRecorder()
        failures = []
        recorder.failed.connect(failures.append)
        recorder.start(str(self.path("meeting.wav")))
        self.assertEqual(len(failures), 1)
        self.assertIn("numpy", failures[0])
        self.assertFalse(recorder.active)

    def test_the_microphone_list_is_still_the_directshow_one(self):
        self.patch_attr(audio, "_list_sources_windows",
                        lambda refresh=False: [("@device_cm_{a}", "Mikrofon")])
        self.assertEqual(audio.list_sources(), [("@device_cm_{a}", "Mikrofon")])


@windows_only
class MicProbeWindows(DikteTest):
    """The fraction of a second before a meeting starts that listens to the
    microphone it is about to record an hour of.

    The probe opens the microphone the way a meeting does - WASAPI through
    soundcard - reads a little of it, and closes it again without anything
    reaching a file, so a mute the operating system applied is heard before
    the hour rather than after it.
    """

    class Microphone:
        """A microphone as the probe uses it: a recorder handed kwargs."""

        def __init__(self, block):
            self.block = block
            self.kwargs = None

        def recorder(self, **kwargs):
            self.kwargs = kwargs
            return MicProbeWindows.Stream(self.block)

    class Stream:
        """record() hands the same block over again and again, the way a
        microphone hands over whatever keeps arriving."""

        def __init__(self, block):
            self.block = block

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def record(self, numframes=None):
            return self.block

    def floats(self, samples):
        """s16 counts as the float32 samples WASAPI hands over."""
        import numpy
        return numpy.asarray(samples, dtype="float32") / 32768.0

    def card(self, block, default=False):
        microphone = self.Microphone(block)
        module = mock.Mock()
        if default:
            module.default_microphone.return_value = microphone
        else:
            module.get_microphone.return_value = microphone
        self.patch_attr(audio, "_soundcard", lambda: module)
        self.patch_attr(audio, "list_sources", lambda refresh=False: [])
        return module, microphone

    def probe(self, block, **kwargs):
        self.card(block)
        return audio.mic_probe("Mikrofon", **kwargs)

    def test_a_microphone_with_speech_on_it_reads_as_alive(self):
        talking = self.floats([9000, -9000] * 512)
        probe = self.probe(talking, seconds=0.05)
        self.assertTrue(probe.ok)
        self.assertAlmostEqual(probe.peak_dbfs, -11.22, delta=0.05)
        self.assertAlmostEqual(probe.rms_dbfs, -11.22, delta=0.05)

    def test_a_microphone_the_operating_system_muted_reads_as_dead(self):
        muted = self.floats([0] * 1024)
        probe = self.probe(muted, seconds=0.05)
        self.assertFalse(probe.ok)
        # A digital zero has no level to report; the floor it reads as is
        # below anything a 16-bit sample can hold.
        self.assertEqual(probe.peak_dbfs, -100.0)
        self.assertEqual(probe.rms_dbfs, -100.0)

    def test_the_microphone_is_opened_the_way_a_meeting_opens_it(self):
        module, microphone = self.card(self.floats([9000, -9000] * 512))
        audio.mic_probe("Mikrofon", seconds=0.05)
        module.get_microphone.assert_called_once_with("Mikrofon")
        self.assertEqual(microphone.kwargs,
                         {"samplerate": audio.RATE, "channels": 1,
                          "blocksize": audio.CHUNK_FRAMES})

    def test_a_microphone_chosen_in_the_settings_window_is_translated(self):
        """The boxes there are filled from list_sources, which names a
        device the way the recorder that captures dictation does. The probe
        asks for it under the name the meeting's own open would."""
        stored = "OpenAL Soft on Kulaklık (AirPods Pro)"
        module, _ = self.card(self.floats([9000, -9000] * 512))
        self.patch_attr(audio, "list_sources",
                        lambda refresh=False: [(stored, "Kulaklık (AirPods Pro)")])
        audio.mic_probe(stored, seconds=0.05)
        module.get_microphone.assert_called_once_with("Kulaklık (AirPods Pro)")

    def test_no_target_means_the_default_microphone(self):
        module, _ = self.card(self.floats([9000, -9000] * 512), default=True)
        probe = audio.mic_probe("", seconds=0.05)
        module.get_microphone.assert_not_called()
        module.default_microphone.assert_called_once_with()
        self.assertTrue(probe.ok)

    def test_a_microphone_that_is_not_there_raises_the_meeting_error(self):
        module = mock.Mock()
        module.get_microphone.side_effect = IndexError("no device with id X")
        self.patch_attr(audio, "_soundcard", lambda: module)
        with self.assertRaises(OSError) as raised:
            audio.mic_probe("Webcam nobody plugged in", seconds=0.05)
        self.assertIn("no device", str(raised.exception))

    def test_without_the_libraries_it_raises_what_a_meeting_start_would(self):
        self.patch_attr(audio, "_soundcard", lambda: None)
        with self.assertRaises(OSError) as missing_card:
            audio.mic_probe("", seconds=0.05)
        self.assertIn("soundcard", str(missing_card.exception))
        self.card(self.floats([9000] * 512))
        self.patch_attr(audio, "_numpy", lambda: None)
        with self.assertRaises(OSError) as missing_numpy:
            audio.mic_probe("", seconds=0.05)
        self.assertIn("numpy", str(missing_numpy.exception))

    def test_a_microphone_that_hands_over_nothing_is_no_verdict(self):
        """A capture that never delivered a sample cannot be called silent:
        silence is samples that say zero, and this is a device that did not
        answer at all. The probe says it could not tell rather than dead."""
        with self.assertRaises(OSError):
            self.probe(self.floats([]), seconds=0.05)


class MicProbeLinux(DikteTest):
    """The same probe where a meeting's microphone is ffmpeg's pulse input.

    The process is faked, so this runs everywhere: what is pinned is the
    command the probe builds - the meeting's own input, capped at a
    fraction of a second - and what it reads out of the samples it is
    handed.
    """

    def probe(self, target="Mikrofon", stdout=b"", stderr=b""):
        run = mock.Mock(return_value=FakeCompleted(stdout=stdout, stderr=stderr))
        with only_these_tools("ffmpeg"), \
                mock.patch.object(subprocess, "run", run):
            result = audio._probe_stats(audio._probe_linux(target, 0.05))
        return result, run.call_args.args[0]

    def test_the_probe_reads_the_input_a_meeting_records_through(self):
        _, cmd = self.probe(stdout=pcm([9000] * 800))
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertEqual(cmd[cmd.index("-f") + 1], "pulse")
        self.assertIn("Mikrofon", cmd)
        self.assertIn("0.05", cmd)

    def test_with_no_target_it_reads_the_default_source(self):
        _, cmd = self.probe(target="", stdout=pcm([9000] * 800))
        self.assertIn("default", cmd)

    def test_a_microphone_with_speech_on_it_reads_as_alive(self):
        probe, _ = self.probe(stdout=pcm([9000, -9000] * 400))
        self.assertTrue(probe.ok)

    def test_a_microphone_the_operating_system_muted_reads_as_dead(self):
        probe, _ = self.probe(stdout=silence(0.05))
        self.assertFalse(probe.ok)

    def test_clicks_in_zeros_read_as_dead_through_the_command(self):
        """The probe that passed a muted channel as alive: a full-scale
        click carries enough energy for the RMS bar on its own."""
        clicks = pcm([0] * 6400 + [32767] + [0] * 6399)
        probe, _ = self.probe(stdout=clicks)
        self.assertFalse(probe.ok)

    def test_an_ffmpeg_that_captured_nothing_is_an_error_not_a_verdict(self):
        with self.assertRaises(OSError) as raised:
            self.probe(stderr=b"[error] No such source\n")
        self.assertIn("No such source", str(raised.exception))

    def test_an_ffmpeg_that_never_came_back_is_an_error_too(self):
        run = mock.Mock(side_effect=subprocess.TimeoutExpired("ffmpeg", 1))
        with only_these_tools("ffmpeg"), \
                mock.patch.object(subprocess, "run", run):
            with self.assertRaises(OSError):
                audio._probe_linux("Mikrofon", 0.05)

    def test_without_ffmpeg_it_raises_what_a_meeting_start_would(self):
        with only_these_tools():
            with self.assertRaises(OSError) as raised:
                audio._probe_linux("Mikrofon", 0.05)
        self.assertIn("ffmpeg", str(raised.exception))

    @linux_only
    def test_mic_probe_routes_to_the_pulse_input(self):
        run = mock.Mock(return_value=FakeCompleted(stdout=pcm([9000] * 800)))
        with only_these_tools("ffmpeg"), \
                mock.patch.object(subprocess, "run", run):
            probe = audio.mic_probe("Mikrofon", seconds=0.05)
        self.assertTrue(probe.ok)
        self.assertIn("pulse", run.call_args.args[0])


class MicProbeThreshold(unittest.TestCase):
    """Where quiet stops and dead begins.

    From the recording that wanted the check: healthy speech peaks between
    -3 and -12 dBFS and its RMS sits well clear of -40, while the channel
    the operating system had muted showed transients near -11 with an RMS
    of -55 - zeros between the clicks. The line is drawn at -50 dBFS of
    RMS, and 16-bit samples land on either side of it one count apart.
    """

    def test_the_line_is_minus_fifty_dbfs_of_rms(self):
        self.assertEqual(audio.DEAD_RMS_DBFS, -50.0)

    def test_one_count_under_the_line_is_dead(self):
        probe = audio._probe_stats(pcm([103] * 1600))
        self.assertFalse(probe.ok)
        self.assertAlmostEqual(probe.rms_dbfs, -50.05, delta=0.01)

    def test_one_count_over_the_line_is_alive(self):
        probe = audio._probe_stats(pcm([104] * 1600))
        self.assertTrue(probe.ok)
        self.assertAlmostEqual(probe.rms_dbfs, -49.97, delta=0.01)


class MicProbeClicks(unittest.TestCase):
    """The other half of the dead-microphone line: what an RMS of clicks is.

    A single full-scale sample in a grab of zeros reads -41 dBFS of RMS -
    over the bar above, so the muted channel that carried nothing but
    sparse clicks passed the probe as a live microphone. A voice, any
    voice, has thousands of samples in a row above a whisper-quiet level,
    so the probe also asks what share of the grab that is.
    """

    def test_a_single_full_scale_click_in_zeros_is_not_a_voice(self):
        click = pcm([0] * 6400 + [32767] + [0] * 6399)      # 0.8 s
        probe = audio._probe_stats(click)
        self.assertGreater(probe.rms_dbfs, audio.DEAD_RMS_DBFS)
        self.assertFalse(probe.ok)

    def test_a_few_sparse_clicks_are_not_a_voice_either(self):
        samples = [0] * 12800
        for start in (1000, 5000, 9000):
            samples[start] = 32767
            samples[start + 1] = -32767
        probe = audio._probe_stats(pcm(samples))
        self.assertGreater(probe.rms_dbfs, audio.DEAD_RMS_DBFS)
        self.assertFalse(probe.ok)

    def test_real_speech_has_the_share_of_live_samples_a_voice_has(self):
        """Half of `speech` is zeros - the pauses between words - and the
        share over the line is still half the grab, nothing like clicks."""
        self.assertTrue(audio._probe_stats(speech(0.8)).ok)

    def test_the_live_share_bar_is_two_percent(self):
        self.assertEqual(audio.PROBE_MIN_LIVE_FRACTION, 0.02)

    def test_a_sample_counts_as_live_from_sixteen_counts(self):
        """Above the one- and two-count dither a muted device still hands
        over, and far below any speech: 16 counts is about -66 dBFS."""
        self.assertEqual(audio.PROBE_LIVE_SAMPLE, 16)

    def test_the_bar_is_reached_at_two_percent_of_the_grab(self):
        exactly = [0] * 1568 + [8000] * 32          # 2.0% of 1600
        self.assertTrue(audio._probe_stats(pcm(exactly)).ok)

    def test_just_under_the_bar_is_dead(self):
        just_under = [0] * 1569 + [8000] * 31       # 1.94% of 1600
        self.assertFalse(audio._probe_stats(pcm(just_under)).ok)


class WhereTheRecorderComplains(DikteTest):
    """What the capturing program says about itself while it runs, and where.

    Not tied to a platform: the program is different on each and the pipe is
    the same. The meeting recorder hands ffmpeg a file for this, with a
    comment saying a pipe nobody drains fills up and blocks the program
    writing to it. Dictation is the same program on Windows and a similar one
    elsewhere, and only its stdout is read while a recording runs.
    """

    def run_recorder(self, said=b""):
        recorder = audio.Recorder()
        failures = []
        recorder.failed.connect(failures.append)
        given = {}

        def popen(cmd, **kwargs):
            given.update(kwargs)
            where = kwargs.get("stderr")
            if said and hasattr(where, "write"):
                # The real one writes wherever it was pointed, so this does
                # too rather than assuming where that is.
                where.write(said)
                where.flush()
            return FakeProcess(b"")

        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", side_effect=popen):
            recorder.start()
            recorder._thread.join(timeout=5)
        return given, failures

    def test_it_is_not_given_a_pipe_nobody_drains(self):
        """A device chatty enough to fill the pipe stops the program
        mid-recording: the level meter freezes and the capture is cut short,
        for a reason that only appears once the pipe is finally read."""
        given, _ = self.run_recorder()
        self.assertIsNot(given.get("stderr"), subprocess.PIPE)

    def test_it_is_somewhere_the_recorder_can_read_back(self):
        """Whatever it is given has to be readable afterwards: the message is
        what separates "no microphone" from "you said nothing", and those send
        somebody looking in different places. What it says is covered where
        the pump is driven directly, since a signal raised on the recorder's
        own thread needs an event loop nobody runs in a test."""
        given, _ = self.run_recorder(said=b"Device or resource busy\n")
        where = given.get("stderr")
        where.seek(0)
        self.assertIn(b"Device or resource busy", where.read())


class WhetherTheStartTook(DikteTest):
    """start() says whether a capture began. It refused in three ways and
    said so in only two of them, and to the signal rather than the caller:
    the state machine above it took every start for a recording."""

    def recorder(self):
        recorder = audio.Recorder()
        self.failures = []
        recorder.failed.connect(self.failures.append)
        return recorder

    def test_a_start_that_took_says_so(self):
        recorder = self.recorder()
        self.patch_attr(audio, "recording_command", lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", return_value=FakeProcess(b"")):
            self.assertTrue(recorder.start())
        recorder._thread.join(timeout=5)
        self.assertEqual(self.failures, [])

    def test_no_recorder_on_the_machine_is_a_start_that_did_not_take(self):
        recorder = self.recorder()
        self.patch_attr(audio, "recording_command", lambda target="": [])
        self.assertIs(recorder.start(), False)
        self.assertEqual(len(self.failures), 1)

    @windows_only
    def test_no_microphone_is_not_reported_as_a_missing_recorder(self):
        """ffmpeg is installed and no device was named: what is missing is
        a microphone, and telling the user to install ffmpeg sends them
        looking for a thing they already have."""
        recorder = self.recorder()
        self.patch_attr(audio, "recording_command", lambda target="": [])
        self.patch_attr(audio.shutil, "which", lambda name: "C:/Tools/ffmpeg.exe")
        self.assertIs(recorder.start(), False)
        self.assertEqual(len(self.failures), 1)
        self.assertIn("microphone", self.failures[0])
        self.assertNotIn("ffmpeg", self.failures[0])

    @windows_only
    def test_a_device_named_by_hand_keeps_the_recorder_message(self):
        """A named device that cannot be found is the recorder's to report;
        only an unnamed default with ffmpeg present turns into "no
        microphone"."""
        recorder = self.recorder()
        self.patch_attr(audio, "recording_command", lambda target="": [])
        self.patch_attr(audio.shutil, "which", lambda name: "C:/Tools/ffmpeg.exe")
        self.assertFalse(recorder.start(target="Mikrofon"))
        self.assertEqual(len(self.failures), 1)
        self.assertIn("ffmpeg", self.failures[0])

    def test_a_program_that_would_not_start_is_one_that_did_not_take(self):
        recorder = self.recorder()
        self.patch_attr(audio, "recording_command", lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", side_effect=OSError("no")):
            self.assertFalse(recorder.start())
        self.assertEqual(len(self.failures), 1)

    def test_a_stop_still_finishing_refuses_the_start_and_tells_the_caller(self):
        """The one refusal with nothing to report: the press did nothing,
        and the next one will. The caller has to be told it did nothing."""
        recorder = self.recorder()
        recorder._finisher = mock.Mock(is_alive=lambda: True)
        self.patch_attr(audio, "recording_command", lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen",
                               return_value=FakeProcess(b"")) as popen:
            self.assertIs(recorder.start(), False)
        self.assertFalse(popen.called)
        self.assertEqual(self.failures, [])


@linux_only
class RecorderChain(DikteTest):
    """Start to WAV, with pw-record faked out."""

    def record(self, data, target="", max_seconds=300):
        recorder = audio.Recorder()
        results = []
        failures = []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.failed.connect(failures.append)
        proc = FakeProcess(data)
        with only_these_tools("pw-record"), \
                mock.patch.object(subprocess, "Popen", return_value=proc) as popen:
            recorder.start(target=target, max_seconds=max_seconds)
            recorder._thread.join(timeout=5)
            recorder.stop()
            settle(recorder)
        return recorder, results, failures, popen

    def test_the_capture_format_is_what_the_rest_of_the_code_expects(self):
        _, _, _, popen = self.record(silence(1.0))
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], "pw-record")
        self.assertIn(f"--rate={audio.RATE}", cmd)
        self.assertIn(f"--channels={audio.CHANNELS}", cmd)
        self.assertIn("--format=s16", cmd)
        self.assertEqual(cmd[-1], "-")

    def test_no_target_means_no_target_flag(self):
        _, _, _, popen = self.record(silence(0.5))
        self.assertFalse([arg for arg in popen.call_args.args[0]
                          if arg.startswith("--target=")])

    def test_a_chosen_microphone_is_passed_on(self):
        _, _, _, popen = self.record(silence(0.5), target="alsa_input.usb")
        self.assertIn("--target=alsa_input.usb", popen.call_args.args[0])

    def test_a_recording_ends_as_a_wav_with_its_duration_and_levels(self):
        _, results, failures, _ = self.record(tone(1.0))
        self.assertEqual(failures, [])
        path, duration, rms = results[0]
        self.addCleanup(os.unlink, path)
        self.assertAlmostEqual(duration, 1.0, places=2)
        self.assertTrue(rms)
        self.assertGreater(max(rms), 0.0)
        with contextlib.closing(wave.open(path, "rb")) as wav:
            self.assertEqual(wav.getnframes(), audio.RATE)

    def test_a_stray_keypress_is_not_a_recording(self):
        _, results, failures, _ = self.record(silence(0.1))
        self.assertEqual(results, [])
        self.assertIn("0.3", failures[0])

    def test_a_cancelled_recording_produces_nothing(self):
        recorder = audio.Recorder()
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        proc = FakeProcess(tone(1.0))
        with only_these_tools("pw-record"), \
                mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
            recorder._thread.join(timeout=5)
            recorder.cancel()
            recorder.stop()
            settle(recorder)
        self.assertEqual(results, [])

    def test_a_recording_that_runs_past_the_limit_is_cut_off(self):
        _, results, _, _ = self.record(tone(3.0), max_seconds=1)
        path, duration, _ = results[0]
        self.addCleanup(os.unlink, path)
        self.assertLessEqual(duration, 1.1)

    def test_a_recorder_that_is_not_installed_at_all(self):
        recorder = audio.Recorder()
        failures = []
        recorder.failed.connect(failures.append)
        with only_these_tools():
            recorder.start()
        self.assertEqual(len(failures), 1)
        self.assertIn("pulseaudio-utils", failures[0])

    def pump(self, data=b"", stderr=b"", stopping=False, cancelled=False):
        """Run the pump in this thread, where a queued signal would need an
        event loop nobody is running here. Returns (failures, deaths)."""
        recorder = audio.Recorder()
        failures, deaths = [], []
        recorder.failed.connect(failures.append)
        recorder.died.connect(lambda: deaths.append(True))
        proc = FakeProcess(data)
        proc._alive = False
        recorder._proc = proc
        # Where the recorder keeps what the program said about itself: a file
        # rather than a pipe, because only stdout is read while it runs.
        recorder._log = io.BytesIO(stderr)
        recorder._max_bytes = 10 ** 9
        recorder._stopping = stopping
        recorder._cancelled = cancelled
        recorder._pump()
        return failures, deaths

    def test_a_recorder_that_died_on_its_own_says_so(self):
        """parec refused the device, or the sound server went away."""
        failures, deaths = self.pump(stderr=b"connection refused\n")
        self.assertEqual(len(failures), 1)
        self.assertIn("connection refused", failures[0])
        self.assertEqual(deaths, [])

    def test_a_death_with_nothing_on_stderr_still_names_the_exit_code(self):
        failures, _ = self.pump()
        self.assertIn("exit code", failures[0])

    def test_a_recording_we_ended_ourselves_is_not_a_death(self):
        """Otherwise a stray keypress produces two errors, and the first one
        sends the user looking for a broken sound server."""
        self.assertEqual(self.pump(stopping=True), ([], []))

    def test_a_cancelled_recording_is_not_a_death(self):
        self.assertEqual(self.pump(cancelled=True), ([], []))

    def test_a_recorder_that_captured_something_and_then_ended_is_a_death(self):
        """The microphone went away, or the recorder quit, partway through.
        Nothing more will arrive from it, and the recording is worth what it
        holds: the run is handed over as a death - the caller stops it, the
        buffer is written out and the words kept - rather than left standing
        there until the user notices the waveform has gone still."""
        failures, deaths = self.pump(data=silence(0.5))
        self.assertEqual(failures, [])
        self.assertEqual(deaths, [True])

    def test_a_short_recording_reports_only_that(self):
        _, results, failures, _ = self.record(silence(0.1))
        self.assertEqual(results, [])
        self.assertEqual(len(failures), 1)
        self.assertIn("0.3", failures[0])

    def test_a_recorder_that_could_not_start(self):
        recorder = audio.Recorder()
        failures = []
        recorder.failed.connect(failures.append)
        with only_these_tools("pw-record"), \
                mock.patch.object(subprocess, "Popen", side_effect=OSError("nope")):
            recorder.start()
        self.assertEqual(len(failures), 1)
        self.assertFalse(recorder.active)


class GatedProcess(FakeProcess):
    """A recorder whose stdout stops answering after `gate_after` chunks
    until the test lets it go on: the one way to get a word in between two
    chunks of a buffer that is otherwise read in a moment."""

    def __init__(self, data, gate_after):
        super().__init__(data)
        self.gate = threading.Event()
        self._reads = 0
        self._gate_after = gate_after
        self._data = self.stdout
        self.stdout = self

    def read(self, count):
        self._reads += 1
        if self._reads == self._gate_after + 1:
            self.gate.wait(5)
        return self._data.read(count)


class Holding(DikteTest):
    """Stop taking sound in without letting go of the microphone.

    The capture program keeps running and keeps handing blocks over; they
    are dropped as they arrive rather than kept. Stopping it instead would
    mean asking the sound server for the device again on the way back, and
    that is the one moment another application can take it. What was said
    while it was held is gone, which is the point: the two halves meet as
    one splice, with none of the phone call in between.
    """

    def recorder_on(self, proc, hearing=None):
        """A recorder started on `proc`, with `hearing(recorder, level)`
        told of every chunk as it lands, on the pump's own thread: connected
        before the start, since a buffer held in memory is read in a moment."""
        recorder = audio.Recorder()
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        if hearing is not None:
            recorder.level.connect(lambda level: hearing(recorder, level),
                                   Qt.ConnectionType.DirectConnection)
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
        return recorder, results

    def test_what_arrives_while_held_is_dropped_and_the_rest_kept(self):
        chunk = audio.CHUNK_FRAMES / audio.RATE
        data = tone(2.0)
        total = -(-len(data) // audio.CHUNK_BYTES)   # the last one is a short one
        proc = GatedProcess(data, gate_after=12)
        heard = []

        def hearing(recorder, level):
            heard.append(level)
            if len(heard) == 8:
                recorder.pause()

        recorder, results = self.recorder_on(proc, hearing)
        # Chunks 9 to 12 arrive held and go; the read of the 13th waits on
        # the gate, which opens once the recording is taken up again.
        deadline = time.monotonic() + 5
        while proc._reads < 13 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(recorder.paused)
        recorder.pause(False)
        proc.gate.set()
        recorder._thread.join(timeout=5)
        recorder.stop()
        settle(recorder)
        self.addCleanup(os.unlink, results[0][0])
        duration = results[0][1]
        self.assertAlmostEqual(duration, (total - 4) * chunk, delta=chunk)
        # Nothing was said about the chunks that went: the ribbon holds still.
        self.assertEqual(len(heard), total - 4)

    def test_a_sink_hears_what_is_kept_and_not_what_is_dropped(self):
        """The live transcriber listens on the pump's own thread, chunk by
        chunk, and hears exactly what the recording keeps."""
        data = tone(2.0)
        total = -(-len(data) // audio.CHUNK_BYTES)
        proc = GatedProcess(data, gate_after=12)
        heard, sunk = [], []

        def hearing(recorder, level):
            heard.append(level)
            if len(heard) == 8:
                recorder.pause()

        recorder = audio.Recorder()
        recorder.chunk_sink = sunk.append
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.level.connect(lambda level: hearing(recorder, level),
                               Qt.ConnectionType.DirectConnection)
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
        deadline = time.monotonic() + 5
        while proc._reads < 13 and time.monotonic() < deadline:
            time.sleep(0.01)
        recorder.pause(False)
        proc.gate.set()
        recorder._thread.join(timeout=5)
        recorder.stop()
        settle(recorder)
        self.addCleanup(os.unlink, results[0][0])
        self.assertEqual(len(sunk), total - 4)
        self.assertEqual(b"".join(sunk), data[:8 * audio.CHUNK_BYTES]
                         + data[12 * audio.CHUNK_BYTES:])

    def test_a_new_start_takes_sound_in(self):
        recorder = audio.Recorder()
        recorder.pause()
        self.assertTrue(recorder.paused)
        proc = FakeProcess(tone(0.5))
        recorder, _ = self.recorder_on(proc)
        self.assertFalse(recorder.paused)


class FinishingOffTheInterfaceThread(DikteTest):
    """What a stop does on the thread it was called from.

    That thread is the one the interface is drawn on, and a stop used to do
    all of its work there - waiting for the recorder to be collected,
    joining the pump, copying the buffer, writing the WAV - which stood the
    interface still for as long as ffmpeg took to leave. The asking is all
    that stays on the calling thread now; the rest is a short-lived
    finisher thread's, and `stopped` is emitted from there, queued to
    whoever connected exactly as the pump's `level` and `failed` already
    are.
    """

    def recorder_with(self, proc):
        """A recorder that has pumped `proc` dry and is waiting to be stopped."""
        recorder = audio.Recorder()
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
        recorder._thread.join(timeout=5)
        return recorder

    def test_stop_comes_back_while_the_recorder_is_still_leaving(self):
        proc = SlowToLeaveProcess(tone(1.0))
        recorder = self.recorder_with(proc)
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.stop()
        # Already back, with the recorder asked but not yet gone: nothing
        # has been announced, and the finishing is still going on elsewhere.
        # A stop that did its own waiting cannot show this - it would still
        # be inside wait() here, and this line would not be reached.
        self.assertTrue(proc.signals or proc.terminated,
                        "the recorder was not asked to stop before stop() "
                        "came back")
        self.assertEqual(results, [])
        self.assertTrue(recorder._finisher.is_alive())
        proc.released.set()
        settle(recorder)
        self.assertEqual(len(results), 1)
        path, duration, _ = results[0]
        self.addCleanup(os.unlink, path)
        self.assertAlmostEqual(duration, 1.0, places=2)

    def test_the_recording_is_whole_before_anyone_is_told_it_exists(self):
        """The slot is connected to run where the signal is raised - on the
        finisher, at the moment of saying - so what it sees is what any
        listener finds when the news arrives, and the news must not beat
        the file it is about."""
        proc = FakeProcess(tone(1.0))
        recorder = self.recorder_with(proc)
        seen = []

        def check(path, duration, rms):
            with contextlib.closing(wave.open(path, "rb")) as wav:
                seen.append((wav.getnframes(), wav.getframerate()))

        recorder.stopped.connect(check, Qt.ConnectionType.DirectConnection)
        recorder.stop()
        settle(recorder)
        self.assertEqual(seen, [(audio.RATE, audio.RATE)])

    def test_a_second_stop_changes_nothing_about_the_first(self):
        proc = SlowToLeaveProcess(tone(1.0))
        recorder = self.recorder_with(proc)
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.stop()
        recorder.stop()
        proc.released.set()
        settle(recorder)
        self.assertEqual(len(results), 1)
        self.addCleanup(os.unlink, results[0][0])
        asks = len(proc.signals) + int(proc.terminated)
        self.assertEqual(asks, 1)

    def test_stopping_an_idle_recorder_says_and_does_nothing(self):
        recorder = audio.Recorder()
        results, failures = [], []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.failed.connect(failures.append)
        recorder.stop()
        settle(recorder)
        self.assertEqual(results, [])
        self.assertEqual(failures, [])
        self.assertIsNone(recorder._finisher)

    def test_the_recorder_can_be_used_again_once_a_stop_has_finished(self):
        made = iter([FakeProcess(tone(1.0)), FakeProcess(silence(0.5))])
        recorder = audio.Recorder()
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen",
                               side_effect=lambda *a, **k: next(made)):
            for _ in range(2):
                recorder.start()
                recorder._thread.join(timeout=5)
                recorder.stop()
                settle(recorder)
        self.assertFalse(recorder.active)
        self.assertEqual(len(results), 2)
        for path, _, _ in results:
            self.addCleanup(os.unlink, path)
        self.assertAlmostEqual(results[0][1], 1.0, places=2)
        self.assertAlmostEqual(results[1][1], 0.5, places=2)
        with contextlib.closing(wave.open(results[1][0], "rb")) as wav:
            self.assertEqual(wav.getnframes(), audio.RATE // 2)

    def test_a_recording_cannot_start_while_the_last_is_being_finished(self):
        """The finisher has yet to take what the buffer holds, and a capture
        started now would have its copy walk off with the new recording's
        opening. A start waits, as it always had to, for the stop to be done
        with."""
        proc = SlowToLeaveProcess(tone(1.0))
        recorder = self.recorder_with(proc)
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.stop()
        with mock.patch.object(subprocess, "Popen") as popen:
            recorder.start()
        popen.assert_not_called()
        self.assertFalse(recorder.active)
        proc.released.set()
        settle(recorder)
        self.assertEqual(len(results), 1)
        self.addCleanup(os.unlink, results[0][0])

    def test_a_quit_waits_out_a_finisher_still_holding_the_recording(self):
        """The one caller that cannot hear the `stopped` a finisher queues
        is quit: the event loop it would arrive through is on its way out,
        so what a quit waits for instead is the file, which is the whole
        point of the recording anyway."""
        proc = SlowToLeaveProcess(tone(1.0))
        recorder = self.recorder_with(proc)
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.stop()
        self.assertTrue(recorder._finisher.is_alive())
        proc.released.set()
        recorder.wait_finished(timeout=5)
        self.assertFalse(recorder._finisher.is_alive())
        _app.processEvents()
        self.assertEqual(len(results), 1)
        self.addCleanup(os.unlink, results[0][0])
        self.assertTrue(os.path.exists(results[0][0]))

    def test_waiting_on_a_recorder_with_nothing_finishing_returns(self):
        recorder = audio.Recorder()
        recorder.wait_finished(timeout=0.1)
        self.assertIsNone(recorder._finisher)


class WhenTheWavCannotBeSaved(DikteTest):
    """What a stop's finishing does when the save itself fails.

    The finishing runs on a daemon thread nobody catches for, so an OSError
    out of the WAV write used to kill it between the buffer copy and the
    announcement: neither `stopped` nor `failed` was ever emitted, and the
    app stayed BUSY for good - a start needs IDLE and a cancel needs a
    recording, and neither was reachable again. The save failing is said
    through the failure door instead, which is the one that returns the
    machine to IDLE.
    """

    def pumped(self, proc):
        """A recorder that has pumped `proc` dry and is waiting to be stopped."""
        recorder = audio.Recorder()
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
        recorder._thread.join(timeout=5)
        return recorder

    def test_a_failed_save_is_said_as_a_failure_and_not_as_a_stop(self):
        recorder = self.pumped(FakeProcess(tone(1.0)))
        results, failures = [], []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.failed.connect(failures.append)
        with mock.patch.object(audio, "write_wav",
                               side_effect=OSError("disk full")):
            recorder.stop()
            settle(recorder)
        self.assertEqual(results, [])
        self.assertEqual(len(failures), 1)
        self.assertIn("Could not save the recording", failures[0])
        self.assertIn("disk full", failures[0])

    def test_the_recorder_works_again_once_the_disk_has_room(self):
        made = iter([FakeProcess(tone(1.0)), FakeProcess(tone(0.5))])
        recorder = audio.Recorder()
        results, failures = [], []
        recorder.stopped.connect(lambda *args: results.append(args))
        recorder.failed.connect(failures.append)
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen",
                               side_effect=lambda *a, **k: next(made)):
            recorder.start()
            recorder._thread.join(timeout=5)
            with mock.patch.object(audio, "write_wav",
                                   side_effect=OSError("disk full")):
                recorder.stop()
                settle(recorder)
            self.assertEqual(results, [])
            recorder.start()
            recorder._thread.join(timeout=5)
            recorder.stop()
            settle(recorder)
        self.assertEqual(len(failures), 1)
        self.assertIn("Could not save the recording", failures[0])
        self.assertEqual(len(results), 1)
        path, duration, _ = results[0]
        self.addCleanup(os.unlink, path)
        self.assertAlmostEqual(duration, 0.5, places=2)
        self.assertTrue(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()


class OpenAlDeviceList(DikteTest):
    """Parsing what ffmpeg says its OpenAL capture devices are."""

    def setUp(self):
        super().setUp()
        for cache in ("_dshow_sources", "_openal_sources", "_openal_present"):
            self.patch_attr(audio, cache, None)

    def listing(self, text=OPENAL_LISTING):
        self.patch_attr(audio.subprocess, "run",
                        lambda *a, **k: FakeCompleted(stdout="", stderr=text,
                                                      returncode=1))

    def test_the_devices_are_listed_and_the_heading_is_not(self):
        self.listing()
        with only_these_tools("ffmpeg"):
            found = audio._list_sources_openal(refresh=True)
        self.assertEqual([name for name, _ in found],
                         ["OpenAL Soft on Mikrofon Dizisi (Intel® Smart Sound)",
                          "OpenAL Soft on Kulaklık (AirPods Pro)"])

    def test_the_label_drops_the_prefix_every_one_of_them_carries(self):
        self.listing()
        with only_these_tools("ffmpeg"):
            found = audio._list_sources_openal(refresh=True)
        self.assertEqual([label for _, label in found],
                         ["Mikrofon Dizisi (Intel® Smart Sound)",
                          "Kulaklık (AirPods Pro)"])

    def test_nothing_listed_at_all(self):
        self.listing("List of OpenAL capture devices on this system:\n")
        with only_these_tools("ffmpeg"):
            self.assertEqual(audio._list_sources_openal(refresh=True), [])


@windows_only
class WindowsCaptureDevice(DikteTest):
    """Which of ffmpeg's two capture devices reads the microphone.

    OpenAL opens one in about a third of the time DirectShow takes and hands
    the samples over in smaller pieces, both of which are the difference
    between a dictation that catches the first word and one that does not.
    """

    def setUp(self):
        super().setUp()
        for cache in ("_dshow_sources", "_openal_sources", "_openal_present"):
            self.patch_attr(audio, cache, None)

    def openal(self, present):
        self.patch_attr(audio, "_has_openal", lambda refresh=False: present)

    def test_openal_is_preferred(self):
        self.openal(True)
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command()
        self.assertIn("openal", cmd)
        self.assertNotIn("dshow", cmd)

    def test_it_needs_no_device_named_to_open_the_default_one(self):
        """DirectShow has no default, and finding out what to use instead
        costs a second that a key press cannot wait for."""
        self.openal(True)
        asked = []
        self.patch_attr(audio, "_list_sources_windows",
                        lambda refresh=False: asked.append(1) or [])
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command()
        self.assertEqual(cmd[cmd.index("-i") + 1], "")
        self.assertEqual(asked, [])

    def test_a_chosen_microphone_is_the_one_opened(self):
        self.openal(True)
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command("OpenAL Soft on Kulaklık (AirPods Pro)")
        self.assertEqual(cmd[cmd.index("-i") + 1],
                         "OpenAL Soft on Kulaklık (AirPods Pro)")

    def test_directshow_is_the_fallback_for_a_build_without_it(self):
        self.openal(False)
        self.patch_attr(audio, "_list_sources_dshow",
                        lambda refresh=False: [("@device_cm_{a}", "Mikrofon")])
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command()
        self.assertIn("dshow", cmd)
        self.assertIn("audio=@device_cm_{a}", cmd)

    def test_the_fallback_asks_for_a_buffer_it_can_keep_up_with(self):
        """Left at the driver's default, DirectShow hands over half a second
        at a time and the waveform stands still and jumps."""
        self.openal(False)
        self.patch_attr(audio, "_list_sources_dshow",
                        lambda refresh=False: [("@device_cm_{a}", "Mikrofon")])
        with only_these_tools("ffmpeg"):
            cmd = audio.recording_command()
        self.assertIn("-audio_buffer_size", cmd)

    def test_the_settings_list_follows_whichever_one_is_used(self):
        self.patch_attr(audio, "_list_sources_openal",
                        lambda refresh=False: [("openal-one", "One")])
        self.patch_attr(audio, "_list_sources_dshow",
                        lambda refresh=False: [("dshow-one", "One")])
        self.openal(True)
        self.assertEqual(audio.list_sources(), [("openal-one", "One")])
        self.openal(False)
        self.assertEqual(audio.list_sources(), [("dshow-one", "One")])


class Interleave(unittest.TestCase):
    """Which stream ends up in which channel, which is the whole point of the
    stereo file: left is you, right is everyone else, and no guessing after."""

    def test_the_microphone_is_the_left_channel_and_the_speakers_the_right(self):
        mine = pcm([1000, 2000])
        theirs = pcm([-1000, -2000])
        samples = array.array("h")
        samples.frombytes(audio._interleave(mine, theirs))
        self.assertEqual(list(samples), [1000, -1000, 2000, -2000])

    def test_the_length_is_one_stereo_frame_per_mono_frame(self):
        out = audio._interleave(pcm([1] * 10), pcm([2] * 10))
        self.assertEqual(len(out), 10 * audio.SAMPLE_WIDTH * 2)



class PairingUp(DikteTest):
    """What comes out of the two buffers, decided without the threads.

    Driven straight because the threads are the wrong place to pin this: with
    nothing rate-limiting them, whichever wins a turn runs arbitrarily far
    ahead, and the rule under test is about what happens when it does.
    """

    def capture(self):
        made = audio._LoopbackCapture.__new__(audio._LoopbackCapture)
        made._buffers = [bytearray(), bytearray()]
        made._out = bytearray()
        made._lock = threading.Lock()
        made._arrived = threading.Condition(made._lock)
        made._factories = None
        return made

    def fill(self, cap, mine=0, theirs=0):
        cap._buffers[0] += pcm([1000] * mine)
        cap._buffers[1] += pcm([-1000] * theirs)

    def written(self, cap):
        samples = array.array("h")
        samples.frombytes(bytes(cap._out))
        return samples[0::2], samples[1::2]

    def test_what_both_have_is_paired(self):
        cap = self.capture()
        self.fill(cap, mine=100, theirs=100)
        cap._pair_up()
        left, right = self.written(cap)
        self.assertEqual(len(left), 100)
        self.assertTrue(all(s < 0 for s in right))

    def test_a_speaker_a_moment_behind_is_waited_for(self):
        """Some lead is only the two threads taking their turns, and calling
        that silence throws away frames that were about to land."""
        cap = self.capture()
        self.fill(cap, mine=100, theirs=0)
        cap._pair_up()
        self.assertEqual(cap._out, b"")

    def test_a_speaker_that_is_not_coming_is_called_silence(self):
        """Past the allowance it is not late, it is quiet, and the microphone
        cannot wait for it or the meeting stops being recorded."""
        cap = self.capture()
        ahead = audio.MAX_DRIFT_FRAMES + 100
        self.fill(cap, mine=ahead, theirs=0)
        cap._pair_up()
        left, right = self.written(cap)
        self.assertEqual(len(left), 100)
        self.assertEqual(set(right), {0})

    def test_the_speaker_backlog_is_bounded(self):
        cap = self.capture()
        self.fill(cap, mine=0, theirs=audio.RATE * 60)
        cap._pair_up()
        self.assertLessEqual(cap.backlog_frames(), audio.MAX_DRIFT_FRAMES)


@windows_only
class LoopbackCapture(DikteTest):
    """The microphone and the speaker output, shaped like the ffmpeg process
    the meeting recorder drives on the other platform.

    Everything the recorder does with what comes out of that process, the WAV
    writing, the level meter, the duration cap, is already tested against the
    process. What is new is only the thing standing in for it.
    """

    class FakeStream:
        """One WASAPI stream: hands over whatever it has been given."""

        def __init__(self, blocks):
            self.blocks = list(blocks)
            self.closed = False

        def record(self, numframes=None):
            import numpy
            if self.blocks:
                return self.blocks.pop(0)
            return numpy.zeros((0, 1), dtype="float32")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.closed = True
            return False

    class FailingStream(FakeStream):
        def record(self, numframes=None):
            raise OSError("the speaker device disappeared")

    def tone(self, value, frames):
        import numpy
        return numpy.full((frames, 1), value, dtype="float32")

    def capture(self, mine, theirs):
        made = audio._LoopbackCapture(self.FakeStream(mine),
                                      self.FakeStream(theirs))
        self.addCleanup(made.kill)
        return made

    def test_silence_from_the_speakers_does_not_stop_the_recording(self):
        """A loopback stream hands over nothing at all while nothing is being
        played, rather than handing over silence. Waiting for it to catch up
        would drop the microphone for every quiet stretch of the meeting,
        which is most of a meeting somebody is talking through.
        """
        ahead = audio.MAX_DRIFT_FRAMES + 400
        cap = self.capture([self.tone(0.5, ahead)], [])
        data = cap.stdout.read(400 * audio.SAMPLE_WIDTH * 2)
        cap.kill()
        self.assertEqual(len(data), 400 * audio.SAMPLE_WIDTH * 2)
        samples = array.array("h")
        samples.frombytes(data)
        self.assertTrue(all(s > 0 for s in samples[0::2]))    # the microphone
        self.assertEqual(set(samples[1::2]), {0})             # silence, not a gap

    def test_the_microphone_is_what_the_length_is_measured_by(self):
        """An hour of meeting is an hour of microphone. What the speakers did
        or did not play through it cannot make the file shorter."""
        ahead = audio.MAX_DRIFT_FRAMES + 300
        cap = self.capture([self.tone(0.5, ahead)], [self.tone(-0.25, 100)])
        data = cap.stdout.read(300 * audio.SAMPLE_WIDTH * 2)
        cap.kill()
        self.assertEqual(len(data), 300 * audio.SAMPLE_WIDTH * 2)

    def test_a_speaker_only_a_moment_behind_is_waited_for(self):
        """Some lead is only the two threads taking their turns. Calling that
        silence would throw away speaker frames that were about to land."""
        cap = self.capture([self.tone(0.5, 200)], [self.tone(-0.25, 200)])
        data = cap.stdout.read(200 * audio.SAMPLE_WIDTH * 2)
        cap.kill()
        samples = array.array("h")
        samples.frombytes(data)
        self.assertTrue(all(s < 0 for s in samples[1::2]))

    def test_a_speaker_backlog_is_not_allowed_to_grow_without_end(self):
        """The two are clocked separately, so over an hour one of them ends up
        with frames the other will never have a partner for."""
        cap = self.capture([self.tone(0.5, 10)], [self.tone(0.0, audio.RATE * 60)])
        cap.stdout.read(10 * audio.SAMPLE_WIDTH * 2)
        self.assertLessEqual(cap.backlog_frames(), audio.MAX_DRIFT_FRAMES)
        cap.kill()

    def test_reading_past_the_end_says_the_recording_is_over(self):
        cap = self.capture([self.tone(0.5, 2)], [self.tone(0.5, 2)])
        cap.stdout.read(2 * audio.SAMPLE_WIDTH * 2)
        cap.kill()
        self.assertEqual(cap.stdout.read(1024), b"")

    def test_it_answers_the_questions_a_process_is_asked(self):
        cap = self.capture([], [])
        self.assertIsNone(cap.poll())
        cap.terminate()
        self.assertEqual(cap.wait(timeout=5), 0)
        self.assertIsNotNone(cap.poll())

    def test_losing_the_speaker_channel_ends_the_capture_as_a_failure(self):
        """Continuing with a zero-filled right channel fabricates a healthy
        meeting after the output device has disappeared. The recorder must
        see an unexpected end and warn while the meeting is still in progress.
        """
        cap = audio._LoopbackCapture(self.FakeStream([]), self.FailingStream([]))
        self.addCleanup(cap.kill)
        deadline = time.time() + 2
        while cap.poll() is None and time.time() < deadline:
            time.sleep(.01)
        self.assertEqual(cap.poll(), 1)
        self.assertIn("speaker device disappeared", cap.error)
        self.assertEqual(cap.stdout.read(1024), b"")


@windows_only
class RecoveringLoopback(DikteTest):
    class Stream:
        def __init__(self, value, fail_after=None, empty=False, gate=None):
            self.value = value
            self.fail_after = fail_after
            self.empty = empty
            self.gate = gate
            self.reads = 0
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.closed = True

        def record(self, numframes=None):
            import numpy
            self.reads += 1
            if self.gate is not None:
                self.gate.wait(2)
            else:
                time.sleep(0.02)
            if self.fail_after is not None and self.reads > self.fail_after:
                raise OSError("device invalidated")
            return numpy.full((0 if self.empty else 320, 1),
                              self.value, dtype="float32")

    def setUp(self):
        super().setUp()
        self.patch_attr(audio, "CAPTURE_RETRY_SECONDS", 0.03)
        self.patch_attr(audio, "CAPTURE_STALL_SECONDS", 0.15)
        self.enterContext(mock.patch.object(audio, "CAPTURE_STARTUP_SECONDS",
                                            0.15, create=True))
        self.patch_attr(audio, "CAPTURE_RECOVERY_SECONDS", 0.7)
        self.patch_attr(audio, "CAPTURE_DEVICE_CHECK_SECONDS", 0.04)
        self.enterContext(mock.patch("sys.stderr", new=io.StringIO()))

    def until(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(predicate(), "capture did not reach the expected state")

    def capture(self, factories, checks=None, chosen=(False, False)):
        cap = audio._LoopbackCapture(None, None, factories=factories,
                                     device_checks=checks, chosen=chosen)
        self.addCleanup(cap.wait, 1)
        self.addCleanup(cap.terminate)
        return cap

    def finish(self, cap):
        cap.terminate()
        cap.wait(timeout=1)
        data = bytearray()
        while True:
            block = cap.stdout.read(4096)
            if not block:
                break
            data += block
        samples = array.array("h")
        samples.frombytes(data)
        return samples[0::2], samples[1::2]

    def test_either_channel_reconnects_and_keeps_the_other_on_wall_time(self):
        for broken in (0, 1):
            with self.subTest(channel=broken):
                self.patch_attr(audio, "CAPTURE_RETRY_SECONDS", 0.3)
                streams = [self.Stream(0.5), self.Stream(-0.5)]
                streams[broken] = self.Stream(0.5 if broken == 0 else -0.5,
                                               fail_after=3)
                healed = self.Stream(0.5 if broken == 0 else -0.5)
                factories = [mock.Mock(return_value=(stream, str(i)))
                             for i, stream in enumerate(streams)]
                factories[broken].side_effect = [(streams[broken], str(broken)),
                                                  (healed, str(broken))]
                cap = self.capture(tuple(factories))
                events = []
                cap.status_callback = lambda *event: events.append(event)
                self.until(lambda: cap.capture_issues and
                           cap.capture_issues[0]["end"] is not None)
                time.sleep(0.2)
                left, right = self.finish(cap)
                self.assertEqual(cap.poll(), 0)
                issue = cap.capture_issues[0]
                self.assertEqual(issue["channel"], "microphone" if broken == 0 else "system")
                self.assertIn("device invalidated", issue["reason"])
                self.assertGreater(issue["end"] - issue["start"], 0.25)
                self.assertAlmostEqual(len(left) / audio.RATE,
                                       time.monotonic() - cap._started, delta=0.08)
                a = int((issue["start"] + 0.10) * audio.RATE)
                b = int((issue["end"] - 0.10) * audio.RATE)
                healthy, missing = ((right, left) if broken == 0 else (left, right))
                self.assertTrue(any(healthy[a:b]), "healthy channel vanished in the gap")
                self.assertFalse(any(missing[a:b]), "missing samples were replayed into the gap")
                self.assertTrue(any(missing[-1600:]), "reopened channel never reached the WAV")
                self.assertEqual([e[0] for e in events], ["recovering", "recording"])
                self.assertEqual(factories[broken].call_count, 2)

    def test_idle_loopback_is_valid_while_empty_microphone_is_reopened(self):
        healthy_mic = self.Stream(0.5)
        mic = mock.Mock(side_effect=[(self.Stream(0, empty=True), "mic"),
                                     (healthy_mic, "mic")])
        speaker = mock.Mock(return_value=(self.Stream(0, empty=True), "speaker"))
        cap = self.capture((mic, speaker))
        self.until(lambda: cap.capture_issues and cap.capture_issues[0]["end"] is not None)
        self.finish(cap)
        self.assertEqual(mic.call_count, 2)
        self.assertEqual(speaker.call_count, 1)
        self.assertEqual([x["channel"] for x in cap.capture_issues], ["microphone"])
        self.assertEqual(cap.poll(), 0)

    def test_zero_filled_microphone_frames_are_still_a_live_stream(self):
        cap = self.capture((lambda: (self.Stream(0), "mic"),
                            lambda: (self.Stream(0, empty=True), "speaker")))
        time.sleep(0.3)
        self.finish(cap)
        self.assertEqual(cap.capture_issues, [])
        self.assertEqual(cap.poll(), 0)

    def test_slow_device_open_is_not_reported_as_a_disconnect(self):
        import numpy  # Load before measuring device-open latency.
        self.patch_attr(audio, "CAPTURE_STARTUP_SECONDS", 0.55)

        class SlowOpen(self.Stream):
            def __enter__(self):
                time.sleep(0.3)
                return super().__enter__()

        cap = self.capture((lambda: (SlowOpen(0.5), "mic"),
                            lambda: (SlowOpen(0, empty=True), "speaker")))
        time.sleep(0.65)
        left, _ = self.finish(cap)
        self.assertEqual(cap.capture_issues, [])
        self.assertTrue(any(left), "opened microphone delivered no audio")
        self.assertEqual(cap.poll(), 0)

    def test_samples_returned_late_are_not_replayed_over_an_already_written_gap(self):
        class LateStream(self.Stream):
            def record(self, numframes=None):
                import numpy
                if not self.reads:
                    self.reads += 1
                    time.sleep(0.3)
                    return numpy.concatenate((numpy.full((1600, 1), 0.5, dtype="float32"),
                                              numpy.full((3200, 1), -0.5, dtype="float32")))
                return super().record(numframes=numframes)

        cap = self.capture((lambda: (LateStream(-0.5), "mic"),
                            lambda: (self.Stream(0.5), "system")))
        self.until(lambda: cap.capture_issues and cap.capture_issues[0]["end"] is not None)
        time.sleep(0.15)
        left, _ = self.finish(cap)
        self.assertTrue(any(value < 0 for value in left))
        self.assertFalse(any(value > 0 for value in left),
                         "the old first 100 ms was shifted forward into the saved timeline")

    def test_permanent_failure_is_bounded_and_retains_reason(self):
        failed = mock.Mock(side_effect=OSError("endpoint unavailable"))
        cap = self.capture((lambda: (self.Stream(0.5), "mic"), failed))
        events = []
        cap.status_callback = lambda *event: events.append(event)
        self.until(lambda: cap.poll() == 1)
        left, _ = self.finish(cap)
        self.assertLessEqual(failed.call_count, audio.CAPTURE_MAX_ATTEMPTS)
        self.assertIn("endpoint unavailable", cap.error)
        self.assertTrue(any(left))
        self.assertEqual([e[0] for e in events], ["recovering", "failed"])
        self.assertIsNotNone(cap.capture_issues[0]["end"])

    def test_blocked_read_is_bounded_without_spawning_abandoned_readers(self):
        self.patch_attr(audio, "CAPTURE_RECOVERY_SECONDS", 0.35)
        released = threading.Event()
        self.addCleanup(released.set)
        mic = mock.Mock(return_value=(self.Stream(0.5, gate=released), "mic"))
        cap = self.capture((mic, lambda: (self.Stream(-0.5), "speaker")))
        self.until(lambda: cap.poll() == 1)
        self.assertEqual(mic.call_count, 1)
        frames = cap._clock_frames
        released.set()
        _, right = self.finish(cap)
        self.assertTrue(any(right))
        self.assertEqual(cap._clock_frames, frames)
        self.assertIn("microphone", cap.capture_issues[0]["channel"])

    def test_stop_interrupts_retry_and_cannot_reopen_afterwards(self):
        self.patch_attr(audio, "CAPTURE_RETRY_SECONDS", 2)
        failed = mock.Mock(side_effect=OSError("gone"))
        cap = self.capture((failed, lambda: (self.Stream(-0.5), "speaker")))
        self.until(lambda: bool(cap.capture_issues))
        started = time.monotonic()
        self.finish(cap)
        self.assertLess(time.monotonic() - started, 0.3)
        self.assertEqual(failed.call_count, 1)
        self.assertFalse(any(thread.is_alive() for thread in cap._threads))

    def test_both_sources_must_recover_before_recording_status_returns(self):
        mic = mock.Mock(side_effect=[(self.Stream(0.5, fail_after=0), "mic"),
                                     OSError("still resetting"),
                                     (self.Stream(0.5), "mic")])
        system = mock.Mock(side_effect=[(self.Stream(0, fail_after=0), "system"),
                                        (self.Stream(0, empty=True), "system")])
        cap = self.capture((mic, system))
        events = []
        cap.status_callback = lambda *event: events.append(event)
        self.until(lambda: len(cap.capture_issues) == 2 and
                   all(issue["end"] is not None for issue in cap.capture_issues))
        self.finish(cap)
        self.assertEqual([e[0] for e in events],
                         ["recovering", "recovering", "recording"])

    def test_successful_silent_loopback_resets_the_retry_budget(self):
        self.patch_attr(audio, "CAPTURE_MAX_ATTEMPTS", 2)
        system = mock.Mock(side_effect=[
            (self.Stream(0, empty=True, fail_after=1), "system"),
            (self.Stream(0, empty=True, fail_after=1), "system"),
            (self.Stream(0, empty=True, fail_after=1), "system"),
            (self.Stream(0, empty=True), "system")])
        cap = self.capture((lambda: (self.Stream(0.5), "mic"), system))
        self.until(lambda: len(cap.capture_issues) == 3 and
                   cap.capture_issues[-1]["end"] is not None)
        self.finish(cap)
        self.assertEqual(cap.poll(), 0)
        self.assertEqual(system.call_count, 4)

    def test_a_healed_issue_cannot_be_failed_by_an_old_watchdog_snapshot(self):
        cap = self.capture((lambda: (self.Stream(0.5), "mic"),
                            lambda: (self.Stream(-0.5), "system")))
        cap._begin_issue(1, "temporary")
        with cap._lock:
            old_issue = cap._open_issues[1]
        cap._recovered(1)
        cap._fail(1, "temporary", issue=old_issue)
        self.assertIsNone(cap.poll())
        self.finish(cap)

    def test_a_fast_source_keeps_queued_frames_ordered_when_drift_is_trimmed(self):
        class FastStream(self.Stream):
            def record(self, numframes=None):
                import numpy
                self.reads += 1
                if self.reads > 20:
                    cap._stop.set()
                return numpy.full((320, 1), 0.5, dtype="float32")

        stream = FastStream(0.5)
        with mock.patch.object(threading.Thread, "start"), \
                mock.patch.object(audio.time, "monotonic", return_value=0.0):
            cap = audio._LoopbackCapture(None, None, factories=(
                lambda: (stream, "mic"), lambda: (self.Stream(0), "system")))
        with mock.patch.object(audio.time, "monotonic", return_value=0.1):
            cap._drain_recovering(0)
        segments = list(cap._segments[0])
        self.assertGreater(len(segments), 1)
        for (start, block), (following, _) in zip(segments, segments[1:]):
            self.assertGreaterEqual(following, start + len(block) // audio.SAMPLE_WIDTH)
        self.assertLessEqual(cap.backlog_frames(),
                             audio.MAX_DRIFT_FRAMES + audio.CHUNK_FRAMES * 3)

    def test_a_long_clock_jump_ends_without_allocating_the_missing_hour(self):
        cap = self.capture((lambda: (self.Stream(0.5), "mic"),
                            lambda: (self.Stream(-0.5), "system")))
        with cap._lock:
            cap._last_clock -= 3600
        self.until(lambda: cap.poll() == 1)
        left, _ = self.finish(cap)
        self.assertLess(len(left), audio.RATE)
        self.assertTrue(cap._done.is_set())

    def test_mixer_exception_unblocks_the_reader_and_reports_failure(self):
        cap = self.capture((lambda: (self.Stream(0.5), "mic"),
                            lambda: (self.Stream(-0.5), "system")))
        original = cap._mix_clock
        failed = [False]

        def mixer(now, final):
            if not final and not failed[0]:
                failed[0] = True
                raise ValueError("mixer failed")
            original(now, final)

        cap._mix_clock = mixer
        self.until(lambda: cap._done.is_set())
        self.finish(cap)
        self.assertEqual(cap.poll(), 1)
        self.assertIn("mixer failed", cap.error)

    def test_default_endpoint_change_reopens_only_that_source(self):
        current = ["before"]
        microphone = mock.Mock(side_effect=lambda: (self.Stream(0.5), current[0]))
        system = mock.Mock(side_effect=lambda: (self.Stream(-0.5), "fixed"))
        cap = self.capture((microphone, system), (lambda: current[0], None))
        self.until(lambda: microphone.call_count == 1)
        current[0] = "after"
        self.until(lambda: microphone.call_count == 2 and
                   cap.capture_issues[0]["end"] is not None)
        self.finish(cap)
        self.assertEqual(system.call_count, 1)
        self.assertIn("default audio device changed", cap.capture_issues[0]["reason"])

    def test_a_chosen_devices_channel_says_the_chosen_device_left_or_came_back(self):
        current = ["before"]
        microphone = mock.Mock(side_effect=lambda: (self.Stream(0.5), current[0]))
        cap = self.capture((microphone, lambda: (self.Stream(-0.5), "fixed")),
                           (lambda: current[0], None), chosen=(True, False))
        self.until(lambda: microphone.call_count == 1)
        current[0] = "after"
        self.until(lambda: microphone.call_count == 2 and
                   cap.capture_issues[0]["end"] is not None)
        self.finish(cap)
        self.assertEqual(cap.capture_issues[0]["reason"],
                         t("The chosen audio device left or came back."))

    def stand_in_after_a_failure(self, chosen):
        """The stream on device "first" dies of a raw COM code; the reopen
        lands on another device."""
        class Dying(self.Stream):
            def record(self, numframes=None):
                raise OSError("Error 0x100000001")

        microphone = mock.Mock(side_effect=[(Dying(0.5), "first")] +
                               [(self.Stream(0.5), "second")] * 5)
        cap = self.capture((microphone, lambda: (self.Stream(-0.5), "system")),
                           chosen=(chosen, False))
        self.until(lambda: cap.capture_issues and
                   cap.capture_issues[0]["end"] is not None)
        self.finish(cap)
        return cap.capture_issues[0]["reason"]

    def test_a_chosen_device_replaced_after_a_failure_does_not_blame_a_com_code(self):
        self.assertEqual(self.stand_in_after_a_failure(True),
                         t("The chosen audio device left or came back."))

    def test_a_default_replaced_after_a_failure_does_not_blame_a_com_code(self):
        self.assertEqual(self.stand_in_after_a_failure(False),
                         t("The default audio device changed."))

    def test_a_reopen_on_the_same_device_keeps_the_failures_own_text(self):
        class Dying(self.Stream):
            def record(self, numframes=None):
                raise OSError("Error 0x100000001")

        microphone = mock.Mock(side_effect=[(Dying(0.5), "same")] +
                               [(self.Stream(0.5), "same")] * 5)
        cap = self.capture((microphone, lambda: (self.Stream(-0.5), "system")))
        self.until(lambda: cap.capture_issues and
                   cap.capture_issues[0]["end"] is not None)
        self.finish(cap)
        self.assertEqual(cap.capture_issues[0]["reason"], "Error 0x100000001")

    def test_a_reopen_that_finds_the_device_gone_says_so_in_words(self):
        attempts = []

        def microphone():
            attempts.append(1)
            raise IndexError("no device with id {0.0.1.00000000}.{1b56dee2}")

        cap = self.capture((microphone, lambda: (self.Stream(-0.5), "system")))
        self.until(lambda: cap.poll() == 1)
        self.assertEqual(cap.error, t("{channel} could not reconnect: {error}",
                                      channel=t("Microphone"),
                                      error=t("the device is no longer connected")))
        self.assertEqual(cap.capture_issues[0]["reason"],
                         t("the device is no longer connected"))
        self.assertGreater(len(attempts), 1)

    def test_another_reopen_failure_keeps_its_own_text(self):
        def microphone():
            raise OSError("the endpoint is busy")

        cap = self.capture((microphone, lambda: (self.Stream(-0.5), "system")))
        self.until(lambda: cap.poll() == 1)
        self.assertIn("the endpoint is busy", cap.error)
        self.assertNotIn(t("the device is no longer connected"), cap.error)

    def test_windows_factories_keep_explicit_ids_and_follow_defaults(self):
        def device(device_id):
            made = mock.Mock()
            made.id = device_id
            made.name = "same friendly name"
            return made
        mic, speaker = device("mic-1"), device("speaker-1")
        card = mock.Mock()
        card.default_microphone.return_value = mic
        card.default_speaker.return_value = speaker
        card.get_microphone.side_effect = lambda target, **kw: device(target)
        card.all_microphones.side_effect = lambda **kw: [
            device("selected-mic"), device("selected-speaker")]
        with mock.patch.object(audio, "_meeting_libraries", return_value=card), \
                mock.patch.object(audio, "_wasapi_name", side_effect=lambda x: x), \
                mock.patch.object(audio, "_LoopbackCapture") as capture:
            audio._open_capture_windows("", "")
            options = capture.call_args.kwargs
            card.default_microphone.return_value = device("mic-2")
            card.default_speaker.return_value = device("speaker-2")
            self.assertEqual(options["factories"][0]()[1], "mic-2")
            self.assertEqual(options["factories"][1]()[1], "speaker-2")
            self.assertEqual(options["device_checks"][0](), "mic-2")
            self.assertEqual(options["chosen"], (False, False))
            audio._open_capture_windows("selected-mic", "selected-speaker")
            options = capture.call_args.kwargs
            self.assertEqual(options["chosen"], (True, True))
            self.assertEqual(options["factories"][0]()[1], "selected-mic")
            self.assertEqual(options["factories"][1]()[1], "selected-speaker")
            self.assertEqual(options["device_checks"][0](), "selected-mic")
            self.assertEqual(options["device_checks"][1](), "selected-speaker")

    def chosen_devices(self):
        """A soundcard whose chosen microphone and speaker can be unplugged."""
        def device(device_id):
            made = mock.Mock()
            made.id = device_id
            made.name = "same friendly name"
            return made
        present = {"chosen-mic", "chosen-speaker"}
        card = mock.Mock()
        card.default_microphone.side_effect = lambda: device("default-mic")
        card.default_speaker.side_effect = lambda: device("default-speaker")

        def get_microphone(target, include_loopback=False):
            if target not in present and target not in ("default-speaker",):
                raise IndexError(f"no device with id {target}")
            return device(target)

        card.get_microphone.side_effect = get_microphone

        def listing(include_loopback=False):
            return [device(d) for d in sorted(present)
                    if include_loopback or d == "chosen-mic"]

        card.all_microphones.side_effect = listing
        card.all_speakers.side_effect = lambda: [device("default-speaker")]
        patches = (mock.patch.object(audio, "_meeting_libraries", return_value=card),
                   mock.patch.object(audio, "_wasapi_name", side_effect=lambda x: x),
                   mock.patch.object(audio, "_LoopbackCapture"))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return card, present

    def test_a_chosen_device_that_goes_is_stood_in_for_by_the_default(self):
        card, present = self.chosen_devices()
        audio._open_capture_windows("chosen-mic", "chosen-speaker")
        options = audio._LoopbackCapture.call_args.kwargs
        self.assertEqual(options["factories"][0]()[1], "chosen-mic")
        self.assertEqual(options["factories"][1]()[1], "chosen-speaker")
        present.clear()
        self.assertEqual(options["device_checks"][0](), "default-mic")
        self.assertEqual(options["device_checks"][1](), "default-speaker")
        self.assertEqual(options["factories"][0]()[1], "default-mic")
        self.assertEqual(options["factories"][1]()[1], "default-speaker")

    def test_a_chosen_device_that_comes_back_is_returned_to(self):
        card, present = self.chosen_devices()
        audio._open_capture_windows("chosen-mic", "chosen-speaker")
        options = audio._LoopbackCapture.call_args.kwargs
        present.clear()
        self.assertEqual(options["device_checks"][0](), "default-mic")
        present.update({"chosen-mic", "chosen-speaker"})
        self.assertEqual(options["device_checks"][0](), "chosen-mic")
        self.assertEqual(options["device_checks"][1](), "chosen-speaker")
        self.assertEqual(options["factories"][0]()[1], "chosen-mic")

    def test_with_neither_the_chosen_device_nor_a_default_the_open_fails(self):
        card, present = self.chosen_devices()
        audio._open_capture_windows("chosen-mic", "chosen-speaker")
        options = audio._LoopbackCapture.call_args.kwargs
        present.clear()
        card.default_microphone.side_effect = OSError("no default microphone")
        with self.assertRaises(OSError):
            options["factories"][0]()
        with self.assertRaises(OSError):
            options["device_checks"][0]()

    def test_the_presence_check_never_reads_a_device_name(self):
        card, present = self.chosen_devices()
        audio._open_capture_windows("chosen-mic", "chosen-speaker")
        options = audio._LoopbackCapture.call_args.kwargs

        def unreadable(device_id):
            made = mock.Mock()
            made.id = device_id
            type(made).name = mock.PropertyMock(side_effect=OSError("name unreadable"))
            return made

        card.all_microphones.side_effect = lambda include_loopback=False: [
            unreadable("chosen-mic"), unreadable("chosen-speaker"),
            unreadable("somebody-else")]
        card.get_microphone.side_effect = AssertionError("a lookup by id reads every name")
        self.assertEqual(options["device_checks"][0](), "chosen-mic")
        self.assertEqual(options["device_checks"][1](), "chosen-speaker")

    def test_with_no_device_left_at_all_the_lookup_says_so_in_words(self):
        """soundcard raises a bare COM code, not IndexError, when the machine
        has no endpoint of the kind: that is the "gone" case the words are for."""
        card, present = self.chosen_devices()
        audio._open_capture_windows("chosen-mic", "chosen-speaker")
        options = audio._LoopbackCapture.call_args.kwargs
        present.clear()
        card.default_microphone.side_effect = RuntimeError("Error 0x80070490")
        card.default_speaker.side_effect = RuntimeError("Error 0x80070490")
        card.all_microphones.side_effect = lambda **kw: []
        card.all_speakers.side_effect = lambda: []
        gone = t("the device is no longer connected")
        for call in (options["factories"][0], options["device_checks"][0],
                     options["factories"][1], options["device_checks"][1]):
            with self.assertRaises(OSError) as raised:
                call()
            self.assertEqual(str(raised.exception), gone)

    def test_a_default_lookup_failing_with_devices_listed_keeps_its_own_text(self):
        card, present = self.chosen_devices()
        audio._open_capture_windows("chosen-mic", "chosen-speaker")
        options = audio._LoopbackCapture.call_args.kwargs
        present.clear()
        card.default_microphone.side_effect = RuntimeError("Error 0x88890004")
        card.all_microphones.side_effect = lambda **kw: [mock.Mock(id="other")]
        with self.assertRaises(RuntimeError):
            options["factories"][0]()

    def test_a_meeting_stays_recording_through_its_chosen_device_leaving(self):
        """The whole channel, not the factories: the stand-in opens, the gap
        is marked, and the recording goes on rather than failing."""
        chosen_here = [True]
        microphone = mock.Mock(side_effect=lambda: (
            self.Stream(0.5), "chosen" if chosen_here[0] else "default"))
        cap = self.capture((microphone, lambda: (self.Stream(-0.5), "system")),
                           (lambda: "chosen" if chosen_here[0] else "default", None))
        self.until(lambda: microphone.call_count == 1)
        chosen_here[0] = False
        self.until(lambda: microphone.call_count == 2 and
                   cap.capture_issues[0]["end"] is not None)
        chosen_here[0] = True
        self.until(lambda: microphone.call_count == 3 and
                   cap.capture_issues[-1]["end"] is not None)
        self.finish(cap)
        self.assertEqual(len(cap.capture_issues), 2)
        self.assertEqual(cap.poll(), 0)


class MeetingToWav(DikteTest):
    """The stereo file a meeting lands in.

    Written under a temporary name and moved into place only once it has been
    closed: the length in a WAV header is final when close() writes it, so a
    recording left behind by a crash used to claim one it never had. The file
    is the whole meeting, so it is closed to the rest of the machine like
    everything else in the data directory.
    """

    def capture_patches(self, proc):
        """Whatever this platform's meeting recorder drives, replaced by one
        process that hands over a fixed buffer and then ends."""
        stack = contextlib.ExitStack()
        if sys.platform == "win32":
            stack.enter_context(mock.patch.object(
                audio, "_open_capture_windows", return_value=proc))
        else:
            stack.enter_context(only_these_tools("ffmpeg"))
            stack.enter_context(mock.patch.object(
                subprocess, "Popen", return_value=proc))
        return stack

    def record(self, data, cancel=False):
        recorder = audio.MeetingRecorder()
        stopped, failures = [], []
        recorder.stopped.connect(lambda *args: stopped.append(args))
        recorder.failed.connect(failures.append)
        path = str(self.path("meetings", "meeting.wav"))
        with self.capture_patches(FakeProcess(data)):
            recorder.start(path, "a microphone", "some speakers")
            recorder._thread.join(timeout=5)
            recorder.cancel() if cancel else recorder.stop()
            settle(recorder)
        return recorder, stopped, failures, path

    def test_slow_stop_leaves_qt_free_and_finishes_only_one_run(self):
        proc = SlowToLeaveProcess(stereo(tone(1.0), tone(1.0)))
        recorder = audio.MeetingRecorder()
        stopped = []
        recorder.stopped.connect(lambda *args: stopped.append(args))
        path = str(self.path("meetings", "first.wav"))
        with self.capture_patches(proc):
            self.assertTrue(recorder.start(path, "mic", "speakers"))
            recorder._thread.join(timeout=5)
            began = time.monotonic()
            recorder.stop()
            self.assertLess(time.monotonic() - began, 0.2)
            events = []
            QTimer.singleShot(0, lambda: events.append("Qt ran"))
            _app.processEvents()
            self.assertEqual(events, ["Qt ran"])
            self.assertEqual(stopped, [])
            self.assertFalse(recorder.start(str(self.path("meetings", "second.wav")),
                                            "mic", "speakers"))
            proc.released.set()
            settle(recorder)
        self.assertEqual(len(stopped), 1)
        self.assertEqual(stopped[0][0], path)
        self.assertFalse(os.path.exists(self.path("meetings", "second.wav")))

    def test_a_recording_that_cannot_take_its_name_is_reported_where_it_lies(self):
        """The move onto the real name was the one step nothing guarded: a
        file in use, or a folder gone read-only, raised out of stop(), so
        neither `stopped` nor `failed` was said, the application waited for
        a recording that was never coming, and the whole hour sat in a
        .tmp file nobody was told about."""
        recorder = audio.MeetingRecorder()
        stopped, failures = [], []
        recorder.stopped.connect(lambda *args: stopped.append(args))
        recorder.failed.connect(failures.append)
        path = str(self.path("meetings", "meeting.wav"))
        with self.capture_patches(FakeProcess(stereo(tone(1.0), tone(1.0)))):
            recorder.start(path, "a microphone", "some speakers")
            recorder._thread.join(timeout=5)
            with mock.patch.object(audio.os, "replace",
                                   side_effect=PermissionError("in use")):
                recorder.stop()
                settle(recorder)
        self.assertEqual(stopped, [])
        self.assertEqual(len(failures), 1)
        self.assertIn(path + ".tmp", failures[0])
        self.assertTrue(os.path.exists(path + ".tmp"))

    def test_a_stopped_meeting_leaves_a_wav_and_nothing_else(self):
        _, stopped, failures, path = self.record(stereo(tone(1.0), tone(1.0)))
        self.assertEqual(failures, [])
        self.assertAlmostEqual(stopped[0][1], 1.0, places=2)
        with contextlib.closing(wave.open(path, "rb")) as wav:
            self.assertEqual(wav.getnchannels(), 2)
            self.assertEqual(wav.getnframes(), audio.RATE)
        self.assertEqual([name for name in os.listdir(os.path.dirname(path))],
                         ["meeting.wav"])

    def test_a_silent_microphone_warns_while_the_far_side_keeps_recording(self):
        recorder = audio.MeetingRecorder()
        warnings, stopped, failures = [], [], []
        recorder.warned.connect(warnings.append)
        recorder.stopped.connect(lambda *args: stopped.append(args))
        recorder.failed.connect(failures.append)
        path = str(self.path("meetings", "remote-only.wav"))
        data = stereo(silence(11.0), tone(11.0))
        with self.capture_patches(FakeProcess(data)):
            recorder.start(path, "a microphone", "some speakers")
            recorder._thread.join(timeout=5)
            _app.processEvents()
            self.assertEqual(len(warnings), 1,
                             "the warning waited until the meeting ended")
            recorder.stop()
            settle(recorder)
        self.assertEqual(failures, [])
        self.assertEqual(len(stopped), 1)
        self.assertTrue(os.path.exists(path))
        self.assertIn("still being recorded", warnings[0])

    def test_a_live_microphone_does_not_raise_the_silence_warning(self):
        recorder = audio.MeetingRecorder()
        warnings = []
        recorder.warned.connect(warnings.append)
        path = str(self.path("meetings", "both-sides.wav"))
        with self.capture_patches(FakeProcess(stereo(tone(11.0), tone(11.0)))):
            recorder.start(path, "a microphone", "some speakers")
            recorder._thread.join(timeout=5)
            _app.processEvents()
            recorder.stop()
            settle(recorder)
        self.assertEqual(warnings, [])

    def test_microphone_loss_late_in_a_meeting_uses_the_recent_window(self):
        recorder = audio.MeetingRecorder()
        warnings = []
        recorder.warned.connect(warnings.append)
        path = str(self.path("meetings", "late-mute.wav"))
        mine = tone(30.0) + silence(11.0)
        with self.capture_patches(FakeProcess(stereo(mine, tone(41.0)))):
            recorder.start(path, "mic", "speakers")
            recorder._thread.join(timeout=5)
            _app.processEvents()
            recorder.stop()
            settle(recorder)
        self.assertEqual(len(warnings), 1)

    def test_microphone_warning_rearms_after_healthy_audio(self):
        recorder = audio.MeetingRecorder()
        warnings = []
        recorder.warned.connect(warnings.append)
        path = str(self.path("meetings", "repeated-mute.wav"))
        mine = silence(11.0) + tone(20.0) + silence(11.0)
        with self.capture_patches(FakeProcess(stereo(mine, tone(42.0)))):
            recorder.start(path, "mic", "speakers")
            recorder._thread.join(timeout=5)
            _app.processEvents()
            recorder.stop()
            settle(recorder)
        self.assertEqual(len(warnings), 2)

    @windows_only
    def test_backend_failure_and_gaps_survive_wav_finalization_until_next_start(self):
        with mock.patch.object(audio, "CAPTURE_RETRY_SECONDS", 0.01):
            cap = audio._LoopbackCapture(
                None, None, factories=(
                    lambda: (RecoveringLoopback.Stream(0.5), "mic"),
                    mock.Mock(side_effect=[
                        (RecoveringLoopback.Stream(-0.5, fail_after=15), "system"),
                        *[OSError("WASAPI endpoint invalidated") for _ in range(8)]])))
            self.addCleanup(cap.wait, 1)
            self.addCleanup(cap.terminate)
            recorder = audio.MeetingRecorder()
            events = []
            recorder.capture_status.connect(lambda *event: events.append(event))
            path = str(self.path("meetings", "interrupted.wav"))
            with self.capture_patches(cap):
                self.assertTrue(recorder.start(path, "mic", "system"))
                recorder._thread.join(timeout=3)
                self.assertFalse(recorder._thread.is_alive())
                recorder.stop()
                settle(recorder)
            self.assertTrue(os.path.exists(path))
            self.assertIn("WASAPI endpoint invalidated", recorder.failure_reason)
            self.assertEqual(recorder.capture_issues[0]["channel"], "system")
            self.assertIsNotNone(recorder.capture_issues[0]["end"])
            self.assertEqual([event[0] for event in events], ["recovering", "failed"])
            self.assertIn("WASAPI endpoint invalidated", recorder._error_tail())
            with self.capture_patches(FakeProcess(stereo(tone(1.0), tone(1.0)))):
                self.assertTrue(recorder.start(str(self.path("meetings", "next.wav"))))
                self.assertEqual(recorder.capture_issues, [])
                self.assertEqual(recorder.failure_reason, "")
                recorder._thread.join(timeout=2)
                recorder.stop()
                settle(recorder)

    def test_the_recording_only_lands_once_it_is_closed(self):
        recorder = audio.MeetingRecorder()
        path = str(self.path("meetings", "meeting.wav"))
        with self.capture_patches(FakeProcess(b"")):
            recorder.start(path, "a microphone", "some speakers")
            self.assertFalse(os.path.exists(path),
                             "the meeting was already at its final name")
            self.assertTrue(os.path.exists(path + ".tmp"))
            recorder.cancel()
            settle(recorder)

    def test_a_cancelled_meeting_leaves_nothing_behind(self):
        _, stopped, failures, path = self.record(
            stereo(tone(1.0), tone(1.0)), cancel=True)
        self.assertEqual(stopped, [])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(os.listdir(os.path.dirname(path)), [])

    @linux_only
    def test_the_recording_is_readable_by_nobody_else(self):
        _, stopped, _, path = self.record(stereo(tone(1.0), tone(1.0)))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    @windows_only
    def test_the_recording_is_readable_by_nobody_else_on_windows(self):
        self.enterContext(restricting_for_real())
        _, stopped, _, path = self.record(stereo(tone(1.0), tone(1.0)))
        entries = acl_entries(path)
        self.assertTrue(entries)
        self.assertEqual([e for e in entries if "(I)" in e], [],
                         "an inherited entry can reach past this account")
        self.assertTrue([e for e in entries
                         if getpass.getuser().lower() in e.lower()],
                        "the account that owns the meeting cannot read it")


class ScriptedProcess(FakeProcess):
    """A recorder that does something just before a numbered read of stdout,
    so that a mute lands between two blocks of a buffer otherwise read in a
    moment. Reads count from 1."""

    def __init__(self, data, before):
        super().__init__(data)
        self._data = self.stdout
        self.stdout = self
        self._before = before
        self._reads = 0

    def read(self, count):
        self._reads += 1
        action = self._before.get(self._reads)
        if action:
            action()
        return self._data.read(count)


class MutedMicrophone(DikteTest):
    """While Teams says muted, the left channel of the file says nothing.

    Teams keeps the microphone open when somebody mutes, so the recorder
    writes the silence itself.
    """

    capture_patches = MeetingToWav.capture_patches

    def record(self, data, before_read=None, name="muted.wav"):
        """Record `data`; `before_read` maps a read number to what is done
        with the recorder just before it, and gets the recorder."""
        recorder = audio.MeetingRecorder()
        warnings, levels = [], []
        recorder.warned.connect(warnings.append)
        recorder.levels.connect(lambda mine, theirs: levels.append((mine, theirs)))
        path = str(self.path("meetings", name))
        before = {number: (lambda act=act: act(recorder))
                  for number, act in (before_read or {}).items()}
        with self.capture_patches(ScriptedProcess(data, before)):
            recorder.start(path, "a microphone", "some speakers")
            recorder._thread.join(timeout=5)
            _app.processEvents()
            recorder.stop()
            settle(recorder)
        return recorder, path, warnings, levels

    def channels(self, path):
        with contextlib.closing(wave.open(path, "rb")) as wav:
            samples = array.array("h")
            samples.frombytes(wav.readframes(wav.getnframes()))
        return samples[0::2], samples[1::2]

    def test_a_muted_block_is_written_with_a_silent_left_channel(self):
        block = audio.CHUNK_FRAMES * 16
        source = tone(3.0)
        _, path, _, levels = self.record(
            stereo(source, source),
            {17: lambda r: r.set_mic_muted(True),
             33: lambda r: r.set_mic_muted(False)})
        left, right = self.channels(path)
        original = array.array("h")
        original.frombytes(source)
        self.assertEqual(list(left[block:2 * block]), [0] * block)
        self.assertEqual(right, original)
        self.assertEqual(left[:block], original[:block])
        self.assertEqual(left[2 * block:], original[2 * block:])
        self.assertEqual(levels[16][0], 0.0)
        self.assertGreater(levels[16][1], 0.0)
        self.assertGreater(levels[15][0], 0.0)

    def test_a_mute_longer_than_the_quiet_window_raises_no_warning(self):
        seconds = audio.QUIET_MIC_SECONDS + 2
        _, _, warnings, _ = self.record(
            stereo(tone(seconds), tone(seconds)),
            {1: lambda r: r.set_mic_muted(True)})
        self.assertEqual(warnings, [])

    def test_a_new_recording_starts_unmuted(self):
        recorder, _, _, _ = self.record(
            stereo(tone(0.5), tone(0.5)),
            {1: lambda r: r.set_mic_muted(True)})
        path = str(self.path("meetings", "second.wav"))
        with self.capture_patches(FakeProcess(stereo(tone(0.5), tone(0.5)))):
            recorder.start(path, "a microphone", "some speakers")
            recorder._thread.join(timeout=5)
            recorder.stop()
            settle(recorder)
        left, _ = self.channels(path)
        self.assertTrue(any(left))

    @staticmethod
    def pairs(left, right):
        return stereo(array.array("h", left).tobytes(),
                      array.array("h", right).tobytes())

    def test_silence_left_leaves_the_right_channel_alone(self):
        self.assertEqual(audio._silence_left(self.pairs([1, 2], [3, 4])),
                         self.pairs([0, 0], [3, 4]))


