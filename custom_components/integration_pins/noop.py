"""Generate a no-op stand-in that disables a core integration.

Home Assistant cannot switch a built-in integration off, and an override with no code is
not enough: core's discovery matchers are compiled into homeassistant/generated/ and keep
routing discoveries to the domain whatever its manifest says. So the stand-in keeps a
config flow that answers every entry step with an abort, which stops a discovery before
the bundled flow would connect to anything, and a component whose setup refuses each
config entry, so one already stored fails visibly instead of half-loading.

The generated code imports nothing from the bundled integration, so it keeps working
whatever core's copy turns into. It is built from the bundled manifest and config flow
alone. Blocking: run in the executor.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import pinner
from .const import DOMAIN

# Marks a no-op's version, so it cannot be mistaken for code from that release.
VERSION_SUFFIX = "+noop"

ABORT_REASON = "disabled"

# Every step a config entry flow can be started at. Defining them all, rather than the
# ones the bundled file declares, covers steps a base class provides (OAuth2, discovery
# helpers) and sources core adds later; one nothing calls costs nothing.
ENTRY_STEPS = (
    "user",
    "bluetooth",
    "zeroconf",
    "ssdp",
    "dhcp",
    "usb",
    "homekit",
    "mqtt",
    "hassio",
    "integration_discovery",
    "reauth",
    "reconfigure",
    "import",
)

# Disabling one of these takes out far more than one integration: every platform of an
# entity domain, a piece of core itself, or a name for a brand with no code at all.
_REFUSED_TYPES = {
    "entity": "is an entity domain, so disabling it would break the platforms of every integration that provides one",
    "system": "is part of Home Assistant itself",
    "virtual": "is a virtual integration with no code of its own to disable",
}


def version(core_version: str) -> str:
    return f"{core_version}{VERSION_SUFFIX}"


def _own_dependencies(root: Path) -> set[str]:
    """What this integration needs to run, transitively: disabling any of it removes the
    panel that would undo the disable."""
    own = pinner.read_manifest(Path(__file__).parent) or {}
    reached: set[str] = set()
    stack = list(own.get("dependencies", []))
    while stack:
        dep = stack.pop()
        if dep in reached:
            continue
        reached.add(dep)
        manifest = pinner.read_manifest(root / dep) or {}
        stack.extend(manifest.get("dependencies", []))
    return reached


def refusal(domain: str) -> str | None:
    """Why `domain` cannot be disabled, or None when it can."""
    root = pinner.core_components_dir()
    manifest = pinner.read_manifest(root / domain)
    if manifest is None:
        return f"'{domain}' is not a core integration in the running Home Assistant"
    if domain == DOMAIN:
        return "Refusing to disable integration_pins itself"
    kind = manifest.get("integration_type", "hub")
    if kind in _REFUSED_TYPES:
        return f"'{domain}' {_REFUSED_TYPES[kind]}"
    if domain in _own_dependencies(root):
        return f"Integration Pins needs '{domain}' to run, so disabling it would remove the panel that undoes it"
    return None


def _json(data: Any) -> bytes:
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _manifest(domain: str, core: dict[str, Any], core_version: str, config_flow: bool) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "domain": domain,
        "name": f"{core.get('name') or domain} (disabled)",
        "codeowners": [],
        "config_flow": config_flow,
        "documentation": core.get("documentation") or f"https://www.home-assistant.io/integrations/{domain}",
        "integration_type": core.get("integration_type", "hub"),
    }
    if core.get("iot_class"):
        manifest["iot_class"] = core["iot_class"]
    # No requirements, dependencies or discovery keys: the stand-in needs nothing.
    manifest["requirements"] = []
    manifest["version"] = version(core_version)
    return manifest


def _init_py(domain: str, name: str) -> str:
    return f'''"""{name} is disabled on this system by Integration Pins.

This package stands in for the bundled integration and does nothing. It imports nothing
from it, so it keeps working whatever the bundled code turns into. A stored config entry
fails to set up, and says why in the log; unpin it in the Integration Pins panel to use
the integration again.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

DOMAIN = {domain!r}

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Accept being set up, as a dependency or from YAML, without doing anything."""
    if DOMAIN in config:
        _LOGGER.warning(
            "%s is disabled by a no-op pin in Integration Pins; its YAML configuration "
            "is ignored. Unpin it to use the integration again",
            DOMAIN,
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Refuse every config entry, so it shows as failed rather than half-loaded."""
    _LOGGER.warning(
        "Not setting up %s (%s): %s is disabled by a no-op pin in Integration Pins. "
        "Unpin it to use the integration again",
        entry.title,
        entry.entry_id,
        DOMAIN,
    )
    return False


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Nothing was set up, so there is nothing to unload."""
    return True
'''


def _config_flow_py(domain: str, name: str, schema: tuple[int, int]) -> str:
    steps = "\n".join(f"    async_step_{step} = _async_disabled" for step in ENTRY_STEPS)
    return f'''"""Config flow for {name} while it is disabled: every flow is turned away.

Core's discovery matchers still route discoveries here, so each entry step aborts before
anything connects to a device. The versions are the bundled flow's, so a stored config
entry is not asked to migrate.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

DOMAIN = {domain!r}


class DisabledConfigFlow(ConfigFlow, domain=DOMAIN):
    """Abort at every step a flow can start at."""

    VERSION = {schema[0]}
    MINOR_VERSION = {schema[1]}

    async def _async_disabled(self, *_args: Any, **_kwargs: Any) -> ConfigFlowResult:
        return self.async_abort(reason={ABORT_REASON!r})

{steps}
'''


def build(domain: str, core_version: str) -> dict[str, bytes]:
    """The files of a no-op override for `domain`, keyed by path."""
    if reason := refusal(domain):
        raise pinner.PinError(reason)
    path = pinner.core_components_dir() / domain
    core = pinner.read_manifest(path) or {}
    name = core.get("name") or domain
    flow = path / "config_flow.py"
    config_flow = bool(core.get("config_flow"))

    files = {
        "manifest.json": _json(_manifest(domain, core, core_version, config_flow)),
        "__init__.py": _init_py(domain, name).encode("utf-8"),
    }
    if config_flow:
        source = flow.read_text(encoding="utf-8", errors="replace") if flow.is_file() else ""
        files["config_flow.py"] = _config_flow_py(
            domain, name, pinner.config_entry_schema(source)
        ).encode("utf-8")
        strings = _json(
            {
                "config": {
                    "abort": {
                        ABORT_REASON: f"{name} is disabled on this system by a no-op pin in "
                        "Integration Pins. Unpin it there to use the integration again."
                    }
                }
            }
        )
        files["strings.json"] = strings
        files["translations/en.json"] = strings
    return files
