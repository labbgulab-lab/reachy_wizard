import threading
import time
import wave

import numpy as np
import pytest
from websockets.exceptions import ConnectionClosedError

from reachy_wizard.performer import REST, Performer, RobotSound, SoundError


def write_wav(path, seconds):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * int(24000 * seconds))
    return path


class FakeRobot:
    def __init__(self):
        self.targets = []

    def set_target(self, head=None, antennas=None, body_yaw=None):
        self.targets.append((time.monotonic(), np.array(head), list(antennas), body_yaw))

    def at_rest(self):
        _, head, antennas, yaw = self.targets[-1]
        return np.allclose(head, np.eye(4)) and np.allclose(antennas, REST[1]) and abs(yaw) < 1e-9


class FakeSound:
    def __init__(self, play_takes=0.0, error=None, lasts=None):
        self.log, self.play_takes, self.error, self.lasts = [], play_takes, error, lasts

    def play(self, path, music=False):
        self.music = music
        time.sleep(self.play_takes)
        if self.error:
            raise self.error
        self.log.append(("play", path.name, time.monotonic()))
        return self.lasts

    def stop(self):
        self.log.append(("stop", None, time.monotonic()))

    def events(self):
        return [(k, v) for k, v, _ in self.log]


class FakeMove:
    """Antennas show how far through the move we are, so tests can read it back."""

    def __init__(self, duration):
        self.duration = duration

    def evaluate(self, t):
        assert 0 <= t < self.duration
        return np.eye(4), np.array([1.0, 1 + t]), 0.2


class FakeCatalog:
    moves = {"long": FakeMove(1.2), "short": FakeMove(0.1), "other": FakeMove(0.4)}

    def get(self, gesture_id):
        return self.moves.get(gesture_id)


@pytest.fixture
def robot():
    return FakeRobot()


def make(robot, sound):
    return Performer(robot, sound, FakeCatalog(), settle=0.1, blend=0.02)


def wait_idle(p, timeout=5):
    end = time.monotonic() + timeout
    while p.now() is not None or p.busy():
        assert time.monotonic() < end, "never finished"
        time.sleep(0.005)


def test_speech_plays_and_ends_at_rest(tmp_path, robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("שלום", write_wav(tmp_path / "a.wav", 0.2), ["short"])
    time.sleep(0.05)
    assert p.now()["text"] == "שלום"
    wait_idle(p)
    assert p.now() is None
    assert sound.events() == [("play", "a.wav")]
    assert robot.at_rest()


def test_a_long_gesture_ends_with_the_speech(tmp_path, robot):
    p = make(robot, FakeSound())
    t0 = time.monotonic()
    p.perform("x", write_wav(tmp_path / "a.wav", 0.4), ["long"])
    wait_idle(p)
    assert time.monotonic() - t0 < 0.4 + 0.1 + 0.25
    furthest = max(a[1] for _, _, a, _ in robot.targets) - 1
    assert 0.4 < furthest <= 0.4 * 1.4 + 0.03


def test_two_gestures_share_the_time(tmp_path, robot):
    p = make(robot, FakeSound())
    p.perform("x", write_wav(tmp_path / "a.wav", 0.6), ["other", "long"])
    wait_idle(p)
    furthest = max(a[1] for _, _, a, _ in robot.targets) - 1
    assert 0.3 < furthest <= 0.3 * 1.4 + 0.03


def test_the_newer_sentence_silences_the_older_one_first(tmp_path, robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("a", write_wav(tmp_path / "a.wav", 2), [])
    time.sleep(0.1)
    p.perform("b", write_wav(tmp_path / "b.wav", 0.1), [])
    wait_idle(p)
    kinds = sound.events()
    a, b = kinds.index(("play", "a.wav")), kinds.index(("play", "b.wav"))
    assert ("stop", None) in kinds[a:b]
    assert kinds.count(("play", "b.wav")) == 1


def test_only_the_last_of_many_quick_presses_is_left_playing(tmp_path, robot):
    sound = FakeSound(play_takes=0.05)
    p = make(robot, sound)
    for n in "abcde":
        p.perform(n, write_wav(tmp_path / f"{n}.wav", 0.1), [])
    wait_idle(p)
    plays = [v for k, v in sound.events() if k == "play"]
    assert plays[-1] == "e.wav" and len(plays) <= 2


def test_stop_is_quick_and_returns_to_rest(tmp_path, robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("x", write_wav(tmp_path / "a.wav", 3), ["long"])
    time.sleep(0.2)
    pressed = time.monotonic()
    p.stop()
    stopped = next(t for k, _, t in sound.log if k == "stop")
    assert stopped - pressed < 0.1
    wait_idle(p, 1)
    assert robot.at_rest()
    late = [a for t, _, a, _ in robot.targets if t > pressed + 0.1 and a[0] > 0.99]
    assert late == []


def test_stop_while_the_sound_is_starting_still_ends_in_silence(tmp_path, robot):
    sound = FakeSound(play_takes=0.2)
    p = make(robot, sound)
    p.perform("x", write_wav(tmp_path / "a.wav", 3), [])
    time.sleep(0.05)
    p.stop()
    wait_idle(p, 1)
    kinds = [k for k, _ in sound.events()]
    assert "play" not in kinds or "stop" in kinds[kinds.index("play"):]


def test_an_unknown_gesture_still_speaks(tmp_path, robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("x", write_wav(tmp_path / "a.wav", 0.1), ["nope"])
    wait_idle(p)
    assert ("play", "a.wav") in sound.events()


def test_playing_the_same_sentence_twice_counts_as_a_new_run(tmp_path, robot):
    p = make(robot, FakeSound())
    clip, runs = write_wav(tmp_path / "a.wav", 0.3), []
    for _ in range(2):
        p.perform("x", clip, [], sentence_id="s1")
        time.sleep(0.1)
        runs.append(p.now()["run"])
    wait_idle(p)
    assert runs[0] != runs[1]


def test_rest_is_the_robots_own_starting_pose():
    from reachy_mini.reachy_mini import INIT_ANTENNAS_JOINT_POSITIONS
    assert np.allclose(REST[1], INIT_ANTENNAS_JOINT_POSITIONS)


def test_a_gesture_alone_plays_in_full_without_sound(robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("preview", None, ["other"])
    wait_idle(p)
    assert not [e for e in sound.events() if e[0] == "play"]
    assert max(a[1] for _, _, a, _ in robot.targets) - 1 > 0.35


def test_a_speaker_problem_is_reported_and_the_next_sentence_works(tmp_path, robot):
    sound = FakeSound(error=SoundError("Can't reach Reachy's speaker."))
    p = make(robot, sound)
    p.perform("x", write_wav(tmp_path / "a.wav", 0.1), [])
    wait_idle(p)
    assert p.error == "Can't reach Reachy's speaker."
    sound.error = None
    p.perform("y", tmp_path / "a.wav", [])
    wait_idle(p)
    assert p.error is None and ("play", "a.wav") in sound.events()


def test_a_robot_problem_does_not_end_the_worker(tmp_path):
    class Broken(FakeRobot):
        broken = True

        def set_target(self, **k):
            if self.broken:
                raise ConnectionError("lost")
            super().set_target(**k)

    robot = Broken()
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("x", write_wav(tmp_path / "a.wav", 0.1), ["other"])
    wait_idle(p)
    assert p.error
    robot.broken = False
    p.perform("y", tmp_path / "a.wav", ["short"])
    wait_idle(p)
    assert p.error is None and robot.at_rest()


# The SDK raises the second one for about a second after the line really closes.
@pytest.mark.parametrize("loss", [ConnectionError("lost"), ConnectionClosedError(None, None)])
def test_speech_carries_on_through_a_short_loss_of_contact(tmp_path, loss):
    class Blinking(FakeRobot):
        started = time.monotonic()

        def set_target(self, **k):
            if 0.05 < time.monotonic() - self.started < 0.2:
                raise loss
            super().set_target(**k)

    robot, sound = Blinking(), FakeSound()
    p = make(robot, sound)
    robot.started = time.monotonic()
    p.perform("x", write_wav(tmp_path / "a.wav", 0.4), ["long"])
    time.sleep(0.25)
    assert p.now() is not None
    wait_idle(p)
    assert p.error is None and robot.at_rest()
    assert "stop" not in [k for k, _ in sound.events()]


def test_an_unexpected_failure_does_not_leave_the_sound_running(tmp_path, robot):
    class Faulty(FakeMove):
        def evaluate(self, t):
            raise ValueError("bad recording")

    sound = FakeSound()
    p = make(robot, sound)
    p._catalog = type("C", (), {"get": lambda self, g: Faulty(1)})()
    p.perform("x", write_wav(tmp_path / "a.wav", 2), ["any"])
    wait_idle(p, 1)
    assert p.error and sound.events()[-1][0] == "stop"


def test_listeners_hear_about_start_and_finish(tmp_path, robot):
    p = make(robot, FakeSound())
    seen, done = [], threading.Event()

    def changed():
        seen.append(p.now() and p.now()["id"])
        if len(seen) >= 2 and seen[-1] is None:
            done.set()

    p.on_change(changed)
    p.perform("x", write_wav(tmp_path / "a.wav", 0.05), [], sentence_id="s1")
    assert done.wait(2)
    assert seen[0] == "s1"


class FakeMediaRobot:
    """The parts of the SDK's robot that carry sound, writing down what they are asked."""

    def __init__(self, audio=True, rate=16000):
        self.log, self.pushed, self.rate = [], [], rate
        self.media = self.client = self
        self.audio = self if audio else None

    def get_output_audio_samplerate(self):
        return self.rate

    def push_audio_sample(self, samples):
        self.log.append("push")
        self.pushed.append(samples)

    def __getattr__(self, name):
        if name in ("enable_wobbling", "disable_wobbling", "start_playing", "stop_playing",
                    "clear_player"):
            def call(*callback):
                self.log.append(name)
                self.sway = callback[0] if callback else None
            return call
        raise AttributeError(name)


def write_tone(path, seconds, hz):
    t = np.arange(int(24000 * seconds)) / 24000
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes((16000 * np.sin(2 * np.pi * hz * t)).astype("<i2").tobytes())
    return path


def test_the_speaker_opens_once_with_sway_on_first():
    # The SDK starts the sway together with the speaker, so it has to exist by then.
    robot = FakeMediaRobot()
    RobotSound(robot)
    assert robot.log == ["enable_wobbling", "enable_wobbling", "start_playing"]


def test_a_clip_is_sent_whole_at_the_speakers_own_rate(tmp_path):
    robot = FakeMediaRobot(rate=16000)
    RobotSound(robot).play(write_tone(tmp_path / "a.wav", 1.5, 440))
    sent = np.concatenate(robot.pushed)
    assert sent.dtype == np.float32 and sent.shape == (24000,)
    assert np.argmax(np.abs(np.fft.rfft(sent))) / 1.5 == pytest.approx(440, abs=1)
    # Recorded at half of full scale, and raised to nearly all the speaker takes.
    assert np.abs(sent).max() == pytest.approx(0.95, abs=0.02)


def test_sound_too_high_for_the_speaker_is_left_out_not_folded_back(tmp_path):
    robot = FakeMediaRobot(rate=16000)
    RobotSound(robot).play(write_tone(tmp_path / "a.wav", 1, 10000))
    assert np.abs(np.concatenate(robot.pushed)[800:-800]).max() < 0.01


def test_stopping_the_sound_empties_the_speaker():
    robot = FakeMediaRobot()
    sound = RobotSound(robot)
    sound.stop()
    assert robot.log[-1] == "clear_player"
    sound.close()
    assert robot.log[-2:] == ["disable_wobbling", "stop_playing"]


def test_no_speaker_is_a_plain_message_and_nothing_else_breaks(tmp_path):
    sound = RobotSound(FakeMediaRobot(audio=False))
    with pytest.raises(SoundError, match="speaker"):
        sound.play(write_wav(tmp_path / "a.wav", 0.1))
    sound.stop()
    sound.close()


def test_a_lost_robot_can_not_stop_the_speaker_from_being_silenced():
    # The SDK sends the head back to zero before it empties the speaker.
    sent = []

    class Gone(FakeMediaRobot):
        def enable_wobbling(self, callback=None):
            self.callback = callback

        def send_command(self, command):
            sent.append(command)
            raise ConnectionClosedError(None, None)

        def disable_wobbling(self):
            raise ConnectionClosedError(None, None)

        def clear_player(self):
            self.callback((0.0,) * 6)
            self.log.append("clear_player")

    robot = Gone()
    sound = RobotSound(robot)
    sound.stop()
    assert sent and robot.log[-1] == "clear_player"
    sound.close()
    assert robot.log[-1] == "stop_playing"


def test_every_failure_is_counted_even_with_the_same_words(tmp_path, robot):
    p = make(robot, FakeSound(error=SoundError("No speaker.")))
    clip = write_wav(tmp_path / "a.wav", 0.1)
    for expected in (1, 2):
        p.perform("x", clip, [])
        wait_idle(p)
        assert (p.error, p.failures) == ("No speaker.", expected)


def test_leaning_is_a_quiet_place_to_wait_not_a_sentence(robot, tmp_path):
    p = make(robot, FakeSound())
    lean = (np.eye(4), np.array([-0.4, 0.4]), 0.1)
    p.lean(lean, seconds=0.1)
    assert not p.busy() and p.now() is None
    deadline = time.monotonic() + 2
    while not (robot.targets and np.allclose(robot.targets[-1][2], [-0.4, 0.4])):
        assert time.monotonic() < deadline, "never leaned"
        time.sleep(0.01)
    took = robot.targets[-1][0] - robot.targets[0][0]
    assert 0.05 < took < 0.5 and len(robot.targets) > 5  # eased into, not jumped to
    sent = len(robot.targets)
    time.sleep(0.1)
    assert len(robot.targets) == sent  # and then it holds still
    # A sentence plays as always, and Reachy comes back to the lean afterwards.
    p.perform("hi", write_tone(tmp_path / "a.wav", 0.2, 440), ["short"])
    wait_idle(p)
    time.sleep(0.3)
    assert np.allclose(robot.targets[-1][2], [-0.4, 0.4]) and not robot.at_rest()
    p.lean(None)
    deadline = time.monotonic() + 2
    while not robot.at_rest():
        assert time.monotonic() < deadline, "never sat back"
        time.sleep(0.01)
    p.close()


def test_a_dance_keeps_its_own_pace_whatever_its_music_lasts(tmp_path, robot):
    sound = FakeSound(lasts=0.2)
    p = make(robot, sound)
    t0 = time.monotonic()
    p.perform("Dance", write_wav(tmp_path / "song.wav", 0.2), ["long"], "song:x", dance=True)
    time.sleep(0.05)
    assert p.now()["id"] == "song:x" and p.now()["seconds"] == 1.2
    wait_idle(p)
    assert time.monotonic() - t0 >= 1.2
    furthest = max(a[1] for _, _, a, _ in robot.targets) - 1
    assert 1.1 < furthest < 1.2
    assert sound.events() == [("play", "song.wav")] and robot.at_rest()
    # Read as music, since a song kept as a WAV file may be in stereo.
    assert sound.music is True


def test_music_longer_than_its_dance_is_heard_to_the_end(tmp_path, robot):
    sound = FakeSound(lasts=0.6)
    p = make(robot, sound)
    t0 = time.monotonic()
    p.perform("Dance", write_wav(tmp_path / "song.wav", 0.2), ["short"], dance=True)
    wait_idle(p)
    assert time.monotonic() - t0 >= 0.6
    assert sound.events() == [("play", "song.wav")]


def test_a_dance_without_music_plays_in_silence(robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("Dance", None, ["other"], dance=True)
    wait_idle(p)
    assert sound.events() == [] and robot.at_rest()


def test_stop_ends_a_dance_and_its_music_in_the_middle(tmp_path, robot):
    sound = FakeSound(lasts=1.2)
    p = make(robot, sound)
    t0 = time.monotonic()
    p.perform("Dance", write_wav(tmp_path / "song.wav", 0.2), ["long"], dance=True)
    time.sleep(0.3)
    p.stop()
    wait_idle(p)
    assert time.monotonic() - t0 < 0.9
    assert sound.events()[-1] == ("stop", None) and robot.at_rest()


def write_song(path, seconds=0.5):
    gi = pytest.importorskip("gi")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    Gst.init(None)
    try:
        line = Gst.parse_launch(f"audiotestsrc num-buffers={round(seconds * 100)} "
                                "samplesperbuffer=441 ! audio/x-raw,rate=44100,channels=2 ! "
                                "audioconvert ! vorbisenc ! oggmux ! filesink name=out")
    except Exception:
        pytest.skip("This GStreamer can't write a test song")
    line.get_by_name("out").set_property("location", str(path))
    line.set_state(Gst.State.PLAYING)
    line.get_bus().timed_pop_filtered(10 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    line.set_state(Gst.State.NULL)
    return path


class FakeSpeaker:
    """Stands in for the SDK's media: it keeps what was pushed to the speaker."""

    def __init__(self):
        self.audio, self.pushed, self.cleared = self, [], 0

    def get_output_audio_samplerate(self):
        return 16000

    def push_audio_sample(self, samples):
        self.pushed.append(samples)

    def clear_player(self):
        self.cleared += 1

    def heard(self):
        return sum(len(p) for p in self.pushed) / 16000


def robot_sound():
    sound = RobotSound.__new__(RobotSound)
    sound._media, sound._lock, sound._turn = FakeSpeaker(), threading.Lock(), 0
    return sound


def test_music_that_is_no_wav_file_is_read_bit_by_bit(tmp_path):
    from reachy_wizard.performer import _Song

    song = _Song(write_song(tmp_path / "song.ogg"), 16000)
    assert abs(song.seconds - 0.5) < 0.05
    parts = list(song.parts(1600))
    song.close()
    assert len(parts) > 1 and all(p.dtype == np.float32 and p.ndim == 1 for p in parts)
    assert all(len(p) >= 1600 for p in parts[:-1])
    assert abs(sum(len(p) for p in parts) / 16000 - 0.5) < 0.05


def test_music_reaches_the_speaker_whole_and_its_length_is_told(tmp_path):
    sound = robot_sound()
    assert abs(sound.play(write_song(tmp_path / "song.ogg", 1.0)) - 1.0) < 0.05
    end = time.monotonic() + 5
    while abs(sound._media.heard() - 1.0) > 0.05:
        assert time.monotonic() < end, "the music never arrived"
        time.sleep(0.01)


def test_stopped_music_is_not_fed_any_further(tmp_path):
    sound = robot_sound()
    song = write_song(tmp_path / "song.ogg", 3.0)
    slow = threading.Event()
    push = sound._media.push_audio_sample
    sound._media.push_audio_sample = lambda samples: (push(samples), slow.wait(0.2))
    sound.play(song)
    time.sleep(0.1)
    sound.stop()
    time.sleep(0.6)
    assert sound._media.cleared == 1 and sound._media.heard() < 1.5


def test_a_file_that_is_no_sound_is_reported(tmp_path):
    pytest.importorskip("gi")
    broken = tmp_path / "song.ogg"
    broken.write_bytes(b"not a song")
    with pytest.raises(SoundError):
        robot_sound().play(broken)


def test_a_stereo_wav_song_is_read_as_music_and_not_as_a_voice(tmp_path):
    song = tmp_path / "song.wav"
    with wave.open(str(song), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\0\0\0\0" * 48000)
    pytest.importorskip("gi")
    sound = robot_sound()
    assert abs(sound.play(song, music=True) - 1.0) < 0.05
    end = time.monotonic() + 5
    while abs(sound._media.heard() - 1.0) > 0.05:
        assert time.monotonic() < end, "the music never arrived"
        time.sleep(0.01)
