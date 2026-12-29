import type { ProviderModelInfo } from "../api/types";

export function supportsImageInput(
  provider: string,
  configuredModelName: string,
  models: ProviderModelInfo[]
): boolean {
  // Steerable ignores the configured identifier and exposes the canonical "steerable" model.
  const modelName = provider === "steerable" ? "steerable" : configuredModelName;
  return Boolean(
    modelName &&
      models.some(
        (model) =>
          model.name === modelName && model.modalities?.input?.includes("image")
      )
  );
}
