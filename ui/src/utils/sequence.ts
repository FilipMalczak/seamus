import {
  BUBBLE_SEQUENCE_THRESHOLD,
  SUPERVISORY_MESSAGE_INDICATOR,
  SYNTHETIC_MESSAGE_INDICATOR,
  type ChatMessage,
  type HiddenContentPixelKind,
  type HiddenContentSummary,
} from "../api/types";

export interface BubbleDescriptor {
  key: string;
  role: "user" | "assistant";
  toolCallId?: string;
}

export interface BubbleVisibilityOptions {
  showReasoning?: boolean;
  showToolCalls?: boolean;
  showHealth?: boolean;
}

export interface CompactGap {
  reasoningCount: number;
  toolCount: number;
  pixels: HiddenContentPixelKind[];
}

/** Sentinel entry in the per-anchor gap map for the conversation tail. */
export const TRAILING_GAP_KEY = "__trailing__";

/**
 * True when a message was fetched from an endpoint that omitted hidden
 * categories: the backend marks every returned message with `hiddenBefore`
 * (possibly empty) in that case.
 */
export function isBackendGapRegionMessage(message: ChatMessage): boolean {
  return message.hiddenBefore != null;
}

/**
 * Computes hidden-content summaries for the gap above each visible text
 * bubble, so compact mode can place one separator between any two
 * consecutive visible text bubbles (regardless of which message owns them).
 *
 * Mixed in-memory state (fetched-pruned region + live messages) is handled in
 * one walk:
 *   - Messages in the fetched region (backend gaps) use their `hiddenBefore`
 *     map verbatim — their payloads have hidden parts pruned, so local
 *     counting would undercount.
 *   - Live messages (no `hiddenBefore`) accumulate hidden items from their
 *     full local parts, seeded with the fetch's trailing summary so hidden
 *     content preceding the first live text bubble is not lost.
 *   - Only visible text bubbles anchor a gap; hidden items stay in the pending
 *     gap until the next text bubble closes it. The final open gap is exposed
 *     under `TRAILING_GAP_KEY`.
 *
 * Visibility flags are ignored here: in compact mode they are both off, and
 * hidden items between *visible* text bubbles are exactly what the separator
 * reports regardless of toggle state.
 */
export function computeCompactGaps(
  messages: Array<ChatMessage>,
  trailingSeed: HiddenContentSummary | null
): Map<string, CompactGap> {
  const gaps = new Map<string, CompactGap>();
  let pending = { reasoning: 0, tool: 0, pixels: [] as HiddenContentPixelKind[] };
  let seedApplied = false;

  const applySeed = () => {
    if (seedApplied || !trailingSeed) return;
    seedApplied = true;
    pending.reasoning += trailingSeed.reasoningCount;
    pending.tool += trailingSeed.toolCallCount;
    pending.pixels.push(...trailingSeed.pixelKinds);
  };

  const flush = (key: string) => {
    gaps.set(key, {
      reasoningCount: pending.reasoning,
      toolCount: pending.tool,
      pixels: [...pending.pixels],
    });
    pending = { reasoning: 0, tool: 0, pixels: [] };
  };

  const addHidden = (part: { type: string; content?: string | null }) => {
    if (part.type === "reasoning") {
      if (part.content && part.content.trim()) {
        pending.reasoning += 1;
        pending.pixels.push("reasoning");
      }
    } else if (part.type === "tool_call") {
      pending.tool += 1;
      pending.pixels.push("tool");
    }
  };

  for (const msg of messages) {
    if (
      msg.threadTransition ||
      msg.attemptTransition ||
      msg.runError ||
      msg.inferenceStopped ||
      msg.daemon ||
      msg.comment
    ) {
      pending = { reasoning: 0, tool: 0, pixels: [] };
      seedApplied = true;
      continue;
    }
    if (
      msg.text?.startsWith(SYNTHETIC_MESSAGE_INDICATOR) ||
      msg.text?.startsWith(SUPERVISORY_MESSAGE_INDICATOR)
    ) {
      pending = { reasoning: 0, tool: 0, pixels: [] };
      seedApplied = true;
      continue;
    }

    if (isBackendGapRegionMessage(msg)) {
      const map = msg.hiddenBefore ?? {};
      for (const [key, summary] of Object.entries(map)) {
        gaps.set(key, {
          reasoningCount: summary.reasoningCount,
          toolCount: summary.toolCallCount,
          pixels: [...summary.pixelKinds],
        });
      }
      pending = { reasoning: 0, tool: 0, pixels: [] };
      continue;
    }

    // Entering the live region: the fetch's trailing summary represents
    // hidden content that precedes everything accumulated locally, so seed
    // before this message's own hidden items join the pending gap.
    applySeed();

    if (msg.role === "user") {
      flush(msg.id);
      continue;
    }
    if (msg.role !== "assistant") {
      continue;
    }

    if (msg.parts && msg.parts.length > 0) {
      for (const part of msg.parts) {
        if (part.type === "text" && part.content && part.content.trim()) {
          flush(part.id);
          continue;
        }
        addHidden(part);
      }
    } else {
      if (msg.reasoning && msg.reasoning.trim()) {
        pending.reasoning += 1;
        pending.pixels.push("reasoning");
      }
      if (msg.toolCalls && msg.toolCalls.length > 0) {
        pending.tool += msg.toolCalls.length;
        pending.pixels.push(...msg.toolCalls.map(() => "tool" as const));
      }
      if (msg.text && msg.text.trim()) {
        flush(`${msg.id}-text`);
      }
    }
  }

  // The fetched tail may be the entire in-memory stream. Keep its pending
  // summary visible at the open tail unless a structural boundary discarded it.
  applySeed();
  flush(TRAILING_GAP_KEY);
  return gaps;
}

/**
 * Extracts individual visual bubbles across a conversation.
 * Each user message, assistant reasoning block, tool call card, text bubble, or artifact
 * constitutes a distinct visual bubble in the conversational flow.
 */
export function extractBubblesFromMessages(
  messages: Array<ChatMessage>,
  visibility?: BubbleVisibilityOptions
): BubbleDescriptor[] {
  const showReasoning = visibility?.showReasoning ?? true;
  const showToolCalls = visibility?.showToolCalls ?? true;
  const showHealth = visibility?.showHealth ?? true;
  const bubbles: BubbleDescriptor[] = [];

  for (let mIdx = 0; mIdx < messages.length; mIdx++) {
    const msg = messages[mIdx];
    if (msg.threadTransition) {
      bubbles.push({
        key:
          msg.id ||
          (msg.threadTransition.threadId
            ? `transition-${msg.threadTransition.threadId}`
            : `transition-${mIdx}`),
        role: "boundary" as any,
      });
      continue;
    }

    if (msg.attemptTransition) {
      bubbles.push({
        key:
          msg.id ||
          (msg.attemptTransition.toAttemptId
            ? `attempt-transition-${msg.attemptTransition.toAttemptId}`
            : `attempt-transition-${mIdx}`),
        role: "boundary" as any,
      });
      continue;
    }

    if (msg.runError) {
      bubbles.push({
        key: msg.id || `run-error-${mIdx}`,
        role: "boundary" as any,
      });
      continue;
    }

    if (msg.inferenceStopped) {
      bubbles.push({
        key: msg.id || `inference-stopped-${mIdx}`,
        role: "boundary" as any,
      });
      continue;
    }

    if (msg.healthEvent) {
      if (showHealth) {
        bubbles.push({
          key: msg.id || `health-${mIdx}`,
          role: "health" as any,
        });
      }
      continue;
    }

    if (msg.daemon) {
      bubbles.push({ key: msg.id || `daemon-${mIdx}`, role: "boundary" as any });
      continue;
    }


    if (msg.comment) {
      bubbles.push({ key: msg.id || `comment-${mIdx}`, role: "boundary" as any });
      continue;
    }

    const isSyntheticOrSupervisory = Boolean(
      msg.text?.startsWith(SYNTHETIC_MESSAGE_INDICATOR) ||
        msg.text?.startsWith(SUPERVISORY_MESSAGE_INDICATOR)
    );
    if (isSyntheticOrSupervisory) {
      bubbles.push({ key: msg.id || `synthetic-${mIdx}`, role: "boundary" as any });
      continue;
    }

    if (msg.role === "user") {
      bubbles.push({ key: msg.id || `user-${mIdx}`, role: "user" });
      continue;
    }

    if (msg.role === "assistant") {
      if (msg.parts && msg.parts.length > 0) {
        for (let pIdx = 0; pIdx < msg.parts.length; pIdx++) {
          const part = msg.parts[pIdx];
          if (part.type === "reasoning") {
            if (
              showReasoning &&
              ((part.content && part.content.trim().length > 0) || part.isStreaming)
            ) {
              bubbles.push({ key: part.id, role: "assistant" });
            }
          } else if (part.type === "tool_call") {
            if (showToolCalls) {
              bubbles.push({
                key: part.id,
                role: "assistant",
                toolCallId: part.toolCall?.id,
              });
            }
          } else if (part.type === "artifact") {
            bubbles.push({ key: part.id, role: "assistant" });
          } else if (part.type === "text") {
            if (part.content && part.content.trim().length > 0) {
              bubbles.push({ key: part.id, role: "assistant" });
            }
          }
        }
      } else {
        if (
          showReasoning &&
          ((msg.reasoning && msg.reasoning.trim().length > 0) || msg.isReasoning)
        ) {
          bubbles.push({ key: `${msg.id}-reasoning`, role: "assistant" });
        }
        if (showToolCalls && msg.toolCalls && msg.toolCalls.length > 0) {
          for (const tc of msg.toolCalls) {
            bubbles.push({
              key: tc.id,
              role: "assistant",
              toolCallId: tc.id,
            });
          }
        }
        if (msg.text && msg.text.trim().length > 0) {
          bubbles.push({ key: `${msg.id}-text`, role: "assistant" });
        }
      }
    }
  }

  return bubbles;
}

/**
 * Computes 1-based sequence indices for contiguous runs of bubbles by the same role.
 * If a contiguous run has a length greater than the threshold (default: BUBBLE_SEQUENCE_THRESHOLD),
 * each bubble in that run receives its 1-based index (#1, #2, ..., #N).
 * Thread transitions and synthetic messages act as sequence boundaries.
 */
export function computeBubbleSequenceIndices(
  messages: Array<ChatMessage>,
  threshold: number = BUBBLE_SEQUENCE_THRESHOLD,
  visibility?: BubbleVisibilityOptions
): Map<string, number> {
  const result = new Map<string, number>();
  const bubbles = extractBubblesFromMessages(messages, visibility);

  let currentStreakRole: string | null = null;
  let currentStreak: BubbleDescriptor[] = [];

  const flushStreak = () => {
    if (currentStreak.length > threshold) {
      currentStreak.forEach((bubble, stepIdx) => {
        result.set(bubble.key, stepIdx + 1);
        if (bubble.toolCallId && bubble.toolCallId !== bubble.key) {
          result.set(bubble.toolCallId, stepIdx + 1);
        }
      });
    }
    currentStreak = [];
    currentStreakRole = null;
  };

  for (const b of bubbles) {
    if ((b.role as string) === "health") {
      continue;
    }
    if (b.role !== "user" && b.role !== "assistant") {
      flushStreak();
      continue;
    }

    if (b.role === currentStreakRole) {
      currentStreak.push(b);
    } else {
      flushStreak();
      currentStreakRole = b.role;
      currentStreak.push(b);
    }
  }

  flushStreak();

  // Populate secondary lookup aliases for messages and tool calls
  for (let mIdx = 0; mIdx < messages.length; mIdx++) {
    const msg = messages[mIdx];
    if (msg.role === "assistant" && msg.parts) {
      for (const p of msg.parts) {
        if (p.type === "tool_call" && p.toolCall?.id) {
          const idx = result.get(p.id) ?? result.get(p.toolCall.id);
          if (idx !== undefined) {
            result.set(p.id, idx);
            result.set(p.toolCall.id, idx);
          }
        }
      }
    }
    const msgAlias =
      result.get(`${msg.id}-text`) ??
      result.get(msg.id) ??
      (msg.parts?.length === 1 ? result.get(msg.parts[0].id) : undefined);
    if (msgAlias !== undefined) {
      result.set(msg.id, msgAlias);
    }
  }

  return result;
}

/**
 * Format timestamp into localized HH:MM:SS format with seconds precision.
 */
export function formatBubbleTime(isoString?: string | null): string {
  if (!isoString) return "";
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return "";
  }
}

/**
 * Format full date and time for accessibility tooltip.
 */
export function formatFullDate(isoString?: string | null): string {
  if (!isoString) return "";
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return isoString;
    return `${d.toLocaleString()} (${d.toISOString()})`;
  } catch {
    return isoString;
  }
}
