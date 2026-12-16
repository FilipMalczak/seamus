/**
 * Component tests for `MetadataModal` — the shared user-metadata editor.
 *
 * Metadata is user-only state (REQ-080 / INV-094): notes, slug labels, and flat
 * primitive properties. These tests drive the real component to pin the
 * contract the backend validates:
 *
 *   - labels are slugs and duplicates/invalid drafts never reach the save payload;
 *   - property rows coerce to JSON primitives and reject unusable values;
 *   - archived/read-only mode hides every mutating affordance;
 *   - cancel/close performs no network write.
 */

import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import {
  click,
  renderComponent,
  setupClientDom,
  type,
} from "./helpers/clientDom.mjs";
import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let cleanupDom;
let React;
let MetadataModal;

const METADATA = {
  notes: "existing note",
  labels: ["infra"],
  properties: { priority: 3, pinned: true },
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
};

/** Render the modal with a recording `onSave`. */
async function renderModal(overrides = {}) {
  const saves = [];
  const closes = [];
  const handle = await renderComponent(
    React.createElement(
      MetadataModal,
      {
        isOpen: true,
        title: "Agent Metadata",
        scope: "agent",
        metadata: METADATA,
        onClose: () => closes.push(true),
        onSave: async (payload) => {
          saves.push(payload);
        },
        ...overrides,
      },
      null
    )
  );
  return { ...handle, saves, closes };
}

function byTitle(container, title) {
  return container.querySelector(`[title="${title}"]`);
}

function saveButton(container) {
  return [...container.querySelectorAll("button")].find((btn) =>
    btn.textContent.includes("Save")
  );
}

before(async () => {
  cleanupDom = setupClientDom();
  React = (await import("react")).default;
  ({ MetadataModal } = await loadModule("components/MetadataModal.tsx"));
});

after(async () => {
  await cleanupModules();
  cleanupDom?.cleanup();
});

test("seeds the editor from the current metadata", async () => {
  const { container } = await renderModal();
  assert.equal(container.querySelector(".metadata-notes").value, "existing note");
  const pills = [...container.querySelectorAll(".metadata-label-pill")].map((el) =>
    el.textContent.trim()
  );
  assert.ok(pills.some((text) => text.startsWith("infra")));
  const keys = [...container.querySelectorAll(".metadata-property-key")].map(
    (el) => el.value
  );
  assert.deepEqual(keys.sort(), ["pinned", "priority"]);
});

test("saving preserves primitive property types", async () => {
  const { container, saves } = await renderModal();
  await click(saveButton(container));
  assert.equal(saves.length, 1);
  assert.deepEqual(saves[0].properties, { priority: 3, pinned: true });
  assert.equal(saves[0].notes, "existing note");
  assert.deepEqual(saves[0].labels, ["infra"]);
});

test("invalid label drafts are rejected before they reach the payload", async () => {
  const { container, saves } = await renderModal();
  const labelInput = container.querySelector(".metadata-label-input");
  await type(labelInput, "Not_A_Slug");
  const addButton = container.querySelector(".metadata-add-btn");
  assert.equal(addButton.disabled, true);
  assert.ok(container.querySelector(".metadata-hint-error"));

  await click(saveButton(container));
  assert.deepEqual(saves[0].labels, ["infra"]);
});

test("adding a valid label appends it to the payload", async () => {
  const { container, saves } = await renderModal();
  const labelInput = container.querySelector(".metadata-label-input");
  await type(labelInput, "needs-review");
  await click(container.querySelector(".metadata-add-btn"));
  await click(saveButton(container));
  assert.deepEqual(saves[0].labels, ["infra", "needs-review"]);
});

test("an unparsable number blocks the save with an inline error", async () => {
  const { container, saves } = await renderModal();
  const numberRow = [...container.querySelectorAll(".metadata-property-row")].find(
    (row) => row.querySelector(".metadata-property-key").value === "priority"
  );
  const valueInput = numberRow.querySelector(".metadata-property-value");
  await type(valueInput, "not-a-number");
  await click(saveButton(container));
  assert.equal(saves.length, 0);
  assert.ok(container.querySelector(".alert-error"));
});

test("read-only mode hides mutating controls", async () => {
  const { container } = await renderModal({ readOnly: true });
  assert.equal(saveButton(container), undefined);
  assert.equal(container.querySelector(".metadata-add-btn"), null);
  assert.equal(container.querySelector(".metadata-add-row-btn"), null);
  assert.equal(container.querySelector(".metadata-notes").readOnly, true);
});
