import React, { useEffect, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Bot,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Cpu,
  FileText,
  GitFork,
  HeartPulse,
  Play,
  RotateCcw,
  ShieldAlert,
  User,
  Zap,
} from "lucide-react";
import {
  SUPERVISORY_MESSAGE_INDICATOR,
  SYNTHETIC_MESSAGE_INDICATOR,
  type ArtifactInfo,
  type AttemptTransitionInfo,
  type ChatMessage,
  type HealthEventInfo,
  type InferenceStoppedInfo,
  type MessagePart,
  type RunErrorInfo,
  type SessionBranchProvenance,
} from "../api/types";
import { CommentBlock } from "./CommentBlock";
import { formatBubbleTime, formatFullDate } from "../utils/sequence";
import { isBackendGapRegionMessage, type CompactGap } from "../utils/sequence";
import { ArtifactRenderer } from "./ArtifactRenderer";
import { DaemonMessageBlock } from "./DaemonMessageBlock";
import { MarkdownRenderer } from "./MarkdownRenderer";
import { ToolCallItem } from "./ToolCallItem";

export { formatBubbleTime, formatFullDate };
export { DaemonMessageBlock };

export function SupervisoryMessageBlock({ text }: { text: string }) {
  const [isOpen, setIsOpen] = useState(false);
  const cleanText = text
    .replace(/^<SUPERVISORY MESSAGE INDICATOR>\s*[\r\n]?/i, "")
    .trim();

  const firstLine = (cleanText.split("\n")[0] || "Supervisory directive")
    .replace(/^\*\*|\*\*$/g, "")
    .trim();
  const summary =
    firstLine.length > 90 ? firstLine.slice(0, 90) + "..." : firstLine;

  return (
    <div className="supervisory-message-card">
      <button
        type="button"
        className="supervisory-card-header"
        onClick={() => setIsOpen((prev) => !prev)}
        title="Toggle supervisory directive details"
      >
        <div className="synthetic-card-title">
          <ShieldAlert className="size-3.5 text-violet-400 shrink-0" />
          <span className="supervisory-badge">Supervisor</span>
          <span className="synthetic-summary">{summary}</span>
        </div>
        {isOpen ? (
          <ChevronDown className="size-3.5 text-zinc-400 shrink-0" />
        ) : (
          <ChevronRight className="size-3.5 text-zinc-400 shrink-0" />
        )}
      </button>
      {isOpen && (
        <div className="supervisory-card-body">
          <MarkdownRenderer content={cleanText} variant="assistant" />
        </div>
      )}
    </div>
  );
}

export function SyntheticMessageBlock({ text }: { text: string }) {
  const [isOpen, setIsOpen] = useState(false);
  const cleanText = text
    .replace(/^<SYNTHETIC MESSAGE INDICATOR>\s*[\r\n]?/i, "")
    .trim();

  let summary = cleanText.split("\n")[0] || "Synthetic event";
  const payloadMatch = cleanText.match(/^(.*?with payload:)([\s\S]*)$/i);
  let payloadPart: string | null = null;
  if (payloadMatch) {
    summary = payloadMatch[1].trim();
    payloadPart = payloadMatch[2].trim();
  } else if (cleanText.length > 80) {
    summary = cleanText.slice(0, 80) + "...";
  }

  let formattedPayload = payloadPart;
  if (payloadPart && (payloadPart.startsWith("{") || payloadPart.startsWith("["))) {
    try {
      formattedPayload = JSON.stringify(JSON.parse(payloadPart), null, 2);
    } catch {
      formattedPayload = payloadPart;
    }
  }

  return (
    <div className="synthetic-message-card">
      <button
        type="button"
        className="synthetic-card-header"
        onClick={() => setIsOpen((prev) => !prev)}
        title="Toggle event details"
      >
        <div className="synthetic-card-title">
          <Zap className="size-3.5 text-amber-400 shrink-0" />
          <span className="synthetic-badge">Event</span>
          <span className="synthetic-summary">{summary}</span>
        </div>
        {isOpen ? (
          <ChevronDown className="size-3.5 text-zinc-400 shrink-0" />
        ) : (
          <ChevronRight className="size-3.5 text-zinc-400 shrink-0" />
        )}
      </button>
      {isOpen && (
        <div className="synthetic-card-body">
          {formattedPayload ? (
            <MarkdownRenderer
              content={`\`\`\`json\n${formattedPayload}\n\`\`\``}
              variant="assistant"
            />
          ) : (
            <MarkdownRenderer content={cleanText} variant="assistant" />
          )}
        </div>
      )}
    </div>
  );
}

export function ReasoningBlock({
  content,
  isStreaming,
  timestamp,
  sequenceIndex,
}: {
  content: string;
  isStreaming?: boolean;
  timestamp?: string;
  sequenceIndex?: number;
}) {
  const [userToggled, setUserToggled] = useState<boolean>(false);
  const [isOpen, setIsOpen] = useState<boolean>(Boolean(isStreaming));

  // Auto-collapse when reasoning finishes streaming (unless user explicitly toggled)
  useEffect(() => {
    if (!userToggled) {
      setIsOpen(Boolean(isStreaming));
    }
  }, [isStreaming, userToggled]);

  const hasContent = content.trim().length > 0;
  if (!hasContent && !isStreaming) return null;

  const toggleOpen = () => {
    setUserToggled(true);
    setIsOpen((prev) => !prev);
  };

  return (
    <div className="reasoning-card">
      <div
        role="button"
        tabIndex={0}
        className="reasoning-card-header"
        onClick={toggleOpen}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            toggleOpen();
          }
        }}
        title="Toggle agent reasoning"
      >
        <div className="reasoning-card-title">
          {sequenceIndex !== undefined && (
            <span
              className="bubble-sequence-badge"
              title={`Step #${sequenceIndex} in sequence`}
            >
              #{sequenceIndex}
            </span>
          )}
          <Brain
            className={`size-3.5 text-sky-400 ${isStreaming ? "animate-pulse" : ""}`}
          />
          <span className="reasoning-label">
            {isStreaming ? "Thinking..." : "Thought process"}
          </span>
          {hasContent && <CopyBubbleButton text={content} />}
          {timestamp && (
            <span
              className="part-timestamp"
              title={formatFullDate(timestamp)}
            >
              {formatBubbleTime(timestamp)}
            </span>
          )}
        </div>
        {isOpen ? (
          <ChevronDown className="size-3.5" />
        ) : (
          <ChevronRight className="size-3.5" />
        )}
      </div>
      {isOpen && hasContent && (
        <div className="reasoning-card-body">
          <p className="reasoning-text">{content}</p>
        </div>
      )}
    </div>
  );
}

export type BranchItemType =
  | "user_message"
  | "system_event"
  | "bot_message"
  | "bot_thinking"
  | "tool_call";

export type BranchHandler = (
  targetId: string,
  position: "before" | "after",
  itemType: BranchItemType,
  text?: string
) => void;

export function BranchProvenanceSeparator({
  provenance,
  onNavigateToSession,
}: {
  provenance: SessionBranchProvenance;
  onNavigateToSession?: (sessionId: string, parentAgentId?: string | null) => void;
}) {
  const label =
    provenance.branch_position === "before"
      ? "branched before"
      : provenance.branch_position === "after"
        ? "branched after"
        : "branched from";

  const targetDisplay =
    provenance.commit_sha
      ? provenance.commit_sha.slice(0, 8)
      : provenance.parent_session_name || provenance.parent_session_id.slice(0, 8);

  return (
    <div
      className="branch-provenance-separator"
      data-testid="branch-provenance-separator"
    >
      <div className="separator-line" />
      <div className="separator-content">
        <GitFork className="size-3 text-sky-400" />
        <span className="separator-text">{label}</span>
        {onNavigateToSession ? (
          <button
            type="button"
            className="separator-link-btn"
            onClick={() =>
              onNavigateToSession(
                provenance.parent_session_id,
                provenance.parent_agent_id ?? null
              )
            }
            title={`Navigate to parent session: ${provenance.parent_session_name || provenance.parent_session_id}${provenance.commit_sha ? ` (commit ${provenance.commit_sha})` : ""}`}
          >
            {targetDisplay}
          </button>
        ) : (
          <span className="separator-name">
            {targetDisplay}
          </span>
        )}
      </div>
      <div className="separator-line" />
    </div>
  );
}

export type HiddenContentPixelKind = "reasoning" | "tool" | "omitted";

export type HiddenContentInfo = {
  reasoningCount: number;
  toolCount: number;
  pixels: HiddenContentPixelKind[];
};

const COMPACT_PIXEL_CAP = 25;
const COMPACT_PIXEL_OMITTED_MIDDLE = 3;

function buildDisplayPixels(pixels: HiddenContentPixelKind[]): HiddenContentPixelKind[] {
  if (pixels.length <= COMPACT_PIXEL_CAP) {
    return [...pixels];
  }
  const real = COMPACT_PIXEL_CAP - COMPACT_PIXEL_OMITTED_MIDDLE;
  const head = Math.ceil(real / 2);
  return [
    ...pixels.slice(0, head),
    ...Array.from({ length: COMPACT_PIXEL_OMITTED_MIDDLE }, () => "omitted" as const),
    ...pixels.slice(-(real - head)),
  ];
}

function buildHiddenLabel(reasoningCount: number, toolCount: number): string | null {
  const segments: string[] = [];
  if (reasoningCount > 0) {
    segments.push(
      `${reasoningCount} reasoning section${reasoningCount === 1 ? "" : "s"}`
    );
  }
  if (toolCount > 0) {
    segments.push(`${toolCount} tool call${toolCount === 1 ? "" : "s"}`);
  }
  return segments.length > 0 ? segments.join(", ") : null;
}

export function CompactStreamSeparator({
  reasoningCount,
  toolCount,
  pixels,
}: {
  reasoningCount: number;
  toolCount: number;
  pixels: HiddenContentPixelKind[];
}) {
  if (reasoningCount <= 0 && toolCount <= 0) return null;

  const label = buildHiddenLabel(reasoningCount, toolCount) ?? "";
  const display = buildDisplayPixels(pixels);

  const tooltip = `Hidden in compact mode: ${label}. Turn off compact stream mode to restore bubbles.`;

  return (
    <div className="compact-stream-separator" data-testid="compact-stream-separator" title={tooltip}>
      <div className="separator-line" />
      <div className="separator-content">
        <span className="compact-pixels">
          {display.map((kind, idx) => (
            <span key={`${kind}-${idx}`} className={`compact-pixel ${kind}`} />
          ))}
        </span>
        <span className="separator-text">{label}</span>
      </div>
      <div className="separator-line" />
    </div>
  );
}

export function ToolGroupProvenanceIndicator({
  provenance,
  onNavigateToSession,
}: {
  provenance: SessionBranchProvenance;
  onNavigateToSession?: (sessionId: string, parentAgentId?: string | null) => void;
}) {
  const label =
    provenance.branch_position === "before"
      ? "branched before"
      : provenance.branch_position === "after"
        ? "branched after"
        : "branched from";

  const targetDisplay =
    provenance.commit_sha
      ? provenance.commit_sha.slice(0, 8)
      : provenance.parent_session_name || provenance.parent_session_id.slice(0, 8);

  return (
    <div
      className="tool-group-indicator-row"
      data-testid="tool-group-indicator-row"
    >
      <div className="tool-group-indicator-line" />
      <div className="tool-group-indicator-pill">
        <GitFork className="size-3 text-sky-400" />
        <span>{label}</span>
        {onNavigateToSession ? (
          <button
            type="button"
            className="separator-link-btn"
            onClick={() =>
              onNavigateToSession(
                provenance.parent_session_id,
                provenance.parent_agent_id ?? null
              )
            }
            title={`Navigate to parent session: ${provenance.parent_session_name || provenance.parent_session_id}${provenance.commit_sha ? ` (commit ${provenance.commit_sha})` : ""}`}
          >
            {targetDisplay}
          </button>
        ) : (
          <span>{targetDisplay}</span>
        )}
      </div>
    </div>
  );
}

async function copyTextToClipboard(text: string): Promise<void> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  document.execCommand("copy");
  document.body.removeChild(textarea);
}

export function CopyBubbleButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timer);
  }, [copied]);

  const handleCopy = async (e: React.MouseEvent) => {
    e.stopPropagation();
    try {
      await copyTextToClipboard(text);
      setCopied(true);
    } catch (err) {
      console.error("Failed to copy message to clipboard", err);
    }
  };

  const label = copied ? "Copied!" : "Copy markdown";
  return (
    <button
      type="button"
      className={`bubble-copy-btn${copied ? " copied" : ""}`}
      onClick={(e) => void handleCopy(e)}
      title={label}
      aria-label={label}
    >
      {copied ? (
        <Check className="size-2.5 text-emerald-400" />
      ) : (
        <Copy className="size-2.5" />
      )}
    </button>
  );
}

export function RunErrorCard({
  error,
  timestamp,
}: {
  error: RunErrorInfo;
  timestamp?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const formattedTime = formatBubbleTime(timestamp);
  const fullTimestamp = formatFullDate(timestamp);

  const handleCopy = async () => {
    const fullDiag = [
      error.errorType ? `[${error.errorType}] ${error.message}` : error.message,
      error.traceback || "",
    ]
      .filter(Boolean)
      .join("\n\n");
    try {
      await copyTextToClipboard(fullDiag);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch (err) {
      console.error("Failed to copy error diagnostics", err);
    }
  };

  return (
    <div className="chat-error-panel inline-run-error-panel" role="alert">
      <div className="chat-error-header">
        <div className="chat-error-main">
          <AlertCircle className="size-4 shrink-0 text-rose-400" />
          {error.errorType && (
            <span className="chat-error-type-badge">{error.errorType}</span>
          )}
          <span className="chat-error-message">{error.message}</span>
          {formattedTime && (
            <span className="inline-error-time" title={fullTimestamp}>
              {formattedTime}
            </span>
          )}
        </div>
        <div className="chat-error-actions">
          <button
            type="button"
            className="chat-error-action-btn"
            onClick={() => void handleCopy()}
            title="Copy full error diagnostics"
          >
            {copied ? (
              <>
                <Check className="size-3.5 text-emerald-400" />
                <span>Copied</span>
              </>
            ) : (
              <>
                <Copy className="size-3.5" />
                <span>Copy</span>
              </>
            )}
          </button>
          {error.traceback && (
            <button
              type="button"
              className="chat-error-action-btn"
              onClick={() => setExpanded((prev) => !prev)}
              title={expanded ? "Hide traceback" : "Show full stack trace"}
            >
              {expanded ? (
                <>
                  <ChevronDown className="size-3.5" />
                  <span>Hide Traceback</span>
                </>
              ) : (
                <>
                  <ChevronRight className="size-3.5" />
                  <span>Traceback</span>
                </>
              )}
            </button>
          )}
        </div>
      </div>
      {expanded && error.traceback && (
        <pre className="chat-error-traceback">{error.traceback}</pre>
      )}
    </div>
  );
}

export function InferenceStoppedSeparator({
  info,
  timestamp,
}: {
  info: InferenceStoppedInfo;
  timestamp?: string;
}) {
  const formattedTime = formatBubbleTime(timestamp);
  const fullTimestamp = formatFullDate(timestamp);
  const contextHint =
    info.lastPartKind === "tool_call"
      ? "after tool execution"
      : info.lastPartKind === "reasoning"
        ? "after reasoning"
        : "";

  return (
    <div
      className="inference-stopped-separator"
      data-run-id={info.runId || undefined}
      title={fullTimestamp || undefined}
    >
      <div className="separator-line" />
      <div className="separator-content">
        <Clock className="size-3 text-amber-400" />
        <span className="separator-text">
          Inference stopped here{contextHint ? ` ${contextHint}` : ""} without a text
          response &mdash; send a message to continue
        </span>
        {formattedTime && (
          <span className="inference-stopped-time">{formattedTime}</span>
        )}
      </div>
      <div className="separator-line" />
    </div>
  );
}

const RESPONDER_LABELS: Record<string, string> = {
  backoff_hold: "Backoff & Retry",
  evidence_note: "Guidance Injected",
  toolkit_swap: "Tool Temp-Banned",
  clean_point_reseed: "Clean-Point Reseed",
  auto_continue: "Auto-Continued",
  pause_consult: "Paused for Review",
  llm_judge: "LLM Judge",
};

const STATUS_BADGE_LABELS: Record<string, string> = {
  observed_only: "Observed",
  applied: "Applied",
  succeeded: "Succeeded",
  failed: "Failed",
  skipped_budget: "Budget Cap",
};

export function HealthEventCard({
  info,
  timestamp,
  isSessionPaused,
  onResumeSession,
  onReseedSession,
  onTurnOffHealth,
  onOpenHealthInspector,
}: {
  info: HealthEventInfo;
  timestamp?: string;
  isSessionPaused?: boolean;
  onResumeSession?: () => void;
  onReseedSession?: () => void;
  onTurnOffHealth?: () => void;
  onOpenHealthInspector?: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const formattedTime = formatBubbleTime(timestamp);
  const fullTimestamp = formatFullDate(timestamp);

  const responderLabel = info.responder
    ? RESPONDER_LABELS[info.responder] || info.responder
    : "No Action";
  const statusKey = info.interventionStatus || "observed_only";
  const statusLabel = STATUS_BADGE_LABELS[statusKey] || statusKey;
  const guidanceNote =
    typeof info.fixDetails?.guidance_note === "string" ? info.fixDetails.guidance_note : null;

  const sevIcon =
    info.severity === "critical" ? (
      <ShieldAlert className="size-3.5 text-rose-400 shrink-0" />
    ) : info.severity === "info" ? (
      <HeartPulse className="size-3.5 text-sky-400 shrink-0" />
    ) : (
      <AlertTriangle className="size-3.5 text-amber-400 shrink-0" />
    );

  return (
    <div
      className={`health-event-card severity-${info.severity} status-${statusKey}`}
      data-testid="health-event-card"
      data-signal-kind={info.signalKind}
    >
      <button
        type="button"
        className="health-event-header"
        onClick={() => setExpanded((prev) => !prev)}
        title={fullTimestamp || "Toggle health trigger and fix details"}
      >
        <div className="health-event-summary">
          {sevIcon}
          <span className="health-trigger-badge">Trigger</span>
          <span className="health-trigger-text">{info.signalSummary}</span>
          <ArrowRight className="size-3 text-zinc-500 shrink-0" />
          <span className="health-fix-badge">{responderLabel}</span>
          <span className={`health-outcome-pill outcome-${statusKey}`}>{statusLabel}</span>
          {typeof info.score === "number" && (
            <span className="health-score-chip" title="Session health score after event">
              {info.score}/100
            </span>
          )}
          {formattedTime && <span className="health-event-time">{formattedTime}</span>}
        </div>
        {expanded ? (
          <ChevronDown className="size-3.5 text-zinc-400 shrink-0" />
        ) : (
          <ChevronRight className="size-3.5 text-zinc-400 shrink-0" />
        )}
      </button>

      {expanded && (
        <div className="health-event-body">
          {info.fixSummary && (
            <div className="health-detail-row">
              <span className="health-detail-label">Fix:</span>
              <span>{info.fixSummary}</span>
            </div>
          )}
          {guidanceNote && (
            <div className="health-detail-block">
              <div className="health-detail-label">Injected Guidance:</div>
              <pre className="health-detail-pre">{guidanceNote}</pre>
            </div>
          )}
          {info.evidence && Object.keys(info.evidence).length > 0 && (
            <div className="health-detail-block">
              <div className="health-detail-label">Evidence ({info.family} / {info.signalKind}):</div>
              <pre className="health-detail-pre">
                {JSON.stringify(info.evidence, null, 2)}
              </pre>
            </div>
          )}
          {info.fixDetails && Object.keys(info.fixDetails).length > 0 && (
            <div className="health-detail-block">
              <div className="health-detail-label">Intervention Metadata:</div>
              <pre className="health-detail-pre">
                {JSON.stringify(info.fixDetails, null, 2)}
              </pre>
            </div>
          )}
          <div className="health-event-actions">
            {isSessionPaused && onResumeSession && (
              <button
                type="button"
                className="health-action-btn primary"
                onClick={onResumeSession}
              >
                <Play className="size-3" />
                <span>Resume</span>
              </button>
            )}
            {onReseedSession && (
              <button
                type="button"
                className="health-action-btn"
                onClick={onReseedSession}
              >
                <RotateCcw className="size-3" />
                <span>Reseed &amp; Retry</span>
              </button>
            )}
            {onOpenHealthInspector && (
              <button
                type="button"
                className="health-action-btn"
                onClick={onOpenHealthInspector}
              >
                <HeartPulse className="size-3" />
                <span>Health Inspector</span>
              </button>
            )}
            {onTurnOffHealth && info.mode !== "off" && (
              <button
                type="button"
                className="health-action-btn danger"
                onClick={onTurnOffHealth}
              >
                <span>Turn Health Off</span>
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function AttemptTransitionSeparator({
  transition,
  onSelectAttempt,
}: {
  transition: AttemptTransitionInfo;
  onSelectAttempt?: (attemptId: string) => void;
}) {
  const [reasonExpanded, setReasonExpanded] = useState(false);
  const fromIdx = transition.fromAttemptIndex ?? "?";
  const reason = transition.failureReason || transition.triggerReason;
  const isFailed =
    transition.fromAttemptStatus === "FAILED" || Boolean(transition.failureReason);

  let summaryText = "";
  let followUpText = "";
  if (isFailed) {
    summaryText = `Attempt #${fromIdx} failed here`;
    if (transition.trigger === "recovery") {
      followUpText = `Auto-recovered as Attempt #${transition.toAttemptIndex}`;
    } else if (transition.trigger === "retry") {
      followUpText = `Retried as Attempt #${transition.toAttemptIndex}`;
    } else if (transition.trigger === "reconfigure") {
      followUpText = `Reconfigured → Attempt #${transition.toAttemptIndex}`;
    } else {
      followUpText = `Attempt #${transition.toAttemptIndex} (${transition.trigger})`;
    }
  } else if (transition.trigger === "recovery" || transition.trigger === "retry") {
    summaryText = `Attempt #${fromIdx} forked here → Attempt #${transition.toAttemptIndex}`;
  } else if (transition.trigger === "reconfigure") {
    summaryText = `Reconfigured → Attempt #${transition.toAttemptIndex}`;
  } else {
    summaryText = `Attempt #${transition.toAttemptIndex} (${transition.trigger})`;
  }

  const isLongReason = Boolean(reason && reason.length > 120);
  const displayedReason =
    reason && isLongReason && !reasonExpanded
      ? `${reason.slice(0, 117)}...`
      : reason;

  return (
    <div
      className={`attempt-transition-separator${isFailed ? " is-failed" : ""}`}
      data-attempt-id={transition.toAttemptId}
    >
      <div className="separator-line" />
      <div className="separator-content">
        {isFailed ? (
          <AlertCircle className="size-3 text-rose-400 shrink-0" />
        ) : (
          <RotateCcw className="size-3 text-amber-400 shrink-0" />
        )}
        <span className="separator-text">{summaryText}</span>
        {transition.failureErrorType && (
          <span className="attempt-error-type-badge">
            {transition.failureErrorType}
          </span>
        )}
        {displayedReason && (
          <span className="attempt-transition-reason" title={reason || undefined}>
            · {displayedReason}
            {isLongReason && (
              <button
                type="button"
                className="attempt-reason-toggle"
                onClick={() => setReasonExpanded((prev) => !prev)}
              >
                {reasonExpanded ? "less" : "more"}
              </button>
            )}
          </span>
        )}
        {followUpText && (
          <span className="attempt-transition-followup">
            <RotateCcw className="size-3 text-amber-400 shrink-0" />
            <span>{followUpText}</span>
          </span>
        )}
        {transition.fromAttemptId && onSelectAttempt && (
          <button
            type="button"
            className="separator-link-btn attempt-view-btn"
            onClick={() => onSelectAttempt(transition.fromAttemptId!)}
            title={`Inspect Attempt #${fromIdx} read-only`}
          >
            View #{fromIdx}
          </button>
        )}
      </div>
      <div className="separator-line" />
    </div>
  );
}

export function BubbleBranchActions({
  targetId,
  itemType,
  text,
  onBranch,
  onRetry,
  direction = "right",
  isGroup = false,
  onlyPosition,
}: {
  targetId: string;
  itemType: BranchItemType;
  text?: string;
  onBranch?: BranchHandler;
  onRetry?: BranchHandler;
  direction?: "left" | "right";
  isGroup?: boolean;
  onlyPosition?: "before" | "after";
}) {
  if (!onBranch && !onRetry) return null;

  const beforeTooltip =
    itemType === "user_message"
      ? "Branch before this message (get back to waiting for user input)"
      : itemType === "system_event"
        ? "Branch before this event (get back to waiting for user input)"
        : itemType === "tool_call"
          ? isGroup
            ? "Branch before tool group (restart all tools in group)"
            : "Branch before tool execution (re-execute tool)"
          : itemType === "bot_thinking"
            ? "Branch before thinking (re-generate reasoning)"
            : "Branch before this message (send message again and continue)";

  const afterTooltip =
    itemType === "user_message"
      ? "Branch after this message (start inference)"
      : itemType === "system_event"
        ? "Branch after this event (start inference)"
        : itemType === "tool_call"
          ? isGroup
            ? "Branch after tool group (keep tool results, continue processing)"
            : "Branch after tool execution (keep tool result, continue processing)"
          : itemType === "bot_thinking"
            ? "Branch after thinking (keep reasoning, continue processing)"
            : "Branch after this message (message already sent, continue processing)";

  const showBefore = !onlyPosition || onlyPosition === "before";
  const showAfter = !onlyPosition || onlyPosition === "after";

  return (
    <div
      className={`bubble-branch-actions branch-dir-${direction} ${
        onlyPosition ? `branch-only-${onlyPosition}` : ""
      }`}
    >
      {onBranch && showBefore && (
        <button
          type="button"
          className="branch-action-icon-btn branch-before-btn"
          onClick={() => onBranch(targetId, "before", itemType, text)}
          title={beforeTooltip}
          aria-label={beforeTooltip}
        >
          <GitFork className="size-2.5 branch-icon-before" />
        </button>
      )}
      {onBranch && showAfter && (
        <button
          type="button"
          className="branch-action-icon-btn branch-after-btn"
          onClick={() => onBranch(targetId, "after", itemType, text)}
          title={afterTooltip}
          aria-label={afterTooltip}
        >
          <GitFork className="size-2.5 branch-icon-after" />
        </button>
      )}
      {onRetry && showAfter && (
        <button
          type="button"
          className="branch-action-icon-btn branch-retry-btn"
          onClick={() => onRetry(targetId, "after", itemType, text)}
          title="Retry this turn (fork new Attempt in this session)"
          aria-label="Retry this turn"
        >
          <RotateCcw className="size-2.5" />
        </button>
      )}
    </div>
  );
}

type GroupedPart =
  | { type: "single"; part: MessagePart }
  | {
      type: "tool_group";
      parts: (Extract<MessagePart, { type: "tool_call" }>)[];
    };

function groupMessageParts(
  parts: MessagePart[],
  showReasoning: boolean = true,
  showToolCalls: boolean = true
): GroupedPart[] {
  const result: GroupedPart[] = [];
  let currentToolGroup: (Extract<MessagePart, { type: "tool_call" }>)[] = [];

  const flushToolGroup = () => {
    if (currentToolGroup.length === 0) return;
    if (currentToolGroup.length === 1) {
      result.push({ type: "single", part: currentToolGroup[0] });
    } else {
      result.push({ type: "tool_group", parts: currentToolGroup });
    }
    currentToolGroup = [];
  };

  for (const part of parts) {
    if (part.type === "reasoning" && !showReasoning) continue;
    if (part.type === "tool_call" && !showToolCalls) continue;

    if (part.type === "tool_call") {
      const prevGroupId = currentToolGroup[0]?.toolCall?.groupId;
      const curGroupId = part.toolCall?.groupId;
      if (
        currentToolGroup.length > 0 &&
        prevGroupId &&
        curGroupId &&
        prevGroupId !== curGroupId
      ) {
        flushToolGroup();
      }
      currentToolGroup.push(part);
    } else {
      flushToolGroup();
      result.push({ type: "single", part });
    }
  }

  flushToolGroup();

  return result;
}

export function MessageItem({
  message,
  sequenceIndex,
  sequenceIndices,
  onBranch,
  onRetry,
  onSubmitArtifact,
  submittingArtifactId,
  provenanceList,
  onNavigateToSession,
  sessionArtifacts,
  onOpenArtifactTab,
  showReasoning = true,
  showToolCalls = true,
  showSubagents = true,
  compactMode = false,
  compactGaps,
  isSessionPaused = false,
  readOnly = false,
  onEditComment,
  onDeleteComment,
  onAddComment,
}: {
  message: ChatMessage;
  sequenceIndex?: number;
  sequenceIndices?: Map<string, number>;
  onBranch?: BranchHandler;
  onRetry?: BranchHandler;
  onSubmitArtifact?: (
    artifact: ArtifactInfo,
    data: Record<string, unknown>
  ) => Promise<void> | void;
  submittingArtifactId?: string | null;
  provenanceList?: SessionBranchProvenance[];
  onNavigateToSession?: (sessionId: string, parentAgentId?: string | null) => void;
  sessionArtifacts?: ArtifactInfo[];
  onOpenArtifactTab?: (kind: string, name: string) => void;
  showReasoning?: boolean;
  showToolCalls?: boolean;
  showSubagents?: boolean;
  compactMode?: boolean;
  compactGaps?: Map<string, CompactGap>;
  isSessionPaused?: boolean;
  /** Archived sessions render artifacts without any submit path. */
  readOnly?: boolean;
  onEditComment?: (commentId: string, text: string) => Promise<void> | void;
  onDeleteComment?: (commentId: string) => Promise<void> | void;
  onAddComment?: (anchor: {
    afterBubbleId?: string;
    beforeBubbleId?: string;
    afterCommentId?: string;
    threadId?: string;
  }) => Promise<void> | void;
}) {
  const isComment = Boolean(message.comment);
  const isSynthetic = Boolean(
    message.text?.startsWith(SYNTHETIC_MESSAGE_INDICATOR)
  );
  const isSupervisory = Boolean(
    message.text?.startsWith(SUPERVISORY_MESSAGE_INDICATOR)
  );
  const isDaemon = Boolean(message.daemon);
  const isPlatformMessage = isSynthetic || isSupervisory;
  const isUser = message.role === "user" && !isPlatformMessage && !isDaemon;
  const hasParts =
    !isUser &&
    !isPlatformMessage &&
    !isDaemon &&
    Boolean(message.parts && message.parts.length > 0);
  const groupedParts = hasParts
    ? groupMessageParts(message.parts!, showReasoning, showToolCalls)
    : [];

  // Gap summaries for this message's text bubbles: backend-provided
  // (fetched-pruned region) take precedence; otherwise the ChatArea-computed
  // map for live messages applies. User messages anchor gaps too — hidden
  // content between two text bubbles is reported regardless of authorship.
  const gapFor = (key: string): HiddenContentInfo | null => {
    if (!compactMode) return null;
    const summary = message.hiddenBefore?.[key] ?? compactGaps?.get(key);
    if (!summary) return null;
    const toolCount: number =
      "toolCallCount" in summary ? summary.toolCallCount : summary.toolCount;
    const pixels: HiddenContentPixelKind[] = "pixels" in summary
      ? [...summary.pixels]
      : [...summary.pixelKinds];
    return { reasoningCount: summary.reasoningCount, toolCount, pixels };
  };
  const makeGapSeparator = (key: string) => {
    const gap = gapFor(key);
    if (!gap) return null;
    return (
      <CompactStreamSeparator
        reasoningCount={gap.reasoningCount}
        toolCount={gap.toolCount}
        pixels={gap.pixels}
      />
    );
  };
  // A hidden-only message has no text bubble to anchor a gap; it renders its
  // own hidden contribution as a standalone separator row (live turns only —
  // fetched-pruned payloads never contain the hidden parts at all).
  const gapForOwnContribution = (): HiddenContentInfo | null => {
    if (!compactMode || isBackendGapRegionMessage(message)) return null;
    let reasoningCount = 0;
    let toolCount = 0;
    const pixels: HiddenContentPixelKind[] = [];
    if (hasParts && message.parts) {
      for (const part of message.parts) {
        if (part.type === "reasoning") {
          if (part.content && part.content.trim()) {
            reasoningCount += 1;
            pixels.push("reasoning");
          }
        } else if (part.type === "tool_call") {
          toolCount += 1;
          pixels.push("tool");
        }
      }
    } else {
      if (message.reasoning && message.reasoning.trim()) {
        reasoningCount += 1;
        pixels.push("reasoning");
      }
      if (message.toolCalls?.length) {
        toolCount += message.toolCalls.length;
        pixels.push(...message.toolCalls.map(() => "tool" as const));
      }
    }
    if (reasoningCount === 0 && toolCount === 0) return null;
    return { reasoningCount, toolCount, pixels };
  };

  if (!isUser && !isPlatformMessage && !isDaemon) {
    if (hasParts) {
      const hasVisiblePart = groupedParts.some((item) => {
        if (item.type === "tool_group") return true;
        const p = item.part;
        if (p.type === "reasoning") return Boolean(p.content?.trim()) || Boolean(p.isStreaming);
        if (p.type === "text") return Boolean(p.content?.trim());
        return true;
      });
      if (!hasVisiblePart) {
        // Hidden-only in-memory message (live turn with no text yet): render
        // this message's own hidden contribution as a standalone row so the
        // list-global trailing gap is not duplicated across messages.
        const own = gapForOwnContribution();
        if (!own) return null;
        return (
          <div className={`message-row assistant-row`}>
            <div className="message-avatar assistant-avatar">
              <Bot className="size-4 text-sky-400" />
            </div>
            <div className="message-content-wrapper">
              <div className="message-header">
                <span className="message-sender">Seamus Agent</span>
                <span className="message-time" title={formatFullDate(message.timestamp)}>
                  {formatBubbleTime(message.timestamp)}
                </span>
              </div>
              <CompactStreamSeparator
                reasoningCount={own.reasoningCount}
                toolCount={own.toolCount}
                pixels={[...own.pixels]}
              />
            </div>
          </div>
        );
      }
    } else {
      const hasVisibleReasoning =
        showReasoning && (Boolean(message.reasoning?.trim()) || Boolean(message.isReasoning));
      const hasVisibleText = Boolean(message.text?.trim());
      const hasVisibleTools = showToolCalls && Boolean(message.toolCalls?.length);
      if (!hasVisibleReasoning && !hasVisibleText && !hasVisibleTools) {
        const own = gapForOwnContribution();
        if (!own) return null;
        return (
          <div className={`message-row assistant-row`}>
            <div className="message-avatar assistant-avatar">
              <Bot className="size-4 text-sky-400" />
            </div>
            <div className="message-content-wrapper">
              <div className="message-header">
                <span className="message-sender">Seamus Agent</span>
                <span className="message-time" title={formatFullDate(message.timestamp)}>
                  {formatBubbleTime(message.timestamp)}
                </span>
              </div>
              <CompactStreamSeparator
                reasoningCount={own.reasoningCount}
                toolCount={own.toolCount}
                pixels={[...own.pixels]}
              />
            </div>
          </div>
        );
      }
    }
  }

  const hasText = isUser
    ? Boolean(message.text)
    : hasParts
      ? Boolean(
          message.parts?.some(
            (p) => p.type === "text" && Boolean(p.content)
          )
        )
      : Boolean(message.text);

  const formattedTime = formatBubbleTime(message.timestamp);
  const fullTimestamp = formatFullDate(message.timestamp);

  const getSeq = (key?: string): number | undefined => {
    if (!key) return sequenceIndex;
    return sequenceIndices?.get(key) ?? sequenceIndex;
  };

  const headerSeq = getSeq(message.id);

  // Helper to extract provenance entries that match any candidate IDs
  const getProvsFor = (
    targetIds: (string | undefined)[]
  ): SessionBranchProvenance[] => {
    const validIds = new Set(targetIds.filter(Boolean) as string[]);
    if (validIds.size === 0 || !provenanceList || provenanceList.length === 0)
      return [];
    return provenanceList.filter((p) => {
      if (validIds.has(p.parent_message_id)) return true;
      for (const vid of validIds) {
        if (
          vid.length > 5 &&
          (vid === p.parent_message_id ||
            p.parent_message_id === `call-${vid}` ||
            vid === `call-${p.parent_message_id}` ||
            p.parent_message_id === `group-${vid}` ||
            vid === `group-${p.parent_message_id}`)
        ) {
          return true;
        }
      }
      return false;
    });
  };

  const renderSeparators = (provs: SessionBranchProvenance[]) => {
    return provs.map((prov, pIdx) => (
      <BranchProvenanceSeparator
        key={`${prov.parent_session_id}-${prov.parent_message_id}-${pIdx}`}
        provenance={prov}
        onNavigateToSession={onNavigateToSession}
      />
    ));
  };

  if (isComment && message.comment) {
    return (
      <div className="comment-row-wrapper">
        <CommentBlock
          comment={message.comment}
          readOnly={readOnly}
          onEdit={onEditComment}
          onDelete={onDeleteComment}
        />
        {!readOnly && onAddComment && (
          <button
            type="button"
            className="comment-add-btn"
            onClick={() => onAddComment({ afterCommentId: message.comment?.id })}
            title="Add comment after this"
          >
            + comment
          </button>
        )}
      </div>
    );
  }


  return (
    <div
      className={`message-row ${
        isDaemon
          ? "daemon-row"
          : isSupervisory
            ? "synthetic-row supervisory-row"
            : isSynthetic
              ? "synthetic-row"
              : isUser
                ? "user-row"
                : "assistant-row"
      }`}
    >
      <div
        className={`message-avatar ${
          isDaemon
            ? "daemon-avatar"
            : isSupervisory
              ? "supervisory-avatar"
              : isSynthetic
                ? "synthetic-avatar"
                : isUser
                  ? "user-avatar"
                  : "assistant-avatar"
        }`}
      >
        {isDaemon ? (
          <Cpu className="size-4 text-emerald-400" />
        ) : isSupervisory ? (
          <ShieldAlert className="size-4 text-violet-400" />
        ) : isSynthetic ? (
          <Zap className="size-4 text-amber-400" />
        ) : isUser ? (
          <User className="size-4" />
        ) : (
          <Bot className="size-4 text-sky-400" />
        )}
      </div>

      <div className="message-content-wrapper">
        <div className="message-header">
          {headerSeq !== undefined && !hasText && !hasParts && (
            <span
              className="bubble-sequence-badge"
              title={`Step #${headerSeq} in sequence`}
            >
              #{headerSeq}
            </span>
          )}
          <span className="message-sender">
            {isDaemon
              ? message.daemon?.label
              : isSupervisory
                ? "Supervisor"
                : isSynthetic
                  ? "System Event"
                  : isUser
                    ? "You"
                    : "Seamus Agent"}
          </span>
          <span className="message-time" title={fullTimestamp}>
            {formattedTime}
          </span>
        </div>

        {isDaemon ? (
          <div className="bubble-row daemon-bubble-row">
            <DaemonMessageBlock
              info={message.daemon!}
              text={message.text || ""}
            />
          </div>
        ) : isPlatformMessage ? (
          (() => {
            const synthProvs = getProvsFor([message.id]);
            const synthBefore = synthProvs.filter(
              (p) => p.branch_position === "before"
            );
            const synthAfter = synthProvs.filter(
              (p) => p.branch_position !== "before"
            );
            return (
              <>
                {renderSeparators(synthBefore)}
                <div className="bubble-row synthetic-bubble-row">
                  <BubbleBranchActions
                    targetId={message.id}
                    itemType="system_event"
                    text={message.text}
                    onBranch={onBranch}
                    onRetry={onRetry}
                    direction="left"
                  />
                  {isSupervisory ? (
                    <SupervisoryMessageBlock text={message.text || ""} />
                  ) : (
                    <SyntheticMessageBlock text={message.text || ""} />
                  )}
                </div>
                {renderSeparators(synthAfter)}
              </>
            );
          })()
        ) : hasParts ? (
          <div className="message-parts-container">
            {groupedParts.map((item, itemIdx) => {
              if (item.type === "tool_group") {
                const groupIds = item.parts.flatMap((p) => [
                  p.id,
                  p.toolCall.id,
                  `call-${p.toolCall.id}`,
                  `group-${p.toolCall.id}`,
                ]);
                const gProvs = getProvsFor(groupIds);
                const groupTargetId = item.parts[0].toolCall.id;
                const isEven = item.parts.length % 2 === 0;
                const midIndex = isEven ? item.parts.length / 2 : -1;

                return (
                  <div
                    key={`tool-group-${groupTargetId}-${itemIdx}`}
                    className="tool-group-wrapper assistant-bubble-row"
                  >
                    <div className="tool-group-brace" />
                    <div className="tool-group-items">
                      {item.parts.map((p, pIdx) => {
                        const toolSeq =
                          getSeq(p.id) ?? getSeq(p.toolCall?.id);
                        const isFirst = pIdx === 0;
                        const isLast = pIdx === item.parts.length - 1;
                        const isMidpoint = isEven && pIdx === midIndex;

                        return (
                          <React.Fragment key={p.id}>
                            {isMidpoint &&
                              gProvs.map((prov, provIdx) => (
                                <ToolGroupProvenanceIndicator
                                  key={`mid-prov-${prov.parent_session_id}-${provIdx}`}
                                  provenance={prov}
                                  onNavigateToSession={onNavigateToSession}
                                />
                              ))}
                            <div className="bubble-row tool-sub-row" data-bubble-id={p.id}>
                              <ToolCallItem
                                toolCall={p.toolCall}
                                sequenceIndex={toolSeq}
                                isPaused={isSessionPaused}
                                showSubagents={showSubagents}
                                showReasoning={showReasoning}
                                showToolCalls={showToolCalls}
                              />
                              {isFirst && (
                                <BubbleBranchActions
                                  targetId={groupTargetId}
                                  itemType="tool_call"
                                  onBranch={onBranch}
                                  direction="right"
                                  isGroup={true}
                                  onlyPosition="before"
                                />
                              )}
                              {isLast && (
                                <BubbleBranchActions
                                  targetId={groupTargetId}
                                  itemType="tool_call"
                                  onBranch={onBranch}
                                  onRetry={onRetry}
                                  direction="right"
                                  isGroup={true}
                                  onlyPosition="after"
                                />
                              )}
                            </div>
                          </React.Fragment>
                        );
                      })}
                      {!isEven &&
                        gProvs.map((prov, provIdx) => (
                          <ToolGroupProvenanceIndicator
                            key={`bottom-prov-${prov.parent_session_id}-${provIdx}`}
                            provenance={prov}
                            onNavigateToSession={onNavigateToSession}
                          />
                        ))}
                    </div>
                  </div>
                );
              }

              const part = item.part;
              const partSeq = getSeq(part.id);

              if (part.type === "reasoning") {
                if (!part.content?.trim() && !part.isStreaming) return null;
                const rProvs = getProvsFor([part.id, `${message.id}-reasoning`]);
                const rBefore = rProvs.filter(
                  (p) => p.branch_position === "before"
                );
                const rAfter = rProvs.filter(
                  (p) => p.branch_position !== "before"
                );
                return (
                  <React.Fragment key={part.id}>
                    {renderSeparators(rBefore)}
                    <div className="bubble-row assistant-bubble-row" data-bubble-id={part.id}>
                      <ReasoningBlock
                        content={part.content}
                        isStreaming={part.isStreaming}
                        timestamp={part.timestamp || message.timestamp}
                        sequenceIndex={partSeq}
                      />
                      <BubbleBranchActions
                        targetId={part.id}
                        itemType="bot_thinking"
                        text={part.content}
                        onBranch={onBranch}
                        onRetry={onRetry}
                        direction="right"
                      />
                    </div>
                    {renderSeparators(rAfter)}
                  </React.Fragment>
                );
              }

              if (part.type === "tool_call") {
                const toolSeq = partSeq ?? getSeq(part.toolCall?.id);
                const tcProvs = getProvsFor([
                  part.id,
                  part.toolCall.id,
                  `call-${part.toolCall.id}`,
                ]);
                const tcName = part.toolCall.name;
                const tcResult =
                  typeof part.toolCall.result === "string"
                    ? part.toolCall.result
                    : JSON.stringify(part.toolCall.result || "");
                const matchedTabbedArtifact =
                  onOpenArtifactTab &&
                  sessionArtifacts &&
                  ["make_plan", "update_plan", "edit_plan", "make_form", "make_artifact"].includes(
                    tcName
                  )
                    ? sessionArtifacts.find((art) => {
                        if (art.manifest?.exposition !== "tabbed") return false;
                        if (tcResult && (tcResult.includes(art.name) || (art.uuid && tcResult.includes(art.uuid)))) {
                          return true;
                        }
                        if (
                          ["make_plan", "update_plan", "edit_plan"].includes(tcName) &&
                          art.kind === "plans"
                        ) {
                          return true;
                        }
                        return false;
                      })
                    : undefined;
                const anchorTitle =
                  matchedTabbedArtifact?.title ||
                  matchedTabbedArtifact?.manifest?.title ||
                  matchedTabbedArtifact?.name ||
                  "Artifact";
                const anchorVerb = matchedTabbedArtifact?.is_closed ? "View" : "Open";
                const anchorSuffix = matchedTabbedArtifact?.is_closed ? " (Read-only)" : "";
                return (
                  <React.Fragment key={part.id}>
                    <div className="bubble-row assistant-bubble-row" data-bubble-id={part.id}>
                      <ToolCallItem
                        toolCall={part.toolCall}
                        sequenceIndex={toolSeq}
                        isPaused={isSessionPaused}
                        showSubagents={showSubagents}
                        showReasoning={showReasoning}
                        showToolCalls={showToolCalls}
                      />
                      <BubbleBranchActions
                        targetId={part.toolCall.id}
                        itemType="tool_call"
                        onBranch={onBranch}
                        onRetry={onRetry}
                        direction="right"
                      />
                    </div>
                    {matchedTabbedArtifact && onOpenArtifactTab && (
                      <div className="artifact-anchor-row">
                        <button
                          type="button"
                          className="artifact-anchor-chip"
                          onClick={() =>
                            onOpenArtifactTab(
                              matchedTabbedArtifact.kind,
                              matchedTabbedArtifact.name
                            )
                          }
                        >
                          <FileText className="size-3.5" />
                          <span>
                            {anchorVerb} {matchedTabbedArtifact.kind === "plans" ? "Plan" : "Artifact"}:{" "}
                            {anchorTitle}
                            {anchorSuffix}
                          </span>
                        </button>
                      </div>
                    )}
                    {renderSeparators(tcProvs)}
                  </React.Fragment>
                );
              }

              if (part.type === "artifact") {
                return (
                  <div key={part.id} data-bubble-id={part.id}>
                    <ArtifactRenderer
                      artifact={part.artifact}
                      readOnly={readOnly}
                      onSubmit={
                        readOnly
                          ? undefined
                          : (data) => onSubmitArtifact?.(part.artifact, data)
                      }
                      isSubmitting={submittingArtifactId === part.artifact.name}
                    />
                  </div>
                );
              }

              if (part.type === "text") {
                if (!part.content || !part.content.trim()) return null;
                const textTime = part.timestamp || message.timestamp;
                const tProvs = getProvsFor([
                  part.id,
                  message.id,
                  `text-${part.id}`,
                ]);
                const tBefore = tProvs.filter(
                  (p) => p.branch_position === "before"
                );
                const tAfter = tProvs.filter(
                  (p) => p.branch_position !== "before"
                );
                return (
                  <React.Fragment key={part.id}>
                    {makeGapSeparator(part.id)}
                    {renderSeparators(tBefore)}
                    <div className="bubble-row assistant-bubble-row" data-bubble-id={part.id}>
                      <div className="message-bubble assistant-bubble">
                        {partSeq !== undefined && (
                          <div className="bubble-top-bar">
                            <span
                              className="bubble-sequence-badge"
                              title={`Step #${partSeq} in sequence`}
                            >
                              #{partSeq}
                            </span>
                          </div>
                        )}
                        <div className="bubble-content">
                          <MarkdownRenderer
                            content={part.content}
                            variant="assistant"
                          />
                        </div>
                        <div className="bubble-footer">
                          <CopyBubbleButton text={part.content} />
                          <span
                            className="bubble-timestamp"
                            title={formatFullDate(textTime)}
                          >
                            {formatBubbleTime(textTime)}
                          </span>
                        </div>
                      </div>
                      <BubbleBranchActions
                        targetId={part.id}
                        itemType="bot_message"
                        text={part.content}
                        onBranch={onBranch}
                        onRetry={onRetry}
                        direction="right"
                      />
                    </div>
                    {renderSeparators(tAfter)}
                  </React.Fragment>
                );
              }

              return null;
            })}
          </div>
        ) : (
          <>
            {!isUser &&
              showReasoning &&
              (Boolean(message.reasoning?.trim()) || Boolean(message.isReasoning)) && (
              (() => {
                const rProvs = getProvsFor([`${message.id}-reasoning`]);
                const rBefore = rProvs.filter(
                  (p) => p.branch_position === "before"
                );
                const rAfter = rProvs.filter(
                  (p) => p.branch_position !== "before"
                );
                return (
                  <>
                    {renderSeparators(rBefore)}
                    <div
                      className="bubble-row assistant-bubble-row"
                      data-bubble-id={`${message.id}-reasoning`}
                    >
                      <ReasoningBlock
                        content={message.reasoning || ""}
                        isStreaming={message.isReasoning}
                        timestamp={message.timestamp}
                        sequenceIndex={getSeq(`${message.id}-reasoning`)}
                      />
                      <BubbleBranchActions
                        targetId={`${message.id}-reasoning`}
                        itemType="bot_thinking"
                        text={message.reasoning}
                        onBranch={onBranch}
                        onRetry={onRetry}
                        direction="right"
                      />
                    </div>
                    {renderSeparators(rAfter)}
                  </>
                );
              })()
            )}

            {message.text && (
              (() => {
                const textProvs = getProvsFor([message.id]);
                const textBefore = textProvs.filter(
                  (p) => p.branch_position === "before"
                );
                const textAfter = textProvs.filter(
                  (p) => p.branch_position !== "before"
                );
                return (
                  <>
                    {makeGapSeparator(isUser ? message.id : `${message.id}-text`)}
                    {renderSeparators(textBefore)}
                    <div
                      className={`bubble-row ${
                        isUser ? "user-bubble-row" : "assistant-bubble-row"
                      }`}
                      data-bubble-id={isUser ? undefined : `${message.id}-text`}
                    >
                      {isUser && (
                        <BubbleBranchActions
                          targetId={message.id}
                          itemType="user_message"
                          text={message.text}
                          onBranch={onBranch}
                          onRetry={onRetry}
                          direction="left"
                        />
                      )}
                      <div
                        className={`message-bubble ${
                          isUser ? "user-bubble" : "assistant-bubble"
                        }`}
                      >
                        {getSeq(isUser ? message.id : `${message.id}-text`) !==
                          undefined && (
                          <div className="bubble-top-bar">
                            <span
                              className="bubble-sequence-badge"
                              title={`Step #${getSeq(
                                isUser ? message.id : `${message.id}-text`
                              )} in sequence`}
                            >
                              #{getSeq(isUser ? message.id : `${message.id}-text`)}
                            </span>
                          </div>
                        )}
                        <div className="bubble-content">
                          <MarkdownRenderer
                            content={message.text}
                            variant={isUser ? "user" : "assistant"}
                          />
                        </div>
                        <div className="bubble-footer">
                          <CopyBubbleButton text={message.text} />
                          <span
                            className="bubble-timestamp"
                            title={fullTimestamp}
                          >
                            {formattedTime}
                          </span>
                        </div>
                      </div>
                      {!isUser && (
                        <BubbleBranchActions
                          targetId={message.id}
                          itemType="bot_message"
                          text={message.text}
                          onBranch={onBranch}
                          onRetry={onRetry}
                          direction="right"
                        />
                      )}
                    </div>
                    {renderSeparators(textAfter)}
                  </>
                );
              })()
            )}

            {showToolCalls && message.toolCalls && message.toolCalls.length > 0 && (
              (() => {
                if (message.toolCalls.length === 1) {
                  const tc = message.toolCalls[0];
                  const tcProvs = getProvsFor([tc.id, `call-${tc.id}`]);
                  return (
                    <div className="tool-calls-container">
                      <div
                        className="bubble-row assistant-bubble-row"
                        data-bubble-id={tc.id}
                      >
                        <ToolCallItem
                          toolCall={tc}
                          sequenceIndex={getSeq(tc.id)}
                          isPaused={isSessionPaused}
                          showSubagents={showSubagents}
                          showReasoning={showReasoning}
                          showToolCalls={showToolCalls}
                        />
                        <BubbleBranchActions
                          targetId={tc.id}
                          itemType="tool_call"
                          onBranch={onBranch}
                          onRetry={onRetry}
                          direction="right"
                        />
                      </div>
                      {renderSeparators(tcProvs)}
                    </div>
                  );
                }

                // Tool group with brace (> 1 tool calls)
                const groupIds = message.toolCalls.flatMap((tc) => [
                  tc.id,
                  `call-${tc.id}`,
                  `group-${tc.id}`,
                ]);
                const gProvs = getProvsFor(groupIds);
                const groupTargetId = message.toolCalls[0].id;
                const isEven = message.toolCalls.length % 2 === 0;
                const midIndex = isEven ? message.toolCalls.length / 2 : -1;

                return (
                  <div className="tool-calls-container">
                    <div className="tool-group-wrapper assistant-bubble-row">
                      <div className="tool-group-brace" />
                      <div className="tool-group-items">
                        {message.toolCalls.map((tc, pIdx) => {
                          const isFirst = pIdx === 0;
                          const isLast = pIdx === message.toolCalls!.length - 1;
                          const isMidpoint = isEven && pIdx === midIndex;

                          return (
                            <React.Fragment key={tc.id}>
                              {isMidpoint &&
                                gProvs.map((prov, provIdx) => (
                                  <ToolGroupProvenanceIndicator
                                    key={`mid-prov-${prov.parent_session_id}-${provIdx}`}
                                    provenance={prov}
                                    onNavigateToSession={onNavigateToSession}
                                  />
                                ))}
                              <div className="bubble-row tool-sub-row" data-bubble-id={tc.id}>
                                <ToolCallItem
                                  toolCall={tc}
                                  sequenceIndex={getSeq(tc.id)}
                                  isPaused={isSessionPaused}
                                  showSubagents={showSubagents}
                                  showReasoning={showReasoning}
                                  showToolCalls={showToolCalls}
                                />
                                {isFirst && (
                                  <BubbleBranchActions
                                    targetId={groupTargetId}
                                    itemType="tool_call"
                                    onBranch={onBranch}
                                    direction="right"
                                    isGroup={true}
                                    onlyPosition="before"
                                  />
                                )}
                                {isLast && (
                                  <BubbleBranchActions
                                    targetId={groupTargetId}
                                    itemType="tool_call"
                                    onBranch={onBranch}
                                    onRetry={onRetry}
                                    direction="right"
                                    isGroup={true}
                                    onlyPosition="after"
                                  />
                                )}
                              </div>
                            </React.Fragment>
                          );
                        })}
                        {!isEven &&
                          gProvs.map((prov, provIdx) => (
                            <ToolGroupProvenanceIndicator
                              key={`bottom-prov-${prov.parent_session_id}-${provIdx}`}
                              provenance={prov}
                              onNavigateToSession={onNavigateToSession}
                            />
                          ))}
                      </div>
                    </div>
                  </div>
                );
              })()
            )}
          </>
        )}
      </div>
    </div>
  );
}
