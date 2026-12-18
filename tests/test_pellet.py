from __future__ import annotations

from dataclasses import replace

import pytest

from controller.config import load_config
from controller.errors import SensorTimeoutError
from controller.pellet import PelletSensor


class SequenceDistanceSensor:
    def __init__(self, values: list[float | Exception]) -> None:
        self.values = iter(values)
        self.closed = False

    @property
    def distance(self) -> float:
        value = next(self.values)
        if isinstance(value, Exception):
            raise value
        return value

    def close(self) -> None:
        self.closed = True


def hardware_config(**changes: object):
    base = load_config().pellet
    return replace(base, sample_interval_seconds=0.0, **changes)


def test_distance_is_converted_to_level() -> None:
    config = load_config()
    sensor = PelletSensor(config.pellet, simulation=True)

    assert sensor.distance_to_percent(8.9) == 100.0
    assert sensor.distance_to_percent(57.0) == 0.0
    assert sensor.distance_to_percent(32.95) == pytest.approx(50.0)


def test_single_bad_samples_do_not_invalidate_measurement_series() -> None:
    backend = SequenceDistanceSensor(
        [0.30, RuntimeError("no echo"), 0.31, RuntimeError("no echo"), 0.32]
    )
    sensor = PelletSensor(
        hardware_config(sample_count=5, minimum_valid_samples=3),
        simulation=False,
        sensor=backend,
    )

    level = sensor.read_level_percent()

    assert level == pytest.approx((57.0 - 31.0) / 48.1 * 100.0)
    assert sensor.consecutive_failures == 0
    assert sensor.using_last_good_value is False


def test_last_good_value_is_used_until_failure_threshold() -> None:
    backend = SequenceDistanceSensor(
        [0.30] * 5
        + [RuntimeError("no echo")] * 5 * 5
    )
    sensor = PelletSensor(
        hardware_config(
            sample_count=5,
            minimum_valid_samples=3,
            max_consecutive_failures=5,
        ),
        simulation=False,
        sensor=backend,
    )

    first_level = sensor.read_level_percent()

    for expected_failures in range(1, 5):
        assert sensor.read_level_percent() == first_level
        assert sensor.consecutive_failures == expected_failures
        assert sensor.using_last_good_value is True

    with pytest.raises(SensorTimeoutError, match="5 kolejnych cykli"):
        sensor.read_level_percent()

    assert sensor.consecutive_failures == 5


def test_successful_read_resets_failure_counter() -> None:
    backend = SequenceDistanceSensor(
        [0.30] * 5
        + [RuntimeError("no echo")] * 5
        + [0.31] * 5
    )
    sensor = PelletSensor(
        hardware_config(sample_count=5, minimum_valid_samples=3),
        simulation=False,
        sensor=backend,
    )

    first_level = sensor.read_level_percent()
    sensor.read_level_percent()
    recovered_level = sensor.read_level_percent()

    # Pojedynczy niższy odczyt po odzyskaniu echa nie obniża poziomu.
    assert recovered_level == first_level
    assert sensor.consecutive_failures == 0
    assert sensor.using_last_good_value is False


def test_small_fluctuations_do_not_accumulate_into_a_false_drop() -> None:
    backend = SequenceDistanceSensor(
        [0.570] * 7
        + [0.568] * 7
        + [0.566] * 7
        + [0.564] * 7
        + [0.562] * 7
    )
    sensor = PelletSensor(
        hardware_config(
            sample_count=7,
            minimum_valid_samples=5,
            level_tolerance_percent=0.5,
        ),
        simulation=False,
        sensor=backend,
    )

    levels = [sensor.read_level_percent() for _ in range(5)]

    assert levels == pytest.approx([0.0] * 5)


def test_extreme_samples_are_ignored() -> None:
    backend = SequenceDistanceSensor(
        [0.56, 0.561, 0.562, 0.563, 0.564, 0.565, 0.80]
    )
    sensor = PelletSensor(
        hardware_config(sample_count=7, minimum_valid_samples=5),
        simulation=False,
        sensor=backend,
    )

    level = sensor.read_level_percent()

    expected_distance = 0.563 * 100.0
    assert level == pytest.approx(
        (57.0 - expected_distance) / 48.1 * 100.0
    )


def test_sustained_drop_is_accepted_only_after_five_filtered_reads() -> None:
    normal_distance = 32.95  # około 50%
    lower_distance = 47.38  # około 20%
    backend = SequenceDistanceSensor(
        [normal_distance / 100.0] * 7 * 5
        + [lower_distance / 100.0] * 7 * 7
    )
    sensor = PelletSensor(
        hardware_config(sample_count=7, minimum_valid_samples=5),
        simulation=False,
        sensor=backend,
    )

    normal_levels = [sensor.read_level_percent() for _ in range(5)]
    lower_levels = [sensor.read_level_percent() for _ in range(7)]

    assert all(level == pytest.approx(50.0) for level in normal_levels)
    assert lower_levels[:6] == [normal_levels[-1]] * 6
    assert lower_levels[6] == pytest.approx(20.0)


def test_short_lived_drop_is_discarded_when_level_recovers() -> None:
    normal_distance = 32.95
    lower_distance = 47.38
    backend = SequenceDistanceSensor(
        [normal_distance / 100.0] * 7 * 5
        + [lower_distance / 100.0] * 7 * 3
        + [normal_distance / 100.0] * 7 * 3
    )
    sensor = PelletSensor(
        hardware_config(sample_count=7, minimum_valid_samples=5),
        simulation=False,
        sensor=backend,
    )

    normal_levels = [sensor.read_level_percent() for _ in range(5)]
    after_disturbance = [sensor.read_level_percent() for _ in range(6)]

    assert all(level == pytest.approx(50.0) for level in normal_levels)
    assert all(level == normal_levels[-1] for level in after_disturbance)


def test_level_increase_is_applied_immediately() -> None:
    lower_distance = 47.38  # około 20%
    higher_level_distance = 32.95  # około 50%
    backend = SequenceDistanceSensor(
        [lower_distance / 100.0] * 7 * 5
        + [higher_level_distance / 100.0] * 7 * 3
    )
    sensor = PelletSensor(
        hardware_config(sample_count=7, minimum_valid_samples=5),
        simulation=False,
        sensor=backend,
    )

    initial_levels = [sensor.read_level_percent() for _ in range(5)]
    refill_levels = [sensor.read_level_percent() for _ in range(3)]

    assert initial_levels[-1] == pytest.approx(20.0)
    assert refill_levels[:2] == [initial_levels[-1]] * 2
    assert refill_levels[2] == pytest.approx(50.0)
