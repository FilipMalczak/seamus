import { Bot, Brain, Cpu, HeartPulse, MoreHorizontal, Wrench } from "lucide-react";

interface ChatStreamTogglesProps {
  showReasoning: boolean;
  showToolCalls: boolean;
  compact: boolean;
  showHealth?: boolean;
  showSubagents?: boolean;
  showDaemons?: boolean;
  onToggleReasoning: (next: boolean) => void;
  onToggleTools: (next: boolean) => void;
  onToggleCompact: (next: boolean) => void;
  onToggleHealth?: (next: boolean) => void;
  onToggleSubagents?: (next: boolean) => void;
  onToggleDaemons?: (next: boolean) => void;
}

export function ChatStreamToggles({
  showReasoning,
  showToolCalls,
  compact,
  showHealth = true,
  showSubagents = true,
  showDaemons = true,
  onToggleReasoning,
  onToggleTools,
  onToggleCompact,
  onToggleHealth,
  onToggleSubagents,
  onToggleDaemons,
}: ChatStreamTogglesProps) {
  const handleToggleReasoning = () => {
    onToggleReasoning(!showReasoning);
    if (compact) {
      onToggleCompact(false);
    }
  };

  const handleToggleTools = () => {
    onToggleTools(!showToolCalls);
    if (compact) {
      onToggleCompact(false);
    }
  };

  const compactTitle = compact
    ? "Compact stream mode on — click to restore reasoning & tool calls"
    : "Compact stream mode off (click to hide reasoning & tool calls)";

  return (
    <>
      <button
        type="button"
        className={`chat-stream-toggle toggle-compact ${compact ? "active" : "inactive"}`}
        onClick={() => onToggleCompact(!compact)}
        aria-pressed={compact}
        aria-label="Toggle compact stream mode"
        title={compactTitle}
      >
        <MoreHorizontal className="size-3.5" />
      </button>
      <div className="main-panel-tab-toggles-divider" aria-hidden="true" />
      <button
        type="button"
        className={`chat-stream-toggle toggle-reasoning ${
          compact ? "inactive" : showReasoning ? "active" : "inactive"
        }`}
        onClick={handleToggleReasoning}
        aria-pressed={compact ? false : showReasoning}
        aria-label={showReasoning ? "Hide reasoning bubbles" : "Show reasoning bubbles"}
        title={
          compact
            ? "Compact mode is on — click to show reasoning bubbles (turns compact mode off)"
            : showReasoning
              ? "Reasoning bubbles visible (click to hide)"
              : "Reasoning bubbles hidden (click to show)"
        }
      >
        <Brain className="size-3.5" />
      </button>
      <button
        type="button"
        className={`chat-stream-toggle toggle-tools ${
          compact ? "inactive" : showToolCalls ? "active" : "inactive"
        }`}
        onClick={handleToggleTools}
        aria-pressed={compact ? false : showToolCalls}
        aria-label={showToolCalls ? "Hide tool call bubbles" : "Show tool call bubbles"}
        title={
          compact
            ? "Compact mode is on — click to show tool call bubbles (turns compact mode off)"
            : showToolCalls
              ? "Tool call bubbles visible (click to hide)"
              : "Tool call bubbles hidden (click to show)"
        }
      >
        <Wrench className="size-3.5" />
      </button>
      {onToggleSubagents && (
        <button
          type="button"
          className={`chat-stream-toggle toggle-subagents ${showSubagents ? "active" : "inactive"}`}
          onClick={() => onToggleSubagents(!showSubagents)}
          aria-pressed={showSubagents}
          aria-label={
            showSubagents ? "Hide subagent work inside task cards" : "Show subagent work inside task cards"
          }
          title={
            showSubagents
              ? "Subagent runs visible inside task cards (click to hide)"
              : "Subagent runs hidden inside task cards (click to show)"
          }
        >
          <Bot className="size-3.5" />
        </button>
      )}
      {onToggleHealth && (
        <button
          type="button"
          className={`chat-stream-toggle toggle-health ${showHealth ? "active" : "inactive"}`}
          onClick={() => onToggleHealth(!showHealth)}
          aria-pressed={showHealth}
          aria-label={
            showHealth ? "Hide health triggers and fixes" : "Show health triggers and fixes"
          }
          title={
            showHealth
              ? "Session health triggers & fixes visible (click to hide)"
              : "Session health triggers & fixes hidden (click to show)"
          }
        >
          <HeartPulse className="size-3.5" />
        </button>
      )}
      {onToggleDaemons && (
        <button
          type="button"
          className={`chat-stream-toggle toggle-daemons ${showDaemons ? "active" : "inactive"}`}
          onClick={() => onToggleDaemons(!showDaemons)}
          aria-pressed={showDaemons}
          aria-label={
            showDaemons ? "Hide daemon answers" : "Show daemon answers"
          }
          title={
            showDaemons
              ? "Daemon answers visible (click to hide)"
              : "Daemon answers hidden (click to show)"
          }
        >
          <Cpu className="size-3.5" />
        </button>
      )}
    </>
  );
}
