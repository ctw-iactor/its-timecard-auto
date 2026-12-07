"""Checks on the systemd unit files that are shipped with the project."""

import configparser
import os
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..", "systemd")


def load(name):
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # keep key case
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        cp.read_file(fh)
    return cp


class TimerUnitTests(unittest.TestCase):
    def test_timers_wait_for_chrony_sync(self):
        # chrony-wait.service runs "chronyc waitsync" and is pulled in by Wants=.
        for name in ("timecard-in.timer", "timecard-out.timer"):
            unit = load(name)
            self.assertEqual(unit.get("Unit", "After"), "chrony-wait.service", name)
            self.assertEqual(unit.get("Unit", "Wants"), "chrony-wait.service", name)

    def test_timers_do_not_catch_up_missed_runs(self):
        for name in ("timecard-in.timer", "timecard-out.timer"):
            self.assertEqual(load(name).get("Timer", "Persistent"), "false", name)

    def test_services_use_the_env_file_and_run_the_right_action(self):
        self.assertTrue(load("timecard-in.service").get("Service", "ExecStart").endswith("punch.py in"))
        self.assertTrue(load("timecard-out.service").get("Service", "ExecStart").endswith("punch.py out"))
        for name in ("timecard-in.service", "timecard-out.service"):
            self.assertEqual(load(name).get("Service", "EnvironmentFile"), "/etc/its-timecard-auto/env", name)


if __name__ == "__main__":
    unittest.main()
