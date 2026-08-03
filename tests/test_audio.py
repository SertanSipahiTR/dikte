"""Level metering, the WAV writer, and what pactl is asked for.

The device list is where a platform port lands first, so the parsing is pinned
here: a source that is not a monitor is an input, one that is belongs to the
speakers, and neither list may go missing when pactl is absent.
"""

import array
import contextlib
import io
import json
import os
import signal
import subprocess
import unittest
import wave
from unittest import mock

import audio
from tests.support import (
    DikteTest,
    FakeCompleted,
    linux_only,
    only_these_tools,
    pcm,
    silence,
    stereo,
    tone,
    windows_only,
)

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
    """The half of a meeting that is everyone else."""

    def test_the_speaker_side_is_not_on_offer(self):
        self.assertEqual(audio.list_monitors(), [])
        self.assertEqual(audio.default_monitor(), "")

    def test_starting_one_says_what_cannot_be_done_rather_than_what_to_click(self):
        """DirectShow offers no loopback of what the speakers are playing, so
        there is no device a settings tab could list. Sending somebody there
        to pick one is sending them to look for something that is not there."""
        recorder = audio.MeetingRecorder()
        failures = []
        recorder.failed.connect(failures.append)
        recorder.start(str(self.path("meeting.wav")))
        self.assertEqual(len(failures), 1)
        self.assertIn("speakers", failures[0])
        self.assertFalse(recorder.active)

    def test_the_microphone_list_is_still_the_directshow_one(self):
        self.patch_attr(audio, "_list_sources_windows",
                        lambda refresh=False: [("@device_cm_{a}", "Mikrofon")])
        self.assertEqual(audio.list_sources(), [("@device_cm_{a}", "Mikrofon")])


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
        event loop nobody is running here."""
        recorder = audio.Recorder()
        failures = []
        recorder.failed.connect(failures.append)
        proc = FakeProcess(data)
        proc.stderr = io.BytesIO(stderr)
        proc._alive = False
        recorder._proc = proc
        recorder._max_bytes = 10 ** 9
        recorder._stopping = stopping
        recorder._cancelled = cancelled
        recorder._pump()
        return failures

    def test_a_recorder_that_died_on_its_own_says_so(self):
        """parec refused the device, or the sound server went away."""
        failures = self.pump(stderr=b"connection refused\n")
        self.assertEqual(len(failures), 1)
        self.assertIn("connection refused", failures[0])

    def test_a_death_with_nothing_on_stderr_still_names_the_exit_code(self):
        failures = self.pump()
        self.assertIn("exit code", failures[0])

    def test_a_recording_we_ended_ourselves_is_not_a_death(self):
        """Otherwise a stray keypress produces two errors, and the first one
        sends the user looking for a broken sound server."""
        self.assertEqual(self.pump(stopping=True), [])

    def test_a_cancelled_recording_is_not_a_death(self):
        self.assertEqual(self.pump(cancelled=True), [])

    def test_a_recorder_that_captured_something_first_is_not_a_death(self):
        self.assertEqual(self.pump(data=silence(0.5)), [])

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
