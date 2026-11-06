"""Constants for Integration Pins."""

from __future__ import annotations

import re

DOMAIN = "integration_pins"

STORAGE_KEY = DOMAIN
STORAGE_VERSION = 1

PANEL_URL_PATH = "integration-pins"
PANEL_TITLE = "Integration Pins"
PANEL_ICON = "mdi:pin"
PANEL_WEBCOMPONENT = "integration-pins-panel"
PANEL_STATIC_URL = "/integration_pins_static"
PANEL_JS_FILE = "integration-pins-panel.js"

# Marker file written into every override directory this integration manages.
MARKER_FILE = ".integration_pin.json"

# Where unpinned override directories are moved (relative to the config dir).
RETIRED_DIRNAME = "integration_pins_retired"

# What this backend understands. The panel is served with no-cache and so updates on a
# browser reload, while these Python modules only change when Home Assistant restarts --
# a panel newer than its backend must be able to notice rather than send a request the
# older websocket schema rejects. Add a name here whenever the panel starts depending on
# something the previous version could not do.
FEATURES = (
    "in_use",
    "domain_info",
    "compare",
    "git",
    "retired",
    "custom_integrations",
    "migration",
    "git_repo",
    "upload",
    "unpin_keeps_replaced",
    "confirm_replace_foreign",
    "noop",
)

# Where a pin's code came from.
SOURCE_PYPI = "pypi"  # extracted from a release wheel
SOURCE_GIT = "git"  # fetched from a commit in the core repository
SOURCE_ADOPTED = "adopted"  # a directory that was already there
SOURCE_UPLOAD = "upload"  # a folder uploaded from the browser
SOURCE_NOOP = "noop"  # a generated stand-in that disables the integration

# Sources that can be produced again, so unpinning deletes them instead of retiring a copy.
REFETCHABLE_SOURCES = (SOURCE_PYPI, SOURCE_GIT, SOURCE_NOOP)

# Git pins come from core or from a fork of it laid out the same way.
GITHUB_REPO = "home-assistant/core"
GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")


def github_api_url(repo: str) -> str:
    return f"https://api.github.com/repos/{repo}"


def github_raw_url(repo: str) -> str:
    return f"https://raw.githubusercontent.com/{repo}"

PYPI_PROJECT = "homeassistant"
PYPI_JSON_URL = f"https://pypi.org/pypi/{PYPI_PROJECT}/json"
PYPI_VERSION_URL = f"https://pypi.org/pypi/{PYPI_PROJECT}/{{version}}/json"

# Pin status values (also used by the frontend).
STATUS_ACTIVE = "active"  # override present, core version inside range
STATUS_PENDING = "pending"  # override written, but Home Assistant still runs the old code
STATUS_OUT_OF_RANGE = "out_of_range"  # override present, core version outside range
STATUS_MISSING = "missing"  # pin recorded but override directory is gone
STATUS_FOREIGN = "foreign"  # directory exists but is not the one we wrote

# What unpinning did to custom_components/<domain> (also used by the frontend).
OVERRIDE_DELETED = "deleted"  # our code, fetchable again
OVERRIDE_RETIRED = "retired"  # our code, moved to RETIRED_DIRNAME since it exists nowhere else
OVERRIDE_LEFT = "left"  # not the code this pin wrote, or keep_files: left exactly as it was
OVERRIDE_ABSENT = "absent"  # nothing was there

ISSUE_OUT_OF_RANGE = "pin_out_of_range"
ISSUE_MISSING = "pin_missing"
ISSUE_FOREIGN = "pin_foreign"
ISSUE_NOT_ALIASED = "pin_not_aliased"
