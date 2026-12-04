# Role: Unit tests for state-aware clap decoding (2 claps open, 3 close, ignore windows, dead-app fallback).
# Inputs: Clap timestamps fed directly to ClapDecoder.
# Output: Assertions on launch/close actions.
# Threats: A triple being mistaken for a double launch, ignore windows swallowing real input, stale running state never recovering.
# Stack: pytest, confuse_in.ear.decoder
from __future__ import annotations

from confuse_in.config import DEFAULTS
from confuse_in.ear.decoder import CLOSE, LAUNCH, ClapDecoder, DecoderSettings


def decoder(running: bool = False) -> ClapDecoder:
    return ClapDecoder(DecoderSettings.from_config(DEFAULTS), running=running)


def feed_all(dec: ClapDecoder, times: list[float]) -> list[str]:
    return [action for action in (dec.feed(t) for t in times) if action]


def test_single_clap_does_nothing():
    assert feed_all(decoder(), [0.0]) == []


def test_double_clap_when_not_running_launches_immediately():
    actions = feed_all(decoder(), [0.0, 0.3])
    assert actions == [LAUNCH]


def test_double_clap_outside_window_does_not_launch():
    assert feed_all(decoder(), [0.0, 0.9]) == []


def test_third_clap_right_after_launch_is_ignored():
    dec = decoder()
    actions = feed_all(dec, [0.0, 0.3, 0.6])
    assert actions == [LAUNCH]


def test_claps_during_post_launch_ignore_window_are_ignored():
    dec = decoder()
    assert feed_all(dec, [0.0, 0.3]) == [LAUNCH]
    # 0.3 + 2 s ignore: this double lands inside it.
    assert feed_all(dec, [1.0, 1.3, 1.6]) == []


def test_claps_after_ignore_window_count_again():
    dec = decoder()
    assert feed_all(dec, [0.0, 0.3]) == [LAUNCH]
    assert feed_all(dec, [3.0, 3.3]) == [LAUNCH]


def test_double_clap_while_running_is_ignored():
    dec = decoder(running=True)
    assert feed_all(dec, [0.0, 0.3]) == []
    assert dec.running is True


def test_triple_clap_while_running_closes():
    dec = decoder(running=True)
    assert feed_all(dec, [0.0, 0.3, 0.6]) == [CLOSE]


def test_triple_outside_triple_window_does_not_close():
    dec = decoder(running=True)
    assert feed_all(dec, [0.0, 0.3, 1.5]) == []


def test_dead_confuse_falls_back_to_launch_mode():
    dec = decoder(running=True)
    assert feed_all(dec, [0.0, 0.3, 0.6]) == [CLOSE]
    dec.set_running(False)  # daemon saw the app die without unregistering
    assert feed_all(dec, [5.0, 5.3]) == [LAUNCH]


def test_registration_change_resets_pending_claps():
    dec = decoder()
    dec.feed(0.0)
    dec.set_running(True)
    assert feed_all(dec, [0.3, 0.6, 0.9]) == [CLOSE]
