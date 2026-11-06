"""Fetch integration code from a Home Assistant release and install it as an override.

All blocking filesystem work lives in plain functions that the manager runs in the
executor. Network access goes through Home Assistant's shared aiohttp session.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO

import aiohttp
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import alias
from .const import (
    GITHUB_REPO,
    GITHUB_REPO_RE,
    MARKER_FILE,
    OVERRIDE_ABSENT,
    OVERRIDE_DELETED,
    OVERRIDE_LEFT,
    OVERRIDE_RETIRED,
    PYPI_JSON_URL,
    PYPI_VERSION_URL,
    RETIRED_DIRNAME,
    github_api_url,
    github_raw_url,
)

_LOGGER = logging.getLogger(__name__)

_MIN_LISTED_VERSION = Version("2024.1.0")


class PinError(HomeAssistantError):
    """Raised for user-facing pin failures."""


class MigrationBlocked(PinError):
    """The pinned code could not read the config entry this instance has stored."""


class ForeignDirectoryNotConfirmed(PinError):
    """custom_components/<domain> holds code this integration did not write.

    Pinning would move it to RETIRED_DIRNAME, so it waits for the user to say so.
    `placeholders` names what is there, for the panel's confirmation.
    """

    def __init__(self, placeholders: dict[str, str]) -> None:
        self.placeholders = placeholders
        what = " ".join(filter(None, (placeholders["name"], placeholders["version"])))
        super().__init__(
            f"custom_components/{placeholders['domain']} holds {what}, which Integration "
            f"Pins did not install. Pinning moves it to {placeholders['retired_dir']}/; "
            "confirm to go ahead."
        )


def parse_version(text: str) -> Version:
    try:
        return Version(text)
    except InvalidVersion as err:
        raise PinError(f"'{text}' is not a valid Home Assistant version") from err


def parse_range(text: str) -> SpecifierSet:
    """Validate a PEP 440 specifier set. Empty string means 'any'."""
    text = (text or "").strip()
    try:
        return SpecifierSet(text, prereleases=True)
    except InvalidSpecifier as err:
        raise PinError(
            f"'{text}' is not a valid version range (examples: ==2026.9.1, "
            "~=2026.9.0, >=2026.9.0,<2026.11.0)"
        ) from err


def version_in_range(version: str, core_range: str) -> bool:
    spec = parse_range(core_range)
    return parse_version(version) in spec


@dataclass
class WheelInfo:
    version: str
    url: str
    sha256: str
    size: int
    released: str = ""  # YYYY-MM-DD the release went to PyPI, within minutes of its tag


# ---------------------------------------------------------------------------
# PyPI
# ---------------------------------------------------------------------------


async def async_list_versions(
    session: aiohttp.ClientSession, include_prereleases: bool = False
) -> dict[str, str]:
    """Home Assistant releases on PyPI, newest first, mapped to the date they shipped.

    The date comes free with the listing and is what turns a release into a point in the
    upstream history: GitHub's commits page filters by path and date, so it answers
    "what changed in this integration since then" without another request.
    """
    async with session.get(PYPI_JSON_URL, timeout=aiohttp.ClientTimeout(total=30)) as resp:
        if resp.status != 200:
            raise PinError(f"PyPI returned HTTP {resp.status} listing releases")
        data = await resp.json()

    released: dict[Version, str] = {}
    for raw, files in data.get("releases", {}).items():
        try:
            ver = Version(raw)
        except InvalidVersion:
            continue
        if ver < _MIN_LISTED_VERSION:
            continue
        if ver.is_prerelease and not include_prereleases:
            continue
        if not any(f.get("packagetype") == "bdist_wheel" and not f.get("yanked") for f in files):
            continue
        released[ver] = _upload_date(files)
    return {str(v): released[v] for v in sorted(released, reverse=True)}


def _upload_date(files: list[dict[str, Any]]) -> str:
    stamps = [f.get("upload_time_iso_8601") or "" for f in files]
    earliest = min((s for s in stamps if s), default="")
    return earliest[:10]


async def async_get_wheel(session: aiohttp.ClientSession, version: str) -> WheelInfo:
    url = PYPI_VERSION_URL.format(version=version)
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
        if resp.status == 404:
            raise PinError(f"Home Assistant {version} does not exist on PyPI")
        if resp.status != 200:
            raise PinError(f"PyPI returned HTTP {resp.status} for {version}")
        data = await resp.json()

    for file in data.get("urls", []):
        if file.get("packagetype") == "bdist_wheel" and not file.get("yanked"):
            return WheelInfo(
                version=version,
                url=file["url"],
                sha256=file.get("digests", {}).get("sha256", ""),
                size=int(file.get("size", 0)),
                released=(file.get("upload_time_iso_8601") or "")[:10],
            )
    raise PinError(f"No wheel found on PyPI for Home Assistant {version}")


def _write_chunk(fh: BinaryIO, digest: Any, chunk: bytes) -> None:
    fh.write(chunk)
    digest.update(chunk)


async def async_download(
    hass: HomeAssistant, session: aiohttp.ClientSession, wheel: WheelInfo, dest: Path
) -> None:
    """Stream the wheel to disk and verify its digest.

    A wheel is 30-50 MB, so opening, writing, hashing and closing the file all happen in
    the executor; only the network reads stay on the event loop.
    """
    digest = hashlib.sha256()
    async with session.get(wheel.url, timeout=aiohttp.ClientTimeout(total=600)) as resp:
        if resp.status != 200:
            raise PinError(f"Download failed with HTTP {resp.status}")
        fh = await hass.async_add_executor_job(dest.open, "wb")
        try:
            async for chunk in resp.content.iter_chunked(1 << 20):
                await hass.async_add_executor_job(_write_chunk, fh, digest, chunk)
        finally:
            await hass.async_add_executor_job(fh.close)
    if wheel.sha256 and digest.hexdigest() != wheel.sha256:
        await hass.async_add_executor_job(partial(dest.unlink, missing_ok=True))
        raise PinError("Downloaded wheel failed sha256 verification")


# ---------------------------------------------------------------------------
# GitHub
#
# Core, or a fork of it laid out the same way. The repository is not the release: HA
# generates the non-English translations at build time, so a git pin ships English
# only. In exchange it is far cheaper than a wheel -- two API calls for the commit and
# the integration's file list, then the files themselves from raw.githubusercontent.com,
# which is not rate limited.
# ---------------------------------------------------------------------------

_VERSION_PARTS = ("MAJOR", "MINOR", "PATCH")
_MAX_CONCURRENT_BLOBS = 8


@dataclass
class GitSource:
    """A resolved point in core, or in a fork of it."""

    ref: str  # what was asked for: a branch, a tag or a commit
    sha: str  # the commit it resolved to
    core_version: str  # the core version that commit builds
    date: str = ""  # YYYY-MM-DD the commit was made
    repo: str = GITHUB_REPO  # owner/name on GitHub

    @property
    def version(self) -> str:
        """Manifest version for code taken from this commit."""
        return f"{self.core_version}+{self.sha[:7]}"

    @property
    def where(self) -> str:
        """How error messages name the repository."""
        return "Home Assistant" if self.repo == GITHUB_REPO else self.repo


_GITHUB_PREFIXES = ("https://github.com/", "http://github.com/", "github.com/")


def normalize_repo(repo: str) -> str:
    """owner/name from what was typed or pasted; empty means core."""
    repo = repo.strip()
    for prefix in _GITHUB_PREFIXES:
        if repo.lower().startswith(prefix):
            repo = repo[len(prefix) :]
            break
    repo = repo.rstrip("/").removesuffix(".git") or GITHUB_REPO
    if not GITHUB_REPO_RE.match(repo) or ".." in repo:
        raise PinError(f"'{repo}' is not a GitHub repository; enter it as owner/name")
    return repo


async def _github_json(session: aiohttp.ClientSession, url: str, missing: str, **kwargs) -> Any:
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=30), **kwargs) as resp:
        if resp.status == 404:
            raise PinError(missing)
        if resp.status in (403, 429):
            raise PinError(
                "GitHub is rate limiting this instance (60 requests an hour without a "
                "token). Try again later."
            )
        if resp.status != 200:
            raise PinError(f"GitHub returned HTTP {resp.status} for {url}")
        return await resp.json()


def _parse_core_version(const_py: str) -> str:
    """Read __version__ out of homeassistant/const.py without executing it."""
    parts = []
    for name in _VERSION_PARTS:
        match = re.search(rf"^{name}_VERSION: Final = (.+)$", const_py, re.MULTILINE)
        if match is None:
            raise PinError("Could not read the core version at that commit")
        parts.append(match.group(1).strip().strip('"').strip("'"))
    return ".".join(parts)


async def async_resolve_git_source(
    session: aiohttp.ClientSession, ref: str, repo: str = GITHUB_REPO
) -> GitSource:
    """Pin a branch, tag or commit down to one immutable commit."""
    ref = ref.strip()
    repo = normalize_repo(repo)
    if not ref:
        raise PinError("Enter a branch, tag or commit to take the code from")

    data = await _github_json(
        session,
        f"{github_api_url(repo)}/commits/{ref}",
        f"'{ref}' is not a branch, tag or commit in {repo}",
    )
    sha = data.get("sha")
    if not sha:
        raise PinError(f"GitHub returned no commit for '{ref}'")

    async with session.get(
        f"{github_raw_url(repo)}/{sha}/homeassistant/const.py",
        timeout=aiohttp.ClientTimeout(total=30),
    ) as resp:
        if resp.status == 404:
            raise PinError(
                f"{repo} has no homeassistant/const.py at {sha[:7]}; "
                f"is it a fork of {GITHUB_REPO}?"
            )
        if resp.status != 200:
            raise PinError(f"Could not read the core version at {sha[:7]}")
        const_py = await resp.text()

    committed = (data.get("commit", {}).get("committer", {}).get("date") or "")[:10]
    return GitSource(
        ref=ref, sha=sha, core_version=_parse_core_version(const_py), date=committed, repo=repo
    )


async def async_git_component(
    session: aiohttp.ClientSession, source: GitSource, domain: str
) -> dict[str, bytes]:
    """Every file of homeassistant/components/<domain>/ at a commit, keyed by path."""
    missing = f"{source.where} at {source.ref} has no core integration '{domain}'"
    data = await _github_json(
        session,
        f"{github_api_url(source.repo)}/git/trees/{source.sha}:homeassistant/components/{domain}",
        missing,
        params={"recursive": "1"},
    )
    if data.get("truncated"):
        raise PinError(f"'{domain}' is too large for GitHub to list in one request")

    paths = [
        entry["path"]
        for entry in data.get("tree", [])
        if entry.get("type") == "blob" and "__pycache__/" not in entry.get("path", "")
    ]
    if not paths:
        raise PinError(missing)

    semaphore = asyncio.Semaphore(_MAX_CONCURRENT_BLOBS)
    raw = github_raw_url(source.repo)

    async def fetch(path: str) -> tuple[str, bytes]:
        url = f"{raw}/{source.sha}/homeassistant/components/{domain}/{path}"
        async with semaphore:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status != 200:
                    raise PinError(f"Could not fetch {path} at {source.sha[:7]}")
                return path, await resp.read()

    return dict(await asyncio.gather(*(fetch(path) for path in paths)))


# ---------------------------------------------------------------------------
# Migrations
#
# The one thing about a pin that is not reversible. Home Assistant stores a schema
# version on every config entry and compares it with the ConfigFlow's; when the majors
# differ it either refuses to set the integration up or runs async_migrate_entry, which
# rewrites the stored entry for good. Both numbers default to 1, so an integration that
# declares neither is still known rather than merely unread.
# ---------------------------------------------------------------------------

# Four spaces: a class attribute of the flow itself, not of a nested options flow.
_FLOW_VERSION_RE = re.compile(r"^ {4}VERSION\s*=\s*(\d+)", re.MULTILINE)
_FLOW_MINOR_RE = re.compile(r"^ {4}MINOR_VERSION\s*=\s*(\d+)", re.MULTILINE)

_MIGRATION_MARKERS = {
    # The component-level hook Home Assistant calls to move a config entry forward.
    "config_entry": re.compile(rb"\basync_migrate_entry\b"),
    # Bulk rewrites of entity unique ids. Plain async_update_entity is left out: renames
    # and device classes use it far more often than migrations do.
    "unique_id": re.compile(rb"\basync_migrate_entries\b|\basync_migrate_entity_entry\b"),
}


def config_entry_schema(config_flow_py: str) -> tuple[int, int]:
    """The (VERSION, MINOR_VERSION) a config flow declares. Both default to 1."""
    major = _FLOW_VERSION_RE.search(config_flow_py)
    minor = _FLOW_MINOR_RE.search(config_flow_py)
    return (int(major.group(1)) if major else 1, int(minor.group(1)) if minor else 1)


def migration_markers(files: dict[str, bytes]) -> dict[str, bool]:
    """Which kinds of migration code appear anywhere in a set of source files."""
    blob = b"\n".join(files.values())
    return {name: bool(rx.search(blob)) for name, rx in _MIGRATION_MARKERS.items()}


# ---------------------------------------------------------------------------
# Comparing a release against the running code
#
# A wheel is a zip, and a zip's central directory carries the CRC32 and size of
# every member. Range-fetching that directory -- under a tenth of the file -- is
# enough to say exactly which files of an integration differ, without pulling the
# 50 MB body. pip extracts wheel members verbatim, so the CRC32 of an installed
# core file equals the one recorded in the wheel it came from.
# ---------------------------------------------------------------------------

_EOCD_SIG = b"PK\x05\x06"
_ZIP64_EOCD_SIG = b"PK\x06\x06"
_CD_ENTRY_SIG = b"PK\x01\x02"
_TAIL_BYTES = 1 << 20  # enough for the end-of-directory records plus any comment


@dataclass
class ZipEntry:
    """One central directory record: enough to compare a file, or to go and read it."""

    crc: int
    size: int
    compressed_size: int
    method: int
    offset: int  # where this member's local header starts in the archive


def parse_central_directory(data: bytes) -> dict[str, ZipEntry]:
    """Map member name -> ZipEntry from raw central directory bytes.

    Accepts a whole zip as well: parsing starts at the first entry signature.
    """
    entries: dict[str, ZipEntry] = {}
    pos = data.find(_CD_ENTRY_SIG)
    if pos < 0:
        return entries
    while pos + 46 <= len(data) and data[pos : pos + 4] == _CD_ENTRY_SIG:
        method = struct.unpack("<H", data[pos + 10 : pos + 12])[0]
        crc, compressed, size, name_len, extra_len, comment_len = struct.unpack(
            "<IIIHHH", data[pos + 16 : pos + 34]
        )
        offset = struct.unpack("<I", data[pos + 42 : pos + 46])[0]
        name = data[pos + 46 : pos + 46 + name_len].decode("utf-8", "replace")
        entries[name] = ZipEntry(crc, size, compressed, method, offset)
        pos += 46 + name_len + extra_len + comment_len
    return entries


def _locate_central_directory(tail: bytes, total_size: int) -> tuple[int, int]:
    """Return (offset, size) of the central directory, reading the end-of-archive records."""
    eocd = tail.rfind(_EOCD_SIG)
    if eocd < 0:
        raise PinError("Wheel is not a readable zip archive")
    cd_size, cd_offset = struct.unpack("<II", tail[eocd + 12 : eocd + 20])

    # Zip64 archives park the real values in a separate record and leave 0xFFFF.. here.
    if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        zip64 = tail.rfind(_ZIP64_EOCD_SIG)
        if zip64 < 0:
            raise PinError("Wheel needs a zip64 directory that is not present")
        cd_size, cd_offset = struct.unpack("<QQ", tail[zip64 + 40 : zip64 + 56])

    if cd_offset + cd_size > total_size:
        raise PinError("Wheel central directory is out of bounds")
    return cd_offset, cd_size


async def _fetch_range(session: aiohttp.ClientSession, url: str, start: int, end: int) -> bytes:
    """Return bytes [start, end] of a URL, tolerating a server that ignores Range."""
    async with session.get(
        url, headers={"Range": f"bytes={start}-{end}"}, timeout=aiohttp.ClientTimeout(total=120)
    ) as resp:
        status = resp.status
        if status not in (200, 206):
            raise PinError(f"Range request failed with HTTP {status}")
        data = await resp.read()
    if status == 200 and len(data) > end - start + 1:
        return data[start : end + 1]
    return data


async def async_central_directory(
    session: aiohttp.ClientSession, wheel: WheelInfo
) -> dict[str, ZipEntry]:
    """Every member of a wheel, read from its index rather than its contents."""
    tail_start = max(0, wheel.size - _TAIL_BYTES)
    tail = await _fetch_range(session, wheel.url, tail_start, wheel.size - 1)
    offset, size = _locate_central_directory(tail, wheel.size)

    if offset >= tail_start:
        directory = tail[offset - tail_start : offset - tail_start + size]
    else:
        directory = await _fetch_range(session, wheel.url, offset, offset + size - 1)
    return parse_central_directory(directory)


def component_digest(entries: dict[str, ZipEntry], domain: str) -> dict[str, tuple[int, int]]:
    """Narrow a wheel's index to one integration, in the shape comparisons use."""
    prefix = f"homeassistant/components/{domain}/"
    return {
        name[len(prefix) :]: (entry.crc, entry.size)
        for name, entry in entries.items()
        if name.startswith(prefix) and not name.endswith("/") and "__pycache__/" not in name
    }


async def async_component_entries(
    session: aiohttp.ClientSession, wheel: WheelInfo, domain: str
) -> dict[str, tuple[int, int]]:
    """Digest of homeassistant/components/<domain>/ inside a wheel, without downloading it."""
    return component_digest(await async_central_directory(session, wheel), domain)


async def async_read_member(
    session: aiohttp.ClientSession, wheel: WheelInfo, entry: ZipEntry
) -> bytes:
    """Pull one file out of a wheel, using the offset its index recorded."""
    header = await _fetch_range(session, wheel.url, entry.offset, entry.offset + 29)
    # The local header repeats the name and may carry different extra bytes than the
    # central directory did, so its own lengths are the ones that locate the data.
    name_len, extra_len = struct.unpack("<HH", header[26:30])
    start = entry.offset + 30 + name_len + extra_len
    data = await _fetch_range(session, wheel.url, start, start + entry.compressed_size - 1)
    if entry.method == 8:
        return zlib.decompressobj(-zlib.MAX_WBITS).decompress(data)
    return data


async def async_read_entries(
    session: aiohttp.ClientSession,
    wheel: WheelInfo,
    entries: dict[str, ZipEntry],
    domain: str,
    names: list[str],
) -> dict[str, bytes]:
    """Read named files of one integration from an already-parsed index."""
    prefix = f"homeassistant/components/{domain}/"
    found = {}
    for name in names:
        entry = entries.get(prefix + name)
        if entry is not None:
            found[name] = await async_read_member(session, wheel, entry)
    return found


async def async_read_wheel_files(
    session: aiohttp.ClientSession, wheel: WheelInfo, domain: str, names: list[str]
) -> dict[str, bytes]:
    """Read named files of one integration out of a wheel. Missing names are skipped."""
    entries = await async_central_directory(session, wheel)
    return await async_read_entries(session, wheel, entries, domain, names)


def digest_files(files: dict[str, bytes]) -> dict[str, tuple[int, int]]:
    """Same digest shape as a wheel's central directory, for files already in hand."""
    return {rel: (zlib.crc32(data), len(data)) for rel, data in files.items()}


def local_component_digest(path: Path, ignore: set[str] | None = None) -> dict[str, tuple[int, int]]:
    """Same digest shape, computed over an integration directory on disk.

    A pin's alias shim is left out, so a pin digests the same as the code it came from.
    """
    ignore = (ignore or set()) | {alias.SHIM_FILE}
    digest: dict[str, tuple[int, int]] = {}
    for file in path.rglob("*"):
        if not file.is_file() or "__pycache__" in file.parts:
            continue
        rel = file.relative_to(path).as_posix()
        if rel in ignore:
            continue
        try:
            data = file.read_bytes()
        except OSError:
            continue
        if rel == "__init__.py":
            data = alias.strip(data)
        digest[rel] = (zlib.crc32(data), len(data))
    return digest


def compare_digests(
    base: dict[str, tuple[int, int]], candidate: dict[str, tuple[int, int]]
) -> dict[str, Any]:
    """What the candidate changes relative to the base."""
    added = sorted(set(candidate) - set(base))
    removed = sorted(set(base) - set(candidate))
    shared = set(base) & set(candidate)
    changed = sorted(name for name in shared if base[name] != candidate[name])
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": len(shared) - len(changed),
    }


# ---------------------------------------------------------------------------
# Filesystem (blocking; run in executor)
# ---------------------------------------------------------------------------


def custom_components_dir(config_dir: str) -> Path:
    return Path(config_dir) / "custom_components"


def retired_dir(config_dir: str) -> Path:
    return Path(config_dir) / RETIRED_DIRNAME


def core_components_dir() -> Path:
    import homeassistant.components as components

    return Path(components.__path__[0])


def list_core_domains() -> list[str]:
    root = core_components_dir()
    return sorted(
        p.name for p in root.iterdir() if p.is_dir() and (p / "manifest.json").is_file()
    )


def core_dependents() -> dict[str, list[str]]:
    """Map each core domain to the core integrations that depend on it, transitively.

    Manifest edges only go one level deep, but risk does not: nothing declares
    `bluetooth` except a handful of integrations, while dozens reach it through
    `bluetooth_adapters`. Following the graph is what makes the count mean something.
    """
    root = core_components_dir()
    deps: dict[str, set[str]] = {}
    for path in root.iterdir():
        if not path.is_dir():
            continue
        manifest = read_manifest(path)
        if manifest is None:
            continue
        deps[path.name] = set(manifest.get("dependencies", [])) | set(
            manifest.get("after_dependencies", [])
        )

    dependents: dict[str, set[str]] = {}
    for domain, direct in deps.items():
        reached: set[str] = set()
        stack = list(direct)
        while stack:
            dep = stack.pop()
            if dep in reached:
                continue
            reached.add(dep)
            stack.extend(deps.get(dep, ()))
        reached.discard(domain)  # dependency cycles must not make a domain depend on itself
        for dep in reached:
            dependents.setdefault(dep, set()).add(domain)
    return {domain: sorted(names) for domain, names in dependents.items()}


def read_manifest(path: Path) -> dict[str, Any] | None:
    manifest = path / "manifest.json"
    if not manifest.is_file():
        return None
    try:
        return json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_marker(path: Path) -> dict[str, Any] | None:
    marker = path / MARKER_FILE
    if not marker.is_file():
        return None
    try:
        return json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def marker_matches(marker: dict[str, Any] | None, pinned_version: str) -> bool:
    """Whether a directory's marker says it is the code a pin at this version wrote."""
    return (
        marker is not None
        and marker.get("managed_by") == "integration_pins"
        and marker.get("pinned_version") == pinned_version
    )


def core_requirements(domain: str) -> list[str]:
    manifest = read_manifest(core_components_dir() / domain)
    return list(manifest.get("requirements", [])) if manifest else []


def make_download_dir(config_dir: str) -> Path:
    """A scratch directory for a wheel, next to where its contents are going.

    Not /tmp: Home Assistant OS mounts it as a tmpfs, so a 30-50 MB wheel there is 30-50 MB
    of RAM on a small box.
    """
    return Path(tempfile.mkdtemp(prefix=".integration_pins.", dir=config_dir))


def remove_download_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _write_into(staging: Path, rel: str, data: bytes) -> None:
    out = staging / rel
    if not out.resolve().is_relative_to(staging.resolve()):
        raise PinError("Refusing to write a path outside the target directory")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)


def _finalize(
    staging: Path,
    domain: str,
    version: str,
    core_version: str,
    marker_extra: dict[str, Any] | None,
    with_alias: bool = True,
) -> None:
    manifest_path = staging / "manifest.json"
    if not manifest_path.is_file():
        raise PinError(f"No manifest.json in the '{domain}' code that was fetched")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # Custom integrations must declare a version; core manifests don't.
    manifest["version"] = version
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if with_alias:
        install_alias(staging)
    write_marker(staging, domain, version, core_version, marker_extra)


def install_alias(path: Path) -> None:
    """Make integrations that import homeassistant.components.<domain> get this code."""
    init = path / "__init__.py"
    # Bytes in and out, so the line endings and encoding of the rest are left exactly as is.
    source = init.read_bytes().decode("utf-8", "surrogateescape") if init.is_file() else ""
    init.write_bytes(alias.inject(source).encode("utf-8", "surrogateescape"))
    (path / alias.SHIM_FILE).write_text(alias.SHIM_SOURCE, encoding="utf-8")


def _atomic_install(domain: str, config_dir: str, populate) -> Path:
    """Build the override in a sibling directory and swap it in.

    A failed fetch or a bad path must never leave a half-written override behind.
    """
    target = custom_components_dir(config_dir) / domain
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{domain}.", dir=target.parent))
    try:
        populate(staging)
        if target.exists():
            _retire(target, config_dir, f"{domain}-replaced")
        os.replace(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return target


def install_component(
    files: dict[str, bytes],
    domain: str,
    version: str,
    config_dir: str,
    core_version: str,
    marker_extra: dict[str, Any] | None = None,
    with_alias: bool = True,
) -> Path:
    """Install already-fetched files as custom_components/<domain>.

    `with_alias` False leaves out the shim that hands the pin to importers of the bundled
    name: a no-op has nothing for them, and they are better off with the bundled modules.
    """

    def populate(staging: Path) -> None:
        for rel, data in files.items():
            _write_into(staging, rel, data)
        _finalize(staging, domain, version, core_version, marker_extra, with_alias)

    return _atomic_install(domain, config_dir, populate)


def extract_component(
    wheel_path: Path, domain: str, version: str, config_dir: str, core_version: str
) -> Path:
    """Extract homeassistant/components/<domain>/ from a wheel into custom_components."""
    prefix = f"homeassistant/components/{domain}/"

    def populate(staging: Path) -> None:
        with zipfile.ZipFile(wheel_path) as zf:
            members = [m for m in zf.namelist() if m.startswith(prefix) and not m.endswith("/")]
            if not members:
                raise PinError(f"Home Assistant {version} has no core integration '{domain}'")
            for member in members:
                rel = member[len(prefix) :]
                if rel.startswith("__pycache__/") or "/__pycache__/" in rel:
                    continue
                out = staging / rel
                if not out.resolve().is_relative_to(staging.resolve()):
                    raise PinError("Refusing to write a path outside the target directory")
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        _finalize(staging, domain, version, core_version, None)

    return _atomic_install(domain, config_dir, populate)


def write_marker(
    path: Path,
    domain: str,
    version: str,
    core_version: str,
    extra: dict[str, Any] | None = None,
) -> None:
    from homeassistant.util import dt as dt_util

    (path / MARKER_FILE).write_text(
        json.dumps(
            {
                "domain": domain,
                "pinned_version": version,
                "core_at_pin": core_version,
                "created": dt_util.utcnow().isoformat(),
                "managed_by": "integration_pins",
                **(extra or {}),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _retire(path: Path, config_dir: str, label: str) -> Path:
    from homeassistant.util import dt as dt_util

    dest_root = retired_dir(config_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    stamp = dt_util.utcnow().strftime("%Y%m%dT%H%M%SZ")
    dest = dest_root / f"{label}-{stamp}"
    shutil.move(str(path), str(dest))
    return dest


def remove_override(
    domain: str, pinned_version: str, config_dir: str, retire: bool = True
) -> tuple[str, Path | None]:
    """Take an override out of custom_components if it is still the code this pin wrote.

    Returns what happened (one of the OVERRIDE_* values) and the retired path, if kept. A
    directory whose marker does not match was put there by something else -- HACS, a
    manual copy -- and is neither deleted nor moved.
    """
    target = custom_components_dir(config_dir) / domain
    if not target.exists():
        return OVERRIDE_ABSENT, None
    if not marker_matches(read_marker(target), pinned_version):
        return OVERRIDE_LEFT, None
    if not retire:
        shutil.rmtree(target)
        return OVERRIDE_DELETED, None
    return OVERRIDE_RETIRED, _retire(target, config_dir, f"{domain}-{pinned_version}")


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def list_retired(config_dir: str) -> list[dict[str, Any]]:
    root = retired_dir(config_dir)
    if not root.is_dir():
        return []
    entries = []
    for path in root.iterdir():
        if not path.is_dir():
            continue
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        entries.append({"name": path.name, "bytes": _dir_size(path), "modified": modified})
    entries.sort(key=lambda e: e["modified"], reverse=True)
    return entries


def _retired_path(config_dir: str, name: str) -> Path:
    """Resolve a retired entry by name, refusing anything that leaves the folder."""
    root = retired_dir(config_dir).resolve()
    candidate = (root / name).resolve()
    if candidate.parent != root or not candidate.is_dir():
        raise PinError(f"'{name}' is not a retired override")
    return candidate


def delete_retired(config_dir: str, name: str) -> None:
    shutil.rmtree(_retired_path(config_dir, name))


def clear_retired(config_dir: str) -> int:
    """Delete every retired copy: the directories list_retired shows, and nothing else."""
    root = retired_dir(config_dir)
    if not root.is_dir():
        return 0
    removed = 0
    for path in list(root.iterdir()):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
            removed += 1
    return removed


def inspect_override(domain: str, config_dir: str) -> dict[str, Any]:
    """Describe what is currently sitting in custom_components/<domain>."""
    path = custom_components_dir(config_dir) / domain
    if not path.is_dir():
        return {"present": False}
    manifest = read_manifest(path) or {}
    return {
        "present": True,
        "marker": read_marker(path),
        "alias": (path / alias.SHIM_FILE).is_file(),
        "manifest_version": manifest.get("version"),
        "requirements": list(manifest.get("requirements", [])),
        "core_requirements": core_requirements(domain),
    }


def list_unmanaged_overrides(config_dir: str, managed: set[str]) -> list[dict[str, Any]]:
    """Custom components that shadow a core domain but are not pinned by us."""
    ccdir = custom_components_dir(config_dir)
    if not ccdir.is_dir():
        return []
    core = set(list_core_domains())
    result: list[dict[str, Any]] = []
    for path in sorted(ccdir.iterdir()):
        if not path.is_dir() or path.name in managed or path.name not in core:
            continue
        manifest = read_manifest(path)
        if manifest is None:
            continue
        result.append(
            {
                "domain": path.name,
                "manifest_version": manifest.get("version"),
                "marker": read_marker(path),
            }
        )
    return result
