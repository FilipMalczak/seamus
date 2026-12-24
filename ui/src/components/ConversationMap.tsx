import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bookmark, Bot, ChevronLeft, ChevronRight, MessageCircleText, MessageSquare, User } from "lucide-react";
import {
  getArchivedSessionConversationMap,
  getSessionConversationMap,
} from "../api/client";
import type { ConversationMapItem } from "../api/types";
import { useResizablePanel } from "../hooks/useResizablePanel";
import { readBooleanStorage, writeBooleanStorage } from "../utils/booleanStorage";

export interface ConversationMapProps {
  agentId: string | null;
  sessionId: string | null;
  attemptId?: string | null;
  archived?: boolean;
  /** Key that changes when stream messages or status change so the map refreshes. */
  refreshKey: string;
  viewportRef: React.RefObject<HTMLDivElement | null>;
  /** Navigate chat viewport to a target bubble id (scrolling if loaded, paging if unloaded). */
  onNavigateToBubble: (targetBubbleId: string, behavior?: ScrollBehavior) => Promise<void> | void;
}

const DRAG_UNLOADED_THROTTLE_MS = 150;
const CONVERSATION_MAP_OPEN_STORAGE_KEY = "seamus.chat.conversationMapOpen";
const CONVERSATION_MAP_WIDTH_STORAGE_KEY = "seamus.chat.conversationMapWidth";
const MAP_LABEL_MIN_WIDTH_PX = 128;

export const ConversationMap: React.FC<ConversationMapProps> = ({
  agentId,
  sessionId,
  attemptId = null,
  archived = false,
  refreshKey,
  viewportRef,
  onNavigateToBubble,
}) => {
  const [items, setItems] = useState<ConversationMapItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [visibleRange, setVisibleRange] = useState<[number, number] | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [activeDragIndex, setActiveDragIndex] = useState<number | null>(null);
  const [mapOpen, setMapOpen] = useState<boolean>(() =>
    readBooleanStorage(CONVERSATION_MAP_OPEN_STORAGE_KEY, true)
  );
  const toggleMapOpen = useCallback(() => {
    setMapOpen((open) => {
      const next = !open;
      writeBooleanStorage(CONVERSATION_MAP_OPEN_STORAGE_KEY, next);
      return next;
    });
  }, []);
  const {
    width: mapWidth,
    isResizing: isMapResizing,
    startResize: startMapResize,
    resetWidth: resetMapWidth,
  } = useResizablePanel({
    storageKey: CONVERSATION_MAP_WIDTH_STORAGE_KEY,
    defaultWidth: 156,
    minWidth: 100,
    maxWidth: 480,
    enabled: mapOpen,
  });

  const trackRef = useRef<HTMLDivElement>(null);
  const itemRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const reqIdRef = useRef(0);
  const dragActiveRef = useRef(false);
  const lastUnloadedNavAtRef = useRef(0);
  const pendingDragTargetRef = useRef<string | null>(null);
  const lastNavTargetRef = useRef<string | null>(null);

  // Fetch session-wide conversation map
  useEffect(() => {
    if (!agentId || !sessionId) {
      setItems([]);
      return;
    }
    const reqId = ++reqIdRef.current;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      setLoading(true);
      try {
        const opts = attemptId ? { attemptId } : undefined;
        const res = archived
          ? await getArchivedSessionConversationMap(agentId, sessionId, opts)
          : await getSessionConversationMap(agentId, sessionId, opts);
        if (!cancelled && reqId === reqIdRef.current) {
          setItems(res.items || []);
        }
      } catch (err) {
        if (!cancelled) {
          console.error("Failed to fetch conversation map:", err);
        }
      } finally {
        if (!cancelled && reqId === reqIdRef.current) {
          setLoading(false);
        }
      }
    }, 120);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [agentId, sessionId, attemptId, archived, refreshKey]);

  // Index map from target_bubble_id -> item indices for fast viewport matching
  const bubbleIdToIndices = useMemo(() => {
    const map = new Map<string, number[]>();
    items.forEach((item, idx) => {
      if (
        (item.kind === "message" || item.kind === "thread_transition") &&
        item.target_bubble_id
      ) {
        const list = map.get(item.target_bubble_id);
        if (list) list.push(idx);
        else map.set(item.target_bubble_id, [idx]);
      }
    });
    return map;
  }, [items]);

  const computeVisibleRange = useCallback(() => {
    const vp = viewportRef.current;
    if (!vp || items.length === 0) {
      setVisibleRange(null);
      return;
    }
    const vpRect = vp.getBoundingClientRect();
    if (vpRect.height <= 0) {
      setVisibleRange(null);
      return;
    }

    const visibleIndices: number[] = [];
    const nodes = vp.querySelectorAll("[data-bubble-id]");
    nodes.forEach((node) => {
      const bid = node.getAttribute("data-bubble-id");
      if (!bid) return;
      const indices = bubbleIdToIndices.get(bid);
      if (!indices) return;
      const rect = node.getBoundingClientRect();
      const intersects = rect.bottom >= vpRect.top + 4 && rect.top <= vpRect.bottom - 4;
      if (intersects) {
        visibleIndices.push(...indices);
      }
    });

    if (visibleIndices.length === 0) {
      setVisibleRange(null);
      return;
    }
    const minIdx = Math.min(...visibleIndices);
    const maxIdx = Math.max(...visibleIndices);
    setVisibleRange((prev) =>
      prev && prev[0] === minIdx && prev[1] === maxIdx ? prev : [minIdx, maxIdx]
    );
  }, [viewportRef, items.length, bubbleIdToIndices]);

  // Sync visible viewport indicator on chat scroll, resize, or item updates
  useEffect(() => {
    computeVisibleRange();
    const vp = viewportRef.current;
    if (!vp) return;
    const onScroll = () => computeVisibleRange();
    vp.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    return () => {
      vp.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onScroll);
    };
  }, [computeVisibleRange, viewportRef, refreshKey]);

  // Keep the lit-up range visible inside the map track when scrolling the chat
  useEffect(() => {
    if (!visibleRange || dragActiveRef.current) return;
    const track = trackRef.current;
    if (!track) return;
    const [minIdx, maxIdx] = visibleRange;
    const firstEl = itemRefs.current[minIdx];
    const lastEl = itemRefs.current[maxIdx] ?? firstEl;
    if (!firstEl || !lastEl) return;

    const trackRect = track.getBoundingClientRect();
    if (trackRect.height <= 0) return;
    const firstRect = firstEl.getBoundingClientRect();
    const lastRect = lastEl.getBoundingClientRect();

    if (firstRect.top < trackRect.top) {
      track.scrollTop -= trackRect.top - firstRect.top + 6;
    } else if (lastRect.bottom > trackRect.bottom) {
      const shift = lastRect.bottom - trackRect.bottom + 6;
      const maxTopShift = Math.max(0, firstRect.top - trackRect.top - 6);
      track.scrollTop += Math.min(shift, maxTopShift);
    }
  }, [visibleRange]);

  const resolveItemIndexAtClientY = useCallback(
    (clientY: number): number | null => {
      if (items.length === 0) return null;
      for (let i = 0; i < itemRefs.current.length; i++) {
        const el = itemRefs.current[i];
        if (!el) continue;
        const rect = el.getBoundingClientRect();
        if (clientY >= rect.top && clientY <= rect.bottom) {
          return i;
        }
      }
      const track = trackRef.current;
      if (!track) return null;
      const trackRect = track.getBoundingClientRect();
      if (trackRect.height <= 0) return 0;
      const ratio = Math.max(0, Math.min(1, (clientY - trackRect.top) / trackRect.height));
      return Math.min(items.length - 1, Math.floor(ratio * items.length));
    },
    [items.length]
  );

  const isTargetLoadedInViewport = useCallback(
    (targetId: string): boolean => {
      const vp = viewportRef.current;
      if (!vp) return false;
      const escaped =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(targetId)
          : targetId.replace(/"/g, '\\"');
      return Boolean(vp.querySelector(`[data-bubble-id="${escaped}"]`));
    },
    [viewportRef]
  );

  const navigateToItem = useCallback(
    (idx: number, fromDrag: boolean) => {
      const item = items[idx];
      if (!item?.target_bubble_id) return;
      const targetId = item.target_bubble_id;
      if (fromDrag && lastNavTargetRef.current === targetId) return;

      const loaded = isTargetLoadedInViewport(targetId);
      if (fromDrag && !loaded) {
        const now = Date.now();
        pendingDragTargetRef.current = targetId;
        if (now - lastUnloadedNavAtRef.current < DRAG_UNLOADED_THROTTLE_MS) {
          return;
        }
        lastUnloadedNavAtRef.current = now;
        pendingDragTargetRef.current = null;
      }

      lastNavTargetRef.current = targetId;
      void onNavigateToBubble(targetId, fromDrag ? "auto" : "smooth");
    },
    [items, isTargetLoadedInViewport, onNavigateToBubble]
  );

  const handlePointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (e.button !== 0 || items.length === 0) return;
      dragActiveRef.current = true;
      lastNavTargetRef.current = null;
      pendingDragTargetRef.current = null;
      setIsDragging(true);
      if (typeof e.currentTarget.setPointerCapture === "function") {
        try {
          e.currentTarget.setPointerCapture(e.pointerId);
        } catch {
          // Ignore in synthetic test environments
        }
      }
      const idx = resolveItemIndexAtClientY(e.clientY);
      if (idx !== null) {
        setActiveDragIndex(idx);
        navigateToItem(idx, true);
      }
    },
    [items.length, resolveItemIndexAtClientY, navigateToItem]
  );

  const handlePointerMove = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (!dragActiveRef.current) return;
      const idx = resolveItemIndexAtClientY(e.clientY);
      if (idx !== null) {
        setActiveDragIndex(idx);
        navigateToItem(idx, true);
      }
    },
    [resolveItemIndexAtClientY, navigateToItem]
  );

  const finishDrag = useCallback(() => {
    if (!dragActiveRef.current) return;
    dragActiveRef.current = false;
    setIsDragging(false);
    setActiveDragIndex(null);
    const pending = pendingDragTargetRef.current;
    pendingDragTargetRef.current = null;
    if (pending) {
      lastNavTargetRef.current = pending;
      void onNavigateToBubble(pending, "auto");
    }
  }, [onNavigateToBubble]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLButtonElement>, idx: number) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        const next = Math.min(items.length - 1, idx + 1);
        itemRefs.current[next]?.focus();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        const prev = Math.max(0, idx - 1);
        itemRefs.current[prev]?.focus();
      } else if (e.key === "Home") {
        e.preventDefault();
        itemRefs.current[0]?.focus();
      } else if (e.key === "End") {
        e.preventDefault();
        itemRefs.current[items.length - 1]?.focus();
      }
    },
    [items.length]
  );

  const buildItemAccessibleLabel = (item: ConversationMapItem): string => {
    if (item.kind === "thread_transition") {
      const modeText = (item.mode_label || "").trim() || item.label;
      return `Thread switch: ${modeText || "Thread switched"}`;
    }
    if (item.kind === "comment") {
      return `Comment: ${item.label || "Comment"}`;
    }
    if (item.kind === "anchor") {
      return `Anchor: ${item.label || "Anchor"}`;
    }
    const speaker = item.role === "user" ? "User" : "Assistant";
    return `${speaker}: ${item.label}`;
  };

  return (
    <nav
      className={`conversation-map${mapOpen ? " is-open" : " is-closed"}${isDragging ? " is-dragging" : ""}`}
      style={mapOpen ? { flexBasis: `${mapWidth}px` } : undefined}
      aria-label="Session conversation map"
      data-testid="conversation-map"
    >
      {mapOpen && (
        <div
          className={`panel-resize-handle${isMapResizing ? " is-resizing" : ""}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize conversation map"
          title="Drag to resize (Double-click to reset)"
          onMouseDown={startMapResize}
          onDoubleClick={resetMapWidth}
        />
      )}
      <div className="conversation-map-header">
        <button
          type="button"
          className="btn-secondary conversation-map-toggle"
          title={mapOpen ? "Hide conversation map" : "Show conversation map"}
          aria-label={mapOpen ? "Hide conversation map" : "Show conversation map"}
          aria-expanded={mapOpen}
          onClick={toggleMapOpen}
        >
          {mapOpen ? (
            <>
              <ChevronRight aria-hidden="true" />
              {mapWidth >= MAP_LABEL_MIN_WIDTH_PX && (
                <span className="panel-toggle-label">MAP</span>
              )}
            </>
          ) : (
            <ChevronLeft aria-hidden="true" />
          )}
        </button>
        {items.length > 0 && (
          <span className="conversation-map-count" title={`${items.length} map entries`}>
            {items.length}
          </span>
        )}
      </div>

      <div
        ref={trackRef}
        className="conversation-map-track"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={finishDrag}
        onPointerCancel={finishDrag}
      >
        {items.length === 0 ? (
          mapOpen ? (
            <div className="conversation-map-empty">
              {loading ? "Loading…" : "No messages yet"}
            </div>
          ) : null
        ) : (
          items.map((item, idx) => {
            const inViewport =
              visibleRange !== null && idx >= visibleRange[0] && idx <= visibleRange[1];
            const isDragTarget = activeDragIndex === idx;
            const accessibleLabel = buildItemAccessibleLabel(item);
            const classes = [
              "conversation-map-item",
              `conversation-map-item--${item.kind}`,
              item.role ? `conversation-map-item--${item.role}` : "",
              inViewport ? "is-in-viewport" : "",
              isDragTarget ? "is-drag-target" : "",
            ]
              .filter(Boolean)
              .join(" ");

            return (
              <button
                key={`${item.kind}-${item.id}`}
                ref={(el) => {
                  itemRefs.current[idx] = el;
                }}
                type="button"
                className={classes}
                title={accessibleLabel}
                aria-label={accessibleLabel}
                aria-current={inViewport ? "location" : undefined}
                data-map-kind={item.kind}
                data-map-role={item.role ?? undefined}
                data-target-bubble-id={item.target_bubble_id ?? undefined}
                onClick={() => navigateToItem(idx, false)}
                onKeyDown={(e) => handleKeyDown(e, idx)}
              >
                {item.kind === "thread_transition" ? (
                  <span className="conversation-map-transition-inner">
                    <MessageCircleText className="conversation-map-icon" aria-hidden="true" />
                    {mapOpen && (
                      <span className="conversation-map-label">
                        {item.mode_label?.trim() || item.label}
                      </span>
                    )}
                  </span>
                ) : item.kind === "comment" ? (
                  <span className="conversation-map-comment-inner">
                    <MessageSquare className="conversation-map-icon" aria-hidden="true" />
                    {mapOpen && <span className="conversation-map-label">{item.label}</span>}
                  </span>
                ) : item.kind === "anchor" ? (
                  <span className="conversation-map-anchor-inner">
                    <Bookmark className="conversation-map-icon" aria-hidden="true" />
                    {mapOpen && <span className="conversation-map-label">{item.label}</span>}
                  </span>
                ) : (
                  <span className="conversation-map-message-inner">
                    {item.role === "user" ? (
                      <User className="conversation-map-icon conversation-map-role-icon" aria-hidden="true" />
                    ) : (
                      <Bot className="conversation-map-icon conversation-map-role-icon" aria-hidden="true" />
                    )}
                    {mapOpen && <span className="conversation-map-label">{item.label}</span>}
                  </span>
                )}
              </button>
            );
          })
        )}
      </div>
    </nav>
  );
};
