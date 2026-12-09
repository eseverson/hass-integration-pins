"""Home Assistant's test helpers, from whichever harness is installed.

Core ships its own harness, `pytest-homeassistant`, from 2026.11 on; the older `pytest-homeassistant-custom-component` stopped at 2026.10.4 and is what the oldest supported release (hacs.json) still needs.
"""

try:
    from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
except ImportError:
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

__all__ = ["MockConfigEntry", "async_fire_time_changed"]
