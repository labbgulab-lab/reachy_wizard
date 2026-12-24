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
    def __init__(self, play_takes=0.0, error=None):
        self.log, self.play_takes, self.error = [], play_takes, error

    def play(self, path):
        time.sleep(self.play_takes)
        if self.error:
            raise self.error
        self.log.append(("play", path.name, time.monotonic()))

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
    assert np.abs(sent).max() == pytest.approx(16000 / 32768, abs=0.02)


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
