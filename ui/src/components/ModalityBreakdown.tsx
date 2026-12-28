import { Bot, File, Image, Type, User, Video, Volume2, Wrench } from "lucide-react";
import type { ProviderModality, ProviderModelModalities } from "../api/types";

export const DEFAULT_MODALITIES: ProviderModelModalities = {
  input: ["text"],
  output: ["text"],
  tool_result: ["text"],
};

function renderModalityIcon(modality: ProviderModality) {
  const label = modality;
  switch (modality) {
    case "text":
      return (
        <span key={modality} className="modality-icon" title={`text`} aria-label={label}>
          <Type className="size-3" />
        </span>
      );
    case "image":
      return (
        <span key={modality} className="modality-icon" title={`image`} aria-label={label}>
          <Image className="size-3" />
        </span>
      );
    case "audio":
      return (
        <span key={modality} className="modality-icon" title={`audio`} aria-label={label}>
          <Volume2 className="size-3" />
        </span>
      );
    case "video":
      return (
        <span key={modality} className="modality-icon" title={`video`} aria-label={label}>
          <Video className="size-3" />
        </span>
      );
    case "file":
      return (
        <span key={modality} className="modality-icon" title={`file`} aria-label={label}>
          <File className="size-3" />
        </span>
      );
  }
}

interface ModalityBreakdownProps {
  modalities?: ProviderModelModalities | null;
}

export function ModalityBreakdown({ modalities }: ModalityBreakdownProps) {
  const resolved = modalities ?? DEFAULT_MODALITIES;
  const inputList = resolved.input.length > 0 ? resolved.input : (["text"] as ProviderModality[]);
  const outputList =
    resolved.output.length > 0 ? resolved.output : (["text"] as ProviderModality[]);
  const toolList =
    resolved.tool_result.length > 0 ? resolved.tool_result : (["text"] as ProviderModality[]);

  const inputTitle = `User input modalities: ${inputList.join(", ")}`;
  const outputTitle = `Model output modalities: ${outputList.join(", ")}`;
  const toolTitle = `Tool result modalities: ${toolList.join(", ")}`;

  return (
    <div className="modality-breakdown">
      <span className="modality-group" title={inputTitle} aria-label={inputTitle}>
        <User className="size-3.5 modality-dim-icon" aria-hidden="true" />
        <span className="modality-icons">{inputList.map(renderModalityIcon)}</span>
      </span>
      <span className="modality-group" title={outputTitle} aria-label={outputTitle}>
        <Bot className="size-3.5 modality-dim-icon" aria-hidden="true" />
        <span className="modality-icons">{outputList.map(renderModalityIcon)}</span>
      </span>
      <span className="modality-group" title={toolTitle} aria-label={toolTitle}>
        <Wrench className="size-3.5 modality-dim-icon" aria-hidden="true" />
        <span className="modality-icons">{toolList.map(renderModalityIcon)}</span>
      </span>
    </div>
  );
}
