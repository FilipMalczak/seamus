import type { ProviderModelInfo } from "../api/types";

export function imageCapabilityModelName(
  provider: string,
  configuredModelName: string | null | undefined
): string | null {
  // Steerable does not require or use the session's model identifier.
  if (provider === "steerable") return "steerable";
  return configuredModelName?.trim() || null;
}

function supportsImages(model: ProviderModelInfo): boolean {
  return Boolean(model.modalities?.input?.includes("image"));
}

export function supportsImageInput(
  provider: string,
  configuredModelName: string,
  models: ProviderModelInfo[]
): boolean {
  const modelName = imageCapabilityModelName(provider, configuredModelName);
  if (!modelName) return false;

  const exactMatch = models.find((model) => model.name === modelName);
  if (exactMatch) return supportsImages(exactMatch);

  // Catalogs may return a namespaced ID while a session keeps its short model alias.
  const normalizedName = modelName.toLowerCase();
  const suffixMatches = models.filter((model) => {
    const catalogName = model.name.toLowerCase();
    return (
      catalogName === normalizedName ||
      catalogName.endsWith(`/${normalizedName}`) ||
      normalizedName.endsWith(`/${catalogName}`)
    );
  });
  return suffixMatches.length === 1 && supportsImages(suffixMatches[0]);
}
