import json
import threading
import time
import wave

import httpx
import numpy as np
import pytest

from reachy_wizard.performer import REST, DaemonSound, Performer, SoundError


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

    def set_sway(self, on):
        self.log.append(("sway", on, time.monotonic()))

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


def test_speech_plays_with_sway_and_ends_at_rest(tmp_path, robot):
    sound = FakeSound()
    p = make(robot, sound)
    p.perform("שלום", write_wav(tmp_path / "a.wav", 0.2), ["short"])
    time.sleep(0.05)
    assert p.now()["text"] == "שלום"
    wait_idle(p)
    assert p.now() is None
    assert sound.events()[:2] == [("sway", True), ("play", "a.wav")]
    assert sound.events()[-1] == ("sway", False)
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
    kinds = [e for e in sound.events() if e[0] != "sway"]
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


def test_stop_during_the_upload_still_ends_in_silence(tmp_path, robot):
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


def daemon(responses):
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path, req.content))
        r = responses.get(req.url.path)
        if isinstance(r, list):
            r = r.pop(0) if len(r) > 1 else r[0]
        return httpx.Response(r or 200, json={"status": "ok"})

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://r:8000")
    return DaemonSound("http://r:8000", http), calls


def test_daemon_sound_uploads_once_then_plays_by_name(tmp_path):
    sound, calls = daemon({})
    clip = write_wav(tmp_path / "a.wav", 0.1)
    sound.play(clip)
    sound.play(clip)
    paths = [c[1] for c in calls]
    assert paths == ["/api/media/sounds/upload", "/api/media/play_sound", "/api/media/play_sound"]
    name = json.loads(calls[-1][2])["file"]
    assert name.endswith(".wav") and name.encode() in calls[0][2]


def test_daemon_sound_uploads_again_after_the_robot_forgot_it(tmp_path):
    sound, calls = daemon({"/api/media/play_sound": [200, 404, 200]})
    clip = write_wav(tmp_path / "a.wav", 0.1)
    sound.play(clip)
    sound.play(clip)
    assert [c[1] for c in calls].count("/api/media/sounds/upload") == 2


def test_daemon_sound_problems_are_plain_messages(tmp_path):
    sound, _ = daemon({"/api/media/sounds/upload": 503})
    with pytest.raises(SoundError):
        sound.play(write_wav(tmp_path / "a.wav", 0.1))


def test_daemon_sway_and_stop_never_raise():
    sound, calls = daemon({"/api/media/stop_sound": 500})
    sound.set_sway(True)
    sound.set_sway(False)
    sound.stop()
    assert [c[1] for c in calls] == ["/api/media/wobbling/enable", "/api/media/wobbling/disable",
                                     "/api/media/stop_sound"]
