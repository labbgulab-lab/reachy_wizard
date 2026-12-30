import httpx
import pytest

from reachy_wizard.loudness import FRESH, LoudnessError, Speaker


class FakeRobot:
    """Stands in for the volume part of Reachy's own web API."""

    def __init__(self, volume=62):
        self.volume, self.broken, self.asked = volume, False, 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.broken:
            raise httpx.ConnectError("nobody home")
        if request.url.path == "/api/volume/current":
            self.asked += 1
            return httpx.Response(200, json={"volume": self.volume})
        assert request.url.path == "/api/volume/set"
        import json
        wanted = json.loads(request.content)["volume"]
        if not 0 <= wanted <= 100:
            return httpx.Response(422)
        self.volume = wanted
        return httpx.Response(200, json={"volume": wanted})


def speaker(robot, clock=lambda: 0.0):
    http = httpx.Client(base_url="http://robot", transport=httpx.MockTransport(robot))
    return Speaker(http, clock)


def test_the_volume_is_asked_of_the_robot_and_set_through_it():
    robot = FakeRobot(62)
    s = speaker(robot)
    assert s.volume() == 62
    assert s.set(100) == 100
    assert robot.volume == 100 and s.volume() == 100


def test_a_volume_changed_somewhere_else_shows_up_after_a_moment():
    robot, now = FakeRobot(62), [0.0]
    s = speaker(robot, lambda: now[0])
    assert s.volume() == 62
    robot.volume = 40
    assert s.volume() == 62 and robot.asked == 1
    now[0] = FRESH
    assert s.volume() == 40


def test_a_robot_that_does_not_say_its_volume_gives_none():
    robot = FakeRobot()
    robot.broken = True
    s = speaker(robot)
    assert s.volume() is None
    with pytest.raises(LoudnessError):
        s.set(80)


def test_the_volume_chosen_last_time_is_set_again_at_the_start():
    robot = FakeRobot(62)
    speaker(robot).restore(100)
    assert robot.volume == 100
    speaker(robot).restore(None)
    assert robot.volume == 100
    robot.broken = True
    speaker(robot).restore(80)


def test_a_volume_out_of_range_is_brought_into_it():
    robot = FakeRobot()
    assert speaker(robot).set(250) == 100
    assert speaker(robot).set(-5) == 0
