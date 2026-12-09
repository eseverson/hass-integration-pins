# Integration Pins for Home Assistant

[![Release](https://img.shields.io/github/v/release/eseverson/hass-integration-pins?style=flat-square)](https://github.com/eseverson/hass-integration-pins/releases)
[![License](https://img.shields.io/github/license/eseverson/hass-integration-pins?style=flat-square)](LICENSE)
[![HACS](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=flat-square)](https://hacs.xyz)
[![Validate](https://img.shields.io/github/actions/workflow/status/eseverson/hass-integration-pins/validate.yml?branch=main&label=validate&style=flat-square)](https://github.com/eseverson/hass-integration-pins/actions/workflows/validate.yml)
[![Tests](https://img.shields.io/github/actions/workflow/status/eseverson/hass-integration-pins/test.yml?branch=main&label=tests&style=flat-square)](https://github.com/eseverson/hass-integration-pins/actions/workflows/test.yml)

Run one core integration's code from a different Home Assistant release, without downgrading the rest.

> **Integration Pins is not affiliated with, endorsed, recommended, or supported by the Home Assistant project.**
>
> This custom integration is provided as-is, without any warranty. It runs integration code the release you are on was never tested with, which can break that integration, your Home Assistant install, or your database.

When a release breaks an integration the usual choices are to live with it or roll back the whole install. This adds a third: pick the integration and the release you want its code from, and everything else keeps running the current core.

Nothing changes automatically on upgrade. Each pin carries a "valid for core" range; when the running core leaves that range you get a Repair warning, and the pinned code keeps running until you decide what to do.

![The Integration Pins panel](docs/panel.png)

## Install

Search for **Integration Pins** in **Settings → Marketplace** on Home Assistant 2026.11 and newer, or in HACS on older versions, and install it.

If it doesn't show up yet, add this repository as a custom repository with category **Integration** (on 2026.11 and newer, custom repositories need a GitHub connection), or copy `custom_components/integration_pins/` into your config directory yourself.

Then:

1. Restart Home Assistant.
2. Settings → Devices & services → Add integration → **Integration Pins**.

The panel appears in the sidebar for admin users. It needs outbound HTTPS to `pypi.org` and `files.pythonhosted.org`, plus `api.github.com` and `raw.githubusercontent.com` if you pin from git.

## Using it

**Pin** an integration to a release, then restart to load it.

**Take the code from git** instead to pick up a fix that has merged but not shipped — enter a branch, tag or commit. Two caveats, which the panel also states: the repository carries English translations only, and `dev` is written against the *next* core release, so it can call helpers your core does not have yet.

**From a fork** — the git option also takes a GitHub repository, `home-assistant/core` by default. Any fork of core laid out the same way works, so a fix in someone's fork can be pinned before it is merged; a pasted `https://github.com/owner/core` URL is fine.

**From a folder** — pick an integration's directory from a checkout on the machine your browser runs on, e.g. `homeassistant/components/zha`, and the panel uploads it. Pick the integration's own directory, not the whole checkout. Home Assistant never needs to reach that machine, which is what makes this work when core runs in a container and the checkout lives on the host. The upload is held for 15 minutes for Compare and Pin. It has no other copy, so unpinning keeps it in `integration_pins_retired/` and there is no Re-pin; the version is your core's plus a hash of the files, like `2026.9.1+local.3fa94c1`.

**Disable (no-op)** switches a core integration off, which Home Assistant itself has no way to do — for one whose discovery misbehaves, or that you never want loaded. It replaces the integration with a generated stand-in that imports nothing from it: every config flow, discovered or started by hand, aborts with a "disabled" message, and any config entry it already has fails to set up, with a line in the log saying why. A manifest without discovery matchers would not be enough, since core compiles its matchers in and keeps routing discoveries to the domain. The panel warns when the domain has config entries or loaded integrations that depend on it, and the pin shows as **Disabled**. Its range defaults to `>=` your core, since there is no code to go out of date. Entity domains such as `sensor`, Home Assistant's own system integrations, virtual integrations and anything Integration Pins needs to run cannot be disabled. Unpin to bring the bundled integration back.

**Compare with running code** says which files differ from what you are running, or that a release is identical to it and pinning would change nothing. Pin runs it for you if you have not: the first press shows what the change would do, the second commits it. The domain field links the integration's upstream history, where **changed since &lt;release&gt;** is the commits between that release and now; each changed file links to the commits that touched it.

When other integrations are built on the one you picked, the form says how many depend on it and which of those are loaded here.

**Valid for core** is a version range: `==2026.9.1` (the default — only the core you are on now), `~=2026.9.0` for any 2026.9.x, `>=2026.9.0,<2026.11.0` for a window, empty for any. Outside its range a pin shows **Out of range** and raises a Repair warning; widen the range if you have checked the pinned code still works, or unpin. A new pin shows **Pending restart** until Home Assistant has loaded it.

**Edit** changes the range or reason. **Unpin** removes the override; restart to go back to the bundled integration. **Re-pin** appears if the override goes missing or is replaced.

Unpinning deletes a pin taken from PyPI or git, since re-pinning fetches it again. An **adopted** or uploaded copy exists nowhere else, so it is kept in `integration_pins_retired/` and listed at the bottom of the panel with a Delete button. Pinning over an integration this panel didn't install asks first and moves the existing copy to `integration_pins_retired/`. A pin shown as **Replaced** no longer has this integration's code in its directory, so unpinning it removes only the pin and leaves `custom_components/<domain>/` exactly as it is.

The panel also lists everything else in `custom_components/`; on Home Assistant 2026.11 and newer it marks the ones installed through the Marketplace. Several integrations from HACS or the Marketplace replace a core one — `plant` is the usual example — and those should be left to whatever installed them; adopting one would put two things in charge of the same directory. **Adopt** is for a copy you placed by hand, so it gets the same range checking.

Each pin shows how its Python requirements differ from the bundled version's. If another integration needs a different version of the same library, the two can fight over it across restarts.

## What can go wrong

Take a backup first. This is a way out of a bad release, not something to leave in place indefinitely.

Home Assistant stores a schema version on every config entry, and pinning across a change to it is the part that is not simply undone. The panel checks that before you commit — a pin that cannot load is refused unless you tick a box, and a pin whose code is *newer* than your stored entry is flagged because it rewrites that entry and unpinning does not put it back. What the check cannot see is everything else: entity unique ids the code rewrites at runtime, statistics whose unit or id changes, or anything already in the recorder database.

Pinned code runs against a newer core than it was written for. Over one or two releases that is almost always fine, but it is not guaranteed — watch the log for deprecation warnings from `custom_components.<domain>`.

Pins on integrations that others import from, such as `bluetooth`, `mqtt`, `zha`, `recorder` and `http`, are far riskier than pins on ordinary device integrations. The panel warns you but will not stop you.

Integrations built on a pinned one get the pinned code too. Home Assistant loads a pin as `custom_components.<domain>`, while those integrations import `homeassistant.components.<domain>`, so every pin carries a small `_integration_pins_alias.py`, imported from the first lines of its `__init__.py`, that points the second name at the first. Only one copy runs, and an integration that needs something the pinned code lacks fails to set up, with the missing module in the log, rather than quietly using the bundled copy. Compare leaves the alias out, and it does not depend on Integration Pins being installed. It cannot reach everything: Home Assistant imports some integrations (`http`, `recorder`, `sensor`, `frontend` and a few more) before any custom integration loads, and the pin form says so for those. If anything imports the bundled package before the pin loads, the pin's row and a Repair say that importers are still on the bundled code. Pins written before this, and adopted copies, are left as they are; their row says when importers run the bundled code, and Re-pin adds the alias to a release or git pin.

If a pin ever stops Home Assistant from starting, safe mode skips every custom integration, including this one, so the instance comes back up without the pinned code — and without the panel to remove it from. Delete `custom_components/<domain>/` and restart. On Docker or Core that is a file in the config directory you already have; on Home Assistant OS, reach it with the SSH, Samba or File editor add-on, which run whether or not core is healthy.

Home Assistant logs a "custom integration ... has not been tested" warning for every override at startup. That is expected.

## Development

```
uv venv --python 3.14 .venv && . .venv/bin/activate
uv pip install -r tests/requirements.txt
uv pip install "home-assistant-frontend==<version from homeassistant/components/frontend/manifest.json>"
pytest
```

That tests the newest core with core's own harness, `pytest-homeassistant`. CI also runs the oldest release `hacs.json` accepts, which predates that harness: `uv venv --python 3.13`, then `uv pip install homeassistant==2026.2.3 pytest-homeassistant-custom-component`. The tests take helpers from whichever harness is installed (`tests/harness.py`).

```
custom_components/integration_pins/
  __init__.py       entry setup, panel registration
  manager.py        orchestrates pins, evaluates ranges, syncs Repair issues
  pinner.py         PyPI and GitHub lookup, download/verify, comparison, extract/retire
  alias.py          the shim each pin carries so importers of its domain get the pinned code
  noop.py           the generated stand-in that disables an integration
  uploads.py        folder uploads: HTTP view, validation, in-memory staging
  store.py          .storage/integration_pins persistence
  websocket.py      integration_pins/* commands used by the panel
  config_flow.py    single-instance config entry
  panel/            the sidebar panel (plain web component, no build step)
```

Editing the panel needs only a browser reload; Python needs a restart, which can leave the panel newer than its backend. The backend advertises what it understands in `const.FEATURES` and the panel hides anything the running one does not list — add a name there whenever the panel starts depending on something the previous version could not do.

Tests drive the pin → pending → out-of-range → unpin flow through the websocket API against a real Home Assistant core, with PyPI and GitHub served from an aiohttp mock.

## License

[MIT](LICENSE).
