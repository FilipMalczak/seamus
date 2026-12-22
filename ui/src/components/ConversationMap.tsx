import { useEffect, useMemo, useRef, useState } from "react";
import { fetchMap } from "../api/client";
import type { MapItem } from "../api/types";

export interface ConversationMapViewport {
  firstBubbleId: string | null;
  lastBubbleId: string | null;
}

interface ConversationMapProps {
  agentId: string | null;
  sessionId: string | null;
  attemptId?: string | null;
  archived?: boolean;
  viewport: ConversationMapViewport;
  onNavigate: (bubbleId: string) => void;
}

export function shouldShowConversationMap(
  focusMode: boolean,
  isSessionView: boolean,
  activeTab: string,
): boolean {
  return focusMode && isSessionView && activeTab === "chat";
}

export function ConversationMap({ agentId, sessionId, attemptId, archived = false, viewport, onNavigate }: ConversationMapProps) {
  const [items, setItems] = useState<MapItem[]>([]);
  useEffect(() => {
    let active = true;
    setItems([]);
    if (!agentId || !sessionId) return () => { active = false; };
    void fetchMap(agentId, sessionId, attemptId, archived)
      .then((response) => { if (active) setItems(response); })
      .catch((error) => { console.error("Failed to load conversation map:", error); });
    return () => { active = false; };
  }, [agentId, sessionId, attemptId, archived]);
  const trackRef = useRef<HTMLDivElement>(null);
  const indexById = useMemo(
    () => new Map(items.map((item, index) => [item.id, index])),
    [items],
  );
  const visibleRange = useMemo(() => {
    const first = viewport.firstBubbleId ? indexById.get(viewport.firstBubbleId) : undefined;
    const last = viewport.lastBubbleId ? indexById.get(viewport.lastBubbleId) : undefined;
    if (first === undefined || last === undefined) return null;
    return {
      top: (Math.min(first, last) / Math.max(items.length, 1)) * 100,
      height: (Math.max(1, Math.abs(last - first) + 1) / Math.max(items.length, 1)) * 100,
    };
  }, [indexById, items.length, viewport.firstBubbleId, viewport.lastBubbleId]);

  const targetForItem = (index: number): string => {
    const item = items[index];
    if (!item) return "";
    if (item.kind === "message") return item.id;
    const preferredDirection = item.kind === "transition" ? 1 : -1;
    for (const direction of [preferredDirection, -preferredDirection]) {
      for (let distance = 1; distance < items.length; distance += 1) {
        const candidate = items[index + distance * direction];
        if (candidate?.kind === "message") return candidate.id;
      }
    }
    return item.id;
  };

  const navigateAt = (clientY: number) => {
    const track = trackRef.current;
    if (!track || items.length === 0) return;
    const rect = track.getBoundingClientRect();
    const index = Math.max(0, Math.min(items.length - 1,
      Math.floor(((clientY - rect.top) / Math.max(rect.height, 1)) * items.length)));
    onNavigate(targetForItem(index));
  };

  return (
    <aside className="conversation-map" aria-label="Conversation map">
      <div
        ref={trackRef}
        className="conversation-map-track"
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.currentTarget.setPointerCapture(event.pointerId);
          navigateAt(event.clientY);
        }}
        onPointerMove={(event) => {
          if (event.buttons === 1) navigateAt(event.clientY);
        }}
        role="group"
        aria-label="Conversation positions"
      >
        {visibleRange && (
          <div
            className="conversation-map-viewport"
            style={{ top: `${visibleRange.top}%`, height: `${visibleRange.height}%` }}
            aria-hidden="true"
          />
        )}
        {items.map((item, index) => (
          <button
            key={`${item.id}-${index}`}
            type="button"
            className={`conversation-map-marker conversation-map-marker-${item.kind}`}
            style={{ top: `${(index / Math.max(items.length, 1)) * 100}%` }}
            aria-label={`${item.label ?? item.kind}; jump to conversation position ${index + 1} of ${items.length}`}
            title={item.label ?? item.kind}
            onClick={(event) => {
              event.stopPropagation();
              onNavigate(targetForItem(index));
            }}
          />
        ))}
      </div>
      <span className="conversation-map-label">Map</span>
    </aside>
  );
}
