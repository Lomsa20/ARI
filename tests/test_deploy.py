"""Tests for deploy/: the systemd timer files the nightly and weekly jobs run from."""

import configparser
from pathlib import Path

import pytest

SYSTEMD = Path(__file__).parent.parent / "deploy" / "systemd"


@pytest.mark.parametrize(
    ("timer", "when"),
    [("higgs-nightly.timer", "*-*-* 02:30:00"), ("higgs-discover.timer", "Sun *-*-* 01:00:00")],
)
def test_timers_catch_up_after_the_laptop_was_off(timer, when):
    """Persistent=true: a run missed while the laptop was off or asleep happens as soon as
    the timer is active again, instead of waiting a whole day (or week)."""
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.read(SYSTEMD / timer)
    assert unit["Timer"]["OnCalendar"] == when
    assert unit["Timer"]["Persistent"] == "true"
    assert unit["Install"]["WantedBy"] == "timers.target"  # enabled = started at login/boot
