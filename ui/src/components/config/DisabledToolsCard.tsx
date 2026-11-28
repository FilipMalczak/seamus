import { ExternalLink } from "lucide-react";

interface DisabledToolsCardProps {
  disabledTools: string[];
  canNavigateToInspector: boolean;
  onNavigateToInspector?: () => void;
}

export function DisabledToolsCard({
  disabledTools,
  canNavigateToInspector,
  onNavigateToInspector,
}: DisabledToolsCardProps) {
  return (
    <div className="config-readonly-content">
      <p className="config-readonly-note">
        Tools are enabled or disabled per session in the Agent Inspector. Changes made there are
        stored in <code>disabled_tools</code>.
      </p>

      {disabledTools.length > 0 ? (
        <div className="config-readonly-pills">
          {disabledTools.map((toolName) => (
            <span key={toolName} className="config-readonly-pill">
              <code>{toolName}</code>
            </span>
          ))}
        </div>
      ) : (
        <div className="text-xs text-zinc-500 italic">
          No tools disabled (all session tools enabled).
        </div>
      )}

      <div className="config-readonly-actions">
        <button
          type="button"
          className="config-readonly-link-btn"
          disabled={!canNavigateToInspector || !onNavigateToInspector}
          onClick={() => onNavigateToInspector?.()}
          title={
            canNavigateToInspector
              ? "Open Inspector → Tools"
              : "Select an active session to manage tools in the Inspector"
          }
        >
          <ExternalLink className="size-3.5" />
          <span>Manage in Inspector → Tools</span>
        </button>
        {!canNavigateToInspector && (
          <span className="config-readonly-hint">
            Select an active session to manage tools in the Inspector.
          </span>
        )}
      </div>
    </div>
  );
}

