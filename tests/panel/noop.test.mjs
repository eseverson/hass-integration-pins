// Disabling an integration with a no-op: `node --test tests/panel/*.test.mjs`.
import { test } from "node:test";
import assert from "node:assert/strict";

globalThis.HTMLElement = class {};
globalThis.customElements = { define() {} };
const { isNoop, statusLabel, statusHelp, defaultRange, noopWarnings, importersNote } = await import(
  "../../custom_components/integration_pins/panel/integration-pins-panel.js"
);

test("a running no-op shows as Disabled, and anything wrong with it as usual", () => {
  assert.equal(statusLabel({ source: "noop", status: "active" }), "Disabled");
  assert.match(statusHelp({ source: "noop", status: "active" }), /turned away/);
  assert.equal(statusLabel({ source: "noop", status: "pending" }), "Pending restart");
  assert.equal(statusLabel({ source: "noop", status: "out_of_range" }), "Out of range");
  assert.equal(statusLabel({ source: "pypi", status: "active" }), "Active");
  assert.equal(isNoop({ source: "git" }), false);
});

test("a no-op stays valid from the current core on; a release pin only on it", () => {
  assert.equal(defaultRange("2026.11.0"), "==2026.11.0");
  assert.equal(defaultRange("2026.11.0", true), ">=2026.11.0");
});

test("disabling warns about config entries and loaded dependents", () => {
  assert.deepEqual(noopWarnings(null), []);
  assert.deepEqual(noopWarnings({ domain: "x", config_entries: 0, loaded_dependents: [] }), []);
  const [entries, deps] = noopWarnings({
    domain: "bluetooth",
    config_entries: 2,
    loaded_dependents: ["a", "b", "c", "d", "e", "f", "g"],
  });
  assert.match(entries, /bluetooth has 2 config entries here\. They fail to set up/);
  assert.match(deps, /^7 loaded integrations depend on bluetooth \(a, b, c, d, e, f, \+1 more\)/);
  const [one] = noopWarnings({ domain: "x", config_entries: 1 });
  assert.match(one, /1 config entry here\. It fails/);
});

test("a no-op never claims to reach importers", () => {
  assert.equal(importersNote({ source: "noop", domain: "x", importers: null }), "");
});
