import { ExternalLink } from "lucide-react";
import type { SteerableConfig } from "../../api/types";

interface SteerableConfigCardProps {
  steerable?: SteerableConfig;
  canNavigateToInspector: boolean;
  onNavigateToInspector?: () => void;
}

export function SteerableConfigCard({
  steerable,
  canNavigateToInspector,
  onNavigateToInspector,
}: SteerableConfigCardProps) {
  const strategy = steerable?.empty_queue_strategy ?? "wait";
  const waitTimeout = steerable?.wait_timeout ?? 300;
  const defaultResponse = steerable?.default_response ?? "No scripted response available.";

  return (
    <div className="config-readonly-content">
      <p className="config-readonly-note">
        Steerable response queues and empty-queue strategies are controlled live in the Agent
        Inspector.
      </p>

      <div className="config-readonly-kv-grid">
        <div className="config-readonly-kv">
          <span className="config-readonly-k">Empty Queue Strategy</span>
          <code className="config-readonly-v">{strategy}</code>
        </div>
        <div className="config-readonly-kv">
          <span className="config-readonly-k">Wait Timeout</span>
          <code className="config-readonly-v">{waitTimeout}s</code>
        </div>
        <div className="config-readonly-kv config-readonly-kv-full">
          <span className="config-readonly-k">Default Response</span>
          <code className="config-readonly-v">{defaultResponse}</code>
        </div>
      </div>

      <div className="config-readonly-actions">
        <button
          type="button"
          className="config-readonly-link-btn"
          disabled={!canNavigateToInspector || !onNavigateToInspector}
          onClick={() => onNavigateToInspector?.()}
          title={
            canNavigateToInspector
              ? "Open Inspector → Steerable"
              : "Select an active session to configure steerable models in the Inspector"
          }
        >
          <ExternalLink className="size-3.5" />
          <span>Configure in Inspector → Steerable</span>
        </button>
        {!canNavigateToInspector && (
          <span className="config-readonly-hint">
            Select an active session to configure steerable models in the Inspector.
          </span>
        )}
      </div>
    </div>
  );
}

