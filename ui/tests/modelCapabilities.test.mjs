import assert from "node:assert/strict";
import test, { after, before } from "node:test";

import { cleanupModules, loadModule } from "./helpers/loadModule.mjs";

let supportsImageInput;

before(async () => {
  ({ supportsImageInput } = await loadModule("utils/modelCapabilities.ts"));
});

after(async () => {
  await cleanupModules();
});

test("image capability matches catalog model names for named providers", () => {
  const models = [
    { name: "some-model", modalities: { input: ["text", "image"] } },
  ];

  assert.equal(supportsImageInput("openrouter", "some-model", models), true);
  assert.equal(supportsImageInput("openrouter", "other-model", models), false);
  assert.equal(
    supportsImageInput("openrouter", "gpt-6-luna", [
      { name: "openai/gpt-6-luna", modalities: { input: ["text", "image"] } },
    ]),
    true
  );
});

test("image capability uses Steerable's canonical advertised catalog model", () => {
  const models = [
    {
      name: "steerable",
      modalities: {
        input: ["text", "image", "audio", "video", "file"],
      },
    },
  ];

  assert.equal(supportsImageInput("steerable", "steerable-model", models), true);
  assert.equal(supportsImageInput("steerable", "custom", []), false);
  assert.equal(
    supportsImageInput("steerable", "custom", [
      { name: "steerable", modalities: { input: ["text"] } },
    ]),
    false
  );
});
