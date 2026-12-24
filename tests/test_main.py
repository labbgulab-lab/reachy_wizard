import threading

import pytest

from reachy_wizard.main import ReachyWizard
from tests.test_performer import FakeMediaRobot


class FakeRobot(FakeMediaRobot):
    def enable_motors(self):
        pass

    def goto_target(self, *args, **kwargs):
        pass

    def set_target(self, **kwargs):
        pass


class CtrlC(threading.Event):
    """On Windows, Ctrl+C can't get through a wait that has no time limit."""

    def wait(self, timeout=None):
        assert timeout is not None and timeout <= 1
        raise KeyboardInterrupt


def test_ctrl_c_stops_the_app_and_closes_the_speaker(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_WIZARD_HOME", str(tmp_path))
    robot = FakeRobot()
    with pytest.raises(KeyboardInterrupt):
        ReachyWizard().run(robot, CtrlC())
    assert robot.log[-1] == "stop_playing"
