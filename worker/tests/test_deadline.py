"""Deadline parsing and expiry, with fixed made-up clocks."""

import pytest
from deadline import expired, parse_deadline


def test_absent_header_means_no_deadline():
    assert parse_deadline(None) is None
    assert parse_deadline("") is None


def test_header_becomes_monotonic_deadline():
    # Wall clock 1000.0 s, monotonic 50.0 s; deadline 250 ms ahead on the wall clock.
    assert parse_deadline("1000250", now_wall=1000.0, now_mono=50.0) == pytest.approx(50.25)


def test_deadline_already_in_the_past_is_kept_as_past():
    assert parse_deadline("999000", now_wall=1000.0, now_mono=50.0) == pytest.approx(49.0)


@pytest.mark.parametrize("bad", ["soon", "1.5", "0", "-5"])
def test_bad_header_raises(bad):
    with pytest.raises(ValueError):
        parse_deadline(bad, now_wall=1000.0, now_mono=50.0)


@pytest.mark.parametrize(
    ("deadline", "now", "want"),
    [(None, 1e9, False), (10.0, 9.999, False), (10.0, 10.0, True), (10.0, 11.0, True)],
)
def test_expired(deadline, now, want):
    assert expired(deadline, now_mono=now) is want
