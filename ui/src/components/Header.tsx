import { useState } from "react";
import { Bell, Bot, Focus, ScanBox, Settings, Sliders, Zap } from "lucide-react";
import type { AgentConfig } from "../api/types";

interface HeaderProps {
  configTemplate: AgentConfig | null;
  onOpenConfigTemplate: () => void;
  onOpenSystemSettings: () => void;
  focusMode: boolean;
  onToggleFocusMode: () => void;
}

export function Header({
  configTemplate,
  onOpenConfigTemplate,
  onOpenSystemSettings,
  focusMode,
  onToggleFocusMode,
}: HeaderProps) {
  const modelName = configTemplate?.model_name || "openai/gpt-oss-120b";
  const baseUrl = configTemplate?.inference.base_url || "OpenRouter";
  const [notifPermission, setNotifPermission] = useState<string>(() =>
    typeof Notification !== "undefined" ? Notification.permission : "unsupported"
  );

  const handleEnableNotifications = async () => {
    if (typeof Notification === "undefined") return;
    const res = await Notification.requestPermission();
    setNotifPermission(res);
  };

  return (
    <header className="app-header">
      <div className="header-left">
        <div className="brand-logo">
          <Bot className="size-5 text-sky-400" />
        </div>
        <div>
          <div className="brand-title">
            <h1>Seamus</h1>
            <span className="badge-agent">DeepAgent</span>
          </div>
          <div className="brand-meta">
            <Zap className="size-3 text-amber-400" />
            <span>{modelName}</span>
            <span className="meta-sep">&bull;</span>
            <span title={baseUrl}>{baseUrl.replace("https://", "")}</span>
            <span className="meta-sep">&bull;</span>
            <span>AG-UI SSE</span>
          </div>
        </div>
      </div>

      <div className="header-right" style={{ display: "flex", gap: "8px" }}>
        {notifPermission === "default" && (
          <button
            type="button"
            className="btn-header-action"
            onClick={() => void handleEnableNotifications()}
            title="Enable desktop notifications when an agent needs input"
          >
            <Bell className="size-4" />
            <span>Notify</span>
          </button>
        )}
        <button
          type="button"
          className="btn-header-action"
          onClick={onToggleFocusMode}
          title={focusMode ? "Developer mode" : "Focus mode on"}
          aria-label={focusMode ? "Developer mode" : "Focus mode on"}
          aria-pressed={focusMode}
        >
          {focusMode ? <Focus className="size-4" /> : <ScanBox className="size-4" />}
        </button>
        <button
          type="button"
          className="btn-header-action"
          onClick={onOpenSystemSettings}
          title="Edit System Settings"
        >
          <Sliders className="size-4" />
          <span>Settings</span>
        </button>
        <button
          type="button"
          className="btn-header-action"
          onClick={onOpenConfigTemplate}
          title="Edit singleton Config Template"
        >
          <Settings className="size-4" />
          <span>Config Template</span>
        </button>
      </div>
    </header>
  );
}

