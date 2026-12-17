import { useState } from "react";
import { ChevronDown, ChevronRight, Cpu } from "lucide-react";

import type { DaemonMessageInfo } from "../api/types";
import { MarkdownRenderer } from "./MarkdownRenderer";

/**
 * Collapsed card for a background daemon's model answer.
 *
 * Daemons (naming, prompt prep, supervision, health judge) produce answers the
 * user previously could not audit. The card is deliberately read-only: no
 * branch/retry actions, because a daemon answer is not a conversation turn.
 */
export function DaemonMessageBlock({
  info,
  text,
}: {
  info: DaemonMessageInfo;
  text: string;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const [isPromptOpen, setIsPromptOpen] = useState(false);
  const [isReasoningOpen, setIsReasoningOpen] = useState(false);
  const cleanText = (text || "").trim();
  const hasReasoning = info.reasoning !== null && info.reasoning !== undefined;
  const cleanPrompt = (info.prompt || "").trim();

  // Daemon payloads are usually prose, but health-judge answers are JSON: a raw
  // <pre> keeps the structure readable instead of flattening it into a paragraph.
  let prettyJson: string | null = null;
  if (cleanText.startsWith("{") || cleanText.startsWith("[")) {
    try {
      prettyJson = JSON.stringify(JSON.parse(cleanText), null, 2);
    } catch {
      prettyJson = null;
    }
  }

  const meta = [info.name, info.model].filter(Boolean).join(" · ");

  return (
    <div className="daemon-message-card">
      <button
        type="button"
        className="daemon-card-header"
        onClick={() => setIsOpen((prev) => !prev)}
        title="Toggle daemon answer details"
      >
        <div className="daemon-card-title">
          <Cpu className="size-3.5 text-emerald-400 shrink-0" />
          <span className="daemon-badge">{info.label}</span>
          {meta && <span className="daemon-meta">{meta}</span>}
        </div>
        {isOpen ? (
          <ChevronDown className="size-3.5 text-zinc-400 shrink-0" />
        ) : (
          <ChevronRight className="size-3.5 text-zinc-400 shrink-0" />
        )}
      </button>
      {isOpen && (
        <div className="daemon-card-body">
          {hasReasoning && (
            <div className="daemon-reasoning-card">
              <button
                type="button"
                className="daemon-reasoning-header"
                onClick={() => setIsReasoningOpen((prev) => !prev)}
                title="Toggle daemon reasoning"
              >
                <span>Reasoning</span>
                {isReasoningOpen ? (
                  <ChevronDown className="size-3.5 text-zinc-400 shrink-0" />
                ) : (
                  <ChevronRight className="size-3.5 text-zinc-400 shrink-0" />
                )}
              </button>
              {isReasoningOpen && (
                <div className="daemon-reasoning-text">{info.reasoning}</div>
              )}
            </div>
          )}
          {cleanPrompt && (
            <div className="daemon-prompt-card">
              <button
                type="button"
                className="daemon-prompt-header"
                onClick={() => setIsPromptOpen((prev) => !prev)}
                title="Toggle daemon prefill prompt"
              >
                <span>Prompt (prefill)</span>
                {isPromptOpen ? (
                  <ChevronDown className="size-3.5 text-zinc-400 shrink-0" />
                ) : (
                  <ChevronRight className="size-3.5 text-zinc-400 shrink-0" />
                )}
              </button>
              {isPromptOpen && (
                <pre className="daemon-prompt-text">{cleanPrompt}</pre>
              )}
            </div>
          )}
          {prettyJson !== null ? (
            <pre className="daemon-json">{prettyJson}</pre>
          ) : (
            <MarkdownRenderer content={cleanText} variant="assistant" />
          )}
        </div>
      )}
    </div>
  );
}
