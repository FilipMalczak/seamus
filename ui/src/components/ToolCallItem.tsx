import { useEffect, useState } from "react";
import {
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Globe,
  Loader2,
  Pause,
  Wrench,
  XCircle,
} from "lucide-react";
import type { SubagentRun, ToolCallRecord } from "../api/types";
import { formatBubbleTime, formatFullDate } from "../utils/sequence";
import { MarkdownRenderer } from "./MarkdownRenderer";
import { ReasoningBlock } from "./MessageItem";

function SubagentStatusBadge({ status }: { status: SubagentRun["status"] }) {
  if (status === "wip") {
    return (
      <span className="badge-tool-running" title="Subagent still running">
        <Loader2 className="size-2.5 animate-spin" />
        <span>WIP</span>
      </span>
    );
  }
  if (status === "error") {
    return (
      <span className="badge-tool-error" title="Subagent failed">
        <XCircle className="size-2.5" />
        <span>Failed</span>
      </span>
    );
  }
  return (
    <span className="badge-tool-complete" title="Subagent finished">
      <CheckCircle2 className="size-2.5" />
      <span>Done</span>
    </span>
  );
}

export function SubagentBlock({
  run,
  showReasoning = true,
  showToolCalls = true,
}: {
  run: SubagentRun;
  showReasoning?: boolean;
  showToolCalls?: boolean;
}) {
  const [isOpen, setIsOpen] = useState<boolean>(run.status === "wip");

  return (
    <div className="subagent-block">
      <button
        type="button"
        className="subagent-header"
        onClick={() => setIsOpen((prev) => !prev)}
        title="Toggle subagent details"
      >
        <Bot className="size-3.5 text-violet-400" />
        <span className="subagent-name">{run.name}</span>
        <SubagentStatusBadge status={run.status} />
        {run.subagentRunId && (
          <span className="part-timestamp">{run.subagentRunId.slice(0, 8)}</span>
        )}
        {isOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
      </button>
      {isOpen && (
        <div className="subagent-body">
          {run.description && <p className="subagent-description">{run.description}</p>}
          {run.parts.map((part) => {
            if (part.type === "reasoning") {
              if (!showReasoning) return null;
              return (
                <ReasoningBlock
                  key={part.id}
                  content={part.content}
                  isStreaming={part.isStreaming}
                  timestamp={part.timestamp}
                />
              );
            }
            if (part.type === "tool_call") {
              if (!showToolCalls) return null;
              return (
                <ToolCallItem
                  key={part.id}
                  toolCall={part.toolCall}
                  showSubagents={false}
                  showReasoning={showReasoning}
                  showToolCalls={showToolCalls}
                />
              );
            }
            if (part.type === "text") {
              if (!part.content.trim()) return null;
              return (
                <MarkdownRenderer
                  key={part.id}
                  content={part.content}
                  variant="assistant"
                />
              );
            }
            return null;
          })}
          {run.error && (
            <div className="tool-block">
              <span className="tool-label">Error:</span>
              <pre className="code-block">{run.error}</pre>
            </div>
          )}
          {run.result && (
            <div className="tool-block">
              <span className="tool-label">Subagent Result:</span>
              <pre className="code-block">{run.result}</pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function ToolCallItem({
  toolCall,
  sequenceIndex,
  isPaused = false,
  showSubagents = true,
  showReasoning = true,
  showToolCalls = true,
}: {
  toolCall: ToolCallRecord;
  sequenceIndex?: number;
  isPaused?: boolean;
  showSubagents?: boolean;
  showReasoning?: boolean;
  showToolCalls?: boolean;
}) {
  const rawStatus =
    toolCall.subagent?.status === "wip"
      ? "wip"
      : toolCall.subagent?.status === "error"
        ? "error"
        : toolCall.status || (toolCall.result !== undefined ? "done" : "pending");
  const status =
    isPaused && (rawStatus === "wip" || rawStatus === "pending") ? "paused" : rawStatus;
  const isDone = status === "done" || status === "error";

  const [userToggled, setUserToggled] = useState<boolean>(false);
  const [isOpen, setIsOpen] = useState<boolean>(!isDone);

  // Auto-collapse when tool execution completes (unless user manually toggled)
  useEffect(() => {
    if (!userToggled) {
      setIsOpen(!isDone);
    }
  }, [isDone, userToggled]);

  const hasArgs =
    (toolCall.args &&
      (typeof toolCall.args === "string"
        ? toolCall.args.trim().length > 0
        : Object.keys(toolCall.args).length > 0)) ||
    Boolean(toolCall.rawArgs && toolCall.rawArgs.trim().length > 0);
  const hasResult = toolCall.result !== undefined;

  const renderBadge = () => {
    switch (status) {
      case "pending":
        return (
          <span className="badge-tool-pending" title="Tool call arguments preparing">
            <Clock className="size-2.5" />
            <span>Pending</span>
          </span>
        );
      case "wip":
        return (
          <span className="badge-tool-running" title="Tool executing in sandbox/backend">
            <Loader2 className="size-2.5 animate-spin" />
            <span>WIP</span>
          </span>
        );
      case "paused":
        return (
          <span
            className="badge-tool-paused"
            title="Tool execution paused (will run after resuming)"
          >
            <Pause className="size-2.5" />
            <span>Paused</span>
          </span>
        );
      case "done":
        return (
          <span className="badge-tool-complete" title="Tool execution completed">
            <CheckCircle2 className="size-2.5" />
            <span>Done</span>
          </span>
        );
      case "error":
        return (
          <span className="badge-tool-error" title="Tool execution encountered an error">
            <XCircle className="size-2.5" />
            <span>Failed</span>
          </span>
        );
      default:
        return (
          <span className="badge-tool-pending">
            <span>{status}</span>
          </span>
        );
    }
  };

  return (
    <div className="tool-card">
      <button
        type="button"
        className="tool-card-header"
        onClick={() => {
          setUserToggled(true);
          setIsOpen((prev) => !prev);
        }}
        title="Toggle tool execution details"
      >
        <div className="tool-card-title">
          {sequenceIndex !== undefined && (
            <span
              className="bubble-sequence-badge"
              title={`Step #${sequenceIndex} in sequence`}
            >
              #{sequenceIndex}
            </span>
          )}
          {toolCall.name === "web_search" || toolCall.name === "fetch_web_page" ? (
            <Globe className="size-3.5 text-emerald-400" />
          ) : (
            <Wrench className="size-3.5 text-amber-400" />
          )}
          <span className="tool-name">{toolCall.name}</span>
          {renderBadge()}
          {toolCall.timestamp && (
            <span
              className="part-timestamp"
              title={formatFullDate(toolCall.timestamp)}
            >
              {formatBubbleTime(toolCall.timestamp)}
            </span>
          )}
        </div>
        {isOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
      </button>

      {isOpen && (
        <div className="tool-card-body">
          {toolCall.subagent && showSubagents && (
            <SubagentBlock
              run={toolCall.subagent}
              showReasoning={showReasoning}
              showToolCalls={showToolCalls}
            />
          )}
          {hasArgs && (
            <div className="tool-block">
              <span className="tool-label">Input Arguments:</span>
              <pre className="code-block">
                {typeof toolCall.args === "object" && toolCall.args !== null
                  ? JSON.stringify(toolCall.args, null, 2)
                  : toolCall.rawArgs || String(toolCall.args)}
              </pre>
            </div>
          )}
          {toolCall.outputProgress && (toolCall.outputProgress.stdout || toolCall.outputProgress.stderr) && (
            <>
              {toolCall.outputProgress.stdout && (
                <div className="tool-block">
                  <span className="tool-label">Live stdout:</span>
                  <pre className="code-block">{toolCall.outputProgress.stdout}</pre>
                </div>
              )}
              {toolCall.outputProgress.stderr && (
                <div className="tool-block">
                  <span className="tool-label">Live stderr:</span>
                  <pre className="code-block">{toolCall.outputProgress.stderr}</pre>
                </div>
              )}
            </>
          )}
          {hasResult && (
            <div className="tool-block">
              <span className="tool-label">Result Output:</span>
              <pre className="code-block">
                {typeof toolCall.result === "string"
                  ? toolCall.result
                  : JSON.stringify(toolCall.result, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
