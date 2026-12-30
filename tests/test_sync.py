"""Tests for the synchronisation engine."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CoreState, HomeAssistant
import homeassistant.util.dt as dt_util

from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)


async def _call(hass: HomeAssistant, domain: str, service: str, entity_id: str) -> None:
    await hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


async def test_a_turns_b(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry()
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_ON
    await _call(hass, "input_boolean", "turn_off", "input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_OFF


async def test_b_turns_a(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry()
    await _call(hass, "input_boolean", "turn_on", "input_boolean.b")
    assert _state(hass, "input_boolean.a") == STATE_ON
    assert hass.states.get("sensor.test_link_last_source").state == "input_boolean.b"


async def test_no_loop(hass: HomeAssistant, booleans, make_entry) -> None:
    """One external change produces exactly one command per other member."""
    await make_entry(members=("input_boolean.a", "input_boolean.b", "input_boolean.c"))
    calls: list[str] = []

    def _record(event):
        if event.data["domain"] == "input_boolean":
            calls.append(event.data["service_data"]["entity_id"])

    hass.bus.async_listen("call_service", _record)
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    # one call by the test + one per other member, no ping-pong
    assert sorted(calls) == ["input_boolean.a", "input_boolean.b", "input_boolean.c"]
    assert all(_state(hass, f"input_boolean.{x}") == STATE_ON for x in "abc")


async def test_unavailable_not_propagated_and_resync(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    await make_entry()
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_ON

    hass.states.async_set("input_boolean.b", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_ON

    # B comes back "off" (e.g. device rebooted): nobody asked for it to be on
    # now, so it must stay off.
    hass.states.async_set("input_boolean.b", STATE_OFF)
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_ON
    assert _state(hass, "input_boolean.b") == STATE_OFF
    assert hass.states.get("switch.test_link").state == STATE_ON


async def test_primary_wins_on_return(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry(primary="input_boolean.a")
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    hass.states.async_set("input_boolean.a", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    hass.states.async_set("input_boolean.a", STATE_OFF)
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.b") == STATE_OFF


async def test_startup_aligns_to_primary(hass: HomeAssistant, booleans, make_entry) -> None:
    await _call(hass, "input_boolean", "turn_on", "input_boolean.b")
    await make_entry(primary="input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_OFF
    assert hass.states.get("switch.test_link").state == STATE_OFF


async def test_button_toggles(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry(triggers=("input_button.btn",))
    await _call(hass, "input_button", "press", "input_button.btn")
    assert _state(hass, "input_boolean.a") == STATE_ON
    assert _state(hass, "input_boolean.b") == STATE_ON
    await _call(hass, "input_button", "press", "input_button.btn")
    assert _state(hass, "input_boolean.a") == STATE_OFF
    assert _state(hass, "input_boolean.b") == STATE_OFF


async def test_event_type_filter(hass: HomeAssistant, booleans, make_entry) -> None:
    hass.states.async_set("event.remote", "2026-01-01T00:00:00+00:00", {"event_type": "press"})
    await make_entry(
        members=("input_boolean.a",), triggers=("event.remote",), event_types=("press",)
    )
    hass.states.async_set("event.remote", "2026-01-01T00:00:01+00:00", {"event_type": "release"})
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_OFF
    hass.states.async_set("event.remote", "2026-01-01T00:00:02+00:00", {"event_type": "press"})
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_ON


async def test_sync_disabled(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry()
    await _call(hass, "switch", "turn_off", "switch.test_link_sync_enabled")
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_OFF
    # resuming re-aligns (no primary → on if any is on)
    await _call(hass, "switch", "turn_on", "switch.test_link_sync_enabled")
    assert _state(hass, "input_boolean.b") == STATE_ON


async def test_group_switch_controls_all(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry()
    await _call(hass, "switch", "turn_on", "switch.test_link")
    assert _state(hass, "input_boolean.a") == STATE_ON
    assert _state(hass, "input_boolean.b") == STATE_ON
    assert hass.states.get("switch.test_link").state == STATE_ON
    # A user change right after a sync is deferred past the echo window,
    # then propagated (not lost).
    await _call(hass, "input_boolean", "turn_off", "input_boolean.b")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_OFF
    assert hass.states.get("switch.test_link").state == STATE_OFF


async def test_bounce_after_command_is_absorbed(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    """B reports off then on right after being commanded: A must stay on."""
    await make_entry()
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    hass.states.async_set("input_boolean.b", STATE_OFF)
    hass.states.async_set("input_boolean.b", STATE_ON)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_ON


async def test_debounce_absorbs_bounce(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry(debounce_ms=500)
    hass.states.async_set("input_boolean.a", STATE_ON)
    hass.states.async_set("input_boolean.a", STATE_OFF)
    hass.states.async_set("input_boolean.a", STATE_ON)
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.b") == STATE_OFF  # not yet
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.b") == STATE_ON


async def test_unload(hass: HomeAssistant, booleans, make_entry) -> None:
    entry = await make_entry()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_OFF


ABC = ("input_boolean.a", "input_boolean.b", "input_boolean.c")


async def _advance(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_step_delay_follows_order(hass: HomeAssistant, booleans, make_entry) -> None:
    """The group switch turns members on one by one, in list order."""
    await make_entry(members=("input_boolean.c", "input_boolean.a", "input_boolean.b"),
                     step_delay_ms=2000)
    await _call(hass, "switch", "turn_on", "switch.test_link")
    assert [_state(hass, f"input_boolean.{x}") for x in "cab"] == [STATE_ON, STATE_OFF, STATE_OFF]
    assert hass.states.get("switch.test_link").state == STATE_ON  # target, not mixed
    await _advance(hass, 2.1)
    assert [_state(hass, f"input_boolean.{x}") for x in "cab"] == [STATE_ON, STATE_ON, STATE_OFF]
    await _advance(hass, 4.2)
    assert all(_state(hass, f"input_boolean.{x}") == STATE_ON for x in "abc")


async def test_step_delay_from_member(hass: HomeAssistant, booleans, make_entry) -> None:
    """A member changed by hand waits the delay before the next one follows."""
    await make_entry(step_delay_ms=5000)
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    assert _state(hass, "input_boolean.b") == STATE_OFF  # not yet
    assert hass.states.get("switch.test_link").state == STATE_ON
    await _advance(hass, 4)
    assert _state(hass, "input_boolean.b") == STATE_OFF
    await _advance(hass, 5.1)
    assert _state(hass, "input_boolean.b") == STATE_ON


async def test_step_delay_from_member_chains(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    """The source is skipped; the others follow one delay apart, in order."""
    await make_entry(members=ABC, step_delay_ms=2000)
    await _call(hass, "input_boolean", "turn_on", "input_boolean.b")
    assert _state(hass, "input_boolean.a") == STATE_OFF
    await _advance(hass, 2.1)
    assert _state(hass, "input_boolean.a") == STATE_ON
    assert _state(hass, "input_boolean.c") == STATE_OFF
    await _advance(hass, 4.2)
    assert _state(hass, "input_boolean.c") == STATE_ON


async def test_reverse_off(hass: HomeAssistant, booleans, make_entry) -> None:
    await make_entry(members=ABC, step_delay_ms=2000, reverse_off=True)
    await _call(hass, "switch", "turn_on", "switch.test_link")
    await _advance(hass, 2.1)
    await _advance(hass, 4.2)
    await _advance(hass, 7)  # leave the echo window behind
    await _call(hass, "switch", "turn_off", "switch.test_link")
    assert [_state(hass, f"input_boolean.{x}") for x in "abc"] == [STATE_ON, STATE_ON, STATE_OFF]
    await _advance(hass, 9.2)
    assert [_state(hass, f"input_boolean.{x}") for x in "abc"] == [STATE_ON, STATE_OFF, STATE_OFF]
    await _advance(hass, 11.3)
    assert all(_state(hass, f"input_boolean.{x}") == STATE_OFF for x in "abc")


async def test_new_command_cancels_sequence(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    await make_entry(members=ABC, step_delay_ms=2000)
    await _call(hass, "switch", "turn_on", "switch.test_link")
    assert _state(hass, "input_boolean.a") == STATE_ON
    await _call(hass, "switch", "turn_off", "switch.test_link")
    await _advance(hass, 2.1)
    await _advance(hass, 4.2)
    assert all(_state(hass, f"input_boolean.{x}") == STATE_OFF for x in "abc")
    assert hass.states.get("switch.test_link").state == STATE_OFF


async def test_echo_recheck_cancelled_by_new_sequence(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    """A stale echo re-check must not reverse a newer, opposite-order sequence.

    With reverse_off the "off" sequence runs c→b→a and the "on" one a→b→c, so
    C is the last member of the new "on" sequence when its old re-check fires.
    """
    await make_entry(members=ABC, step_delay_ms=2000, reverse_off=True)
    await _call(hass, "switch", "turn_on", "switch.test_link")
    await _advance(hass, 2.1)
    await _advance(hass, 4.2)
    assert all(_state(hass, f"input_boolean.{x}") == STATE_ON for x in "abc")

    # C bounces off inside its echo window: a re-check gets deferred.
    hass.states.async_set("input_boolean.c", STATE_OFF)
    await hass.async_block_till_done()

    # The user changes their mind twice before the re-check fires.
    await _call(hass, "switch", "turn_off", "switch.test_link")
    await _call(hass, "switch", "turn_on", "switch.test_link")
    assert _state(hass, "input_boolean.c") == STATE_OFF  # waiting its turn

    await _advance(hass, 2.1)
    await _advance(hass, 4.2)
    await _advance(hass, 6.3)
    assert all(_state(hass, f"input_boolean.{x}") == STATE_ON for x in "abc")
    assert hass.states.get("switch.test_link").state == STATE_ON


async def test_member_returned_keeps_sequence(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    """A member back from unavailable is re-aligned alone, immediately."""
    await make_entry(members=ABC, step_delay_ms=2000)
    await _call(hass, "switch", "turn_on", "switch.test_link")
    assert _state(hass, "input_boolean.a") == STATE_ON

    hass.states.async_set("input_boolean.a", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    hass.states.async_set("input_boolean.a", STATE_OFF)
    await hass.async_block_till_done()

    assert _state(hass, "input_boolean.a") == STATE_ON  # no step delay
    assert _state(hass, "input_boolean.b") == STATE_OFF  # sequence not restarted
    assert hass.states.get("sensor.test_link_last_source").state == "switch.test_link"
    await _advance(hass, 2.1)
    assert _state(hass, "input_boolean.b") == STATE_ON
    await _advance(hass, 4.2)
    assert _state(hass, "input_boolean.c") == STATE_ON


async def test_group_unavailable_when_all_members_unavailable(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    await make_entry()
    assert hass.states.get("switch.test_link").state == STATE_OFF
    hass.states.async_set("input_boolean.a", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("switch.test_link").state == STATE_OFF
    hass.states.async_set("input_boolean.b", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("switch.test_link").state == STATE_UNAVAILABLE
    hass.states.async_set("input_boolean.b", STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get("switch.test_link").state == STATE_OFF


# ---------------------------------------------------------------------- #
# Nothing turns on by itself: startup and reconnections
# ---------------------------------------------------------------------- #
SW = ("switch.a", "switch.b")


def _cloud_switches(hass: HomeAssistant) -> list[tuple[str, str]]:
    """Fake slow switches: commands are recorded, states never follow alone."""
    calls: list[tuple[str, str]] = []

    def _record(event):
        data = event.data
        if data["domain"] == "switch" and data["service_data"]["entity_id"] in SW:
            calls.append((data["service"], data["service_data"]["entity_id"]))

    hass.bus.async_listen("call_service", _record)
    return calls


@pytest.fixture
async def restarted(hass: HomeAssistant, make_entry):
    """Set up a link while Home Assistant starts and its members load."""

    async def _run(states: dict[str, str], debounce_ms: int = 0, primary=None):
        calls = _cloud_switches(hass)
        hass.set_state(CoreState.starting)
        for entity_id in SW:
            hass.states.async_set(entity_id, STATE_UNAVAILABLE)
        await make_entry(members=SW, debounce_ms=debounce_ms, primary=primary)
        async_mock_service(hass, "switch", "turn_on")
        async_mock_service(hass, "switch", "turn_off")
        for entity_id, state in states.items():
            hass.states.async_set(entity_id, state)
            if not debounce_ms:
                await hass.async_block_till_done()
        await _advance(hass, 1)
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        await _advance(hass, 3)
        return calls

    return _run


@pytest.mark.parametrize("debounce_ms", [0, 300])
@pytest.mark.parametrize(
    "states",
    [
        {"switch.b": STATE_OFF, "switch.a": STATE_ON},
        {"switch.a": STATE_ON, "switch.b": STATE_OFF},
    ],
)
async def test_restart_mismatch_commands_nothing(
    hass: HomeAssistant, restarted, states, debounce_ms
) -> None:
    """Members that disagree after a restart are left exactly as they are."""
    assert await restarted(states, debounce_ms) == []
    assert hass.states.get("switch.test_link").state == STATE_ON


async def test_restart_primary_off_turns_the_rest_off(
    hass: HomeAssistant, restarted
) -> None:
    calls = await restarted(
        {"switch.b": STATE_ON, "switch.a": STATE_OFF}, primary="switch.a"
    )
    assert set(calls) == {("turn_off", "switch.b")}


async def test_restart_primary_on_still_wins(hass: HomeAssistant, restarted) -> None:
    calls = await restarted(
        {"switch.b": STATE_OFF, "switch.a": STATE_ON}, primary="switch.a"
    )
    assert set(calls) == {("turn_on", "switch.b")}


async def test_restart_primary_missing_commands_nothing(
    hass: HomeAssistant, restarted
) -> None:
    """While the primary is unavailable there is no truth to align to."""
    assert await restarted({"switch.b": STATE_ON}, primary="switch.a") == []


async def test_reload_mismatch_commands_nothing(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    await _call(hass, "input_boolean", "turn_on", "input_boolean.a")
    await make_entry()
    assert _state(hass, "input_boolean.a") == STATE_ON
    assert _state(hass, "input_boolean.b") == STATE_OFF
    # The next real change aligns them again.
    await _call(hass, "input_boolean", "turn_off", "input_boolean.a")
    await _call(hass, "input_boolean", "turn_on", "input_boolean.b")
    assert _state(hass, "input_boolean.a") == STATE_ON


async def test_member_returning_on_is_turned_off(
    hass: HomeAssistant, booleans, make_entry
) -> None:
    """A device that powers up "on" after an outage follows the "off" link."""
    await make_entry()
    hass.states.async_set("input_boolean.b", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    hass.states.async_set("input_boolean.b", STATE_ON)
    await hass.async_block_till_done()
    assert _state(hass, "input_boolean.a") == STATE_OFF
    assert _state(hass, "input_boolean.b") == STATE_OFF


# ---------------------------------------------------------------------- #
# Slow devices: a quick on/off must not lose the "off"
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize("debounce_ms", [0, 300])
async def test_quick_toggle_with_slow_member(
    hass: HomeAssistant, make_entry, debounce_ms
) -> None:
    """A goes on→off before B reports the "on" it was asked for."""
    for entity_id in SW:
        hass.states.async_set(entity_id, STATE_OFF)
    await make_entry(members=SW, debounce_ms=debounce_ms)
    on = async_mock_service(hass, "switch", "turn_on")
    off = async_mock_service(hass, "switch", "turn_off")

    hass.states.async_set("switch.a", STATE_ON)
    await hass.async_block_till_done()
    await _advance(hass, 0.4)
    assert [c.data["entity_id"] for c in on] == ["switch.b"]

    hass.states.async_set("switch.a", STATE_OFF)  # B still reports "off"
    await hass.async_block_till_done()
    await _advance(hass, 0.8)
    assert [c.data["entity_id"] for c in off] == ["switch.b"]

    # Both late reports arrive: nothing else is commanded.
    hass.states.async_set("switch.b", STATE_ON, context=on[0].context)
    hass.states.async_set("switch.b", STATE_OFF, context=off[0].context)
    await hass.async_block_till_done()
    await _advance(hass, 4)
    assert len(on) == len(off) == 1
    assert hass.states.get("switch.test_link").state == STATE_OFF


async def test_no_repeated_command_once_reported(
    hass: HomeAssistant, make_entry
) -> None:
    """After B confirms, turning B off by hand does not command B again."""
    for entity_id in SW:
        hass.states.async_set(entity_id, STATE_OFF)
    await make_entry(members=SW)
    on = async_mock_service(hass, "switch", "turn_on")
    off = async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("switch.a", STATE_ON)
    await hass.async_block_till_done()
    hass.states.async_set("switch.b", STATE_ON, context=on[0].context)
    await hass.async_block_till_done()
    hass.states.async_set("switch.b", STATE_OFF)
    await hass.async_block_till_done()
    await _advance(hass, 3)
    assert [c.data["entity_id"] for c in off] == ["switch.a"]
