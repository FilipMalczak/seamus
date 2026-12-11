import type {
  AgentConfig,
  ArtifactsImplementation,
  SkillsImplementation,
  SubagentsImplementation,
  TodoImplementation,
  WebSearchImplementation,
} from "../../api/types";

interface HarnessBehaviorSectionProps {
  draft: Record<string, any>;
  initialConfig: AgentConfig;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

export function HarnessBehaviorSection({
  draft,
  initialConfig,
  updateDraft,
}: HarnessBehaviorSectionProps) {
  const currentTodoImpl: TodoImplementation =
    draft.todo_implementation ?? initialConfig.todo_implementation ?? "deepagents";
  const currentSkillsImpl: SkillsImplementation =
    draft.skills_implementation ?? initialConfig.skills_implementation ?? "seamus";
  const currentOperationalMode = draft.mode ?? initialConfig.mode ?? "plan";
  const currentPersona = draft.persona ?? initialConfig.persona ?? "coder";
  const currentWebSearch: WebSearchImplementation =
    draft.web_search ?? initialConfig.web_search ?? "duckduckgo";
  const currentArtifactsImpl: ArtifactsImplementation =
    draft.artifacts_implementation ?? initialConfig.artifacts_implementation ?? "seamus";
  const currentSubagents: SubagentsImplementation =
    draft.subagents ?? initialConfig.subagents ?? "deepagents";
  const currentOverlap =
    draft.thread_message_overlap ?? initialConfig.thread_message_overlap ?? 5;
  const currentPlanSupervisionInterval =
    draft.plan_supervision_interval !== undefined
      ? draft.plan_supervision_interval
      : initialConfig.plan_supervision_interval !== undefined
        ? initialConfig.plan_supervision_interval
        : 10;
  const currentSystemPrompt =
    draft.system_prompt !== undefined
      ? draft.system_prompt
      : initialConfig.system_prompt ?? null;

  return (
    <div className="config-form">
      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Default Operational Mode</label>
          <select
            className="config-select"
            value={currentOperationalMode}
            onChange={(e) =>
              updateDraft((d) => {
                d.mode = e.target.value;
              })
            }
          >
            <option value="plan">plan (3-phase Discuss &gt; Make &gt; Execute workflow)</option>
            <option value="chat">chat (Direct conversational/coding mode)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Agent Persona</label>
          <input
            type="text"
            className="config-input"
            value={currentPersona}
            placeholder="coder"
            onChange={(e) =>
              updateDraft((d) => {
                d.persona = e.target.value;
              })
            }
          />
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Todo Implementation</label>
          <select
            className="config-select"
            value={currentTodoImpl}
            onChange={(e) =>
              updateDraft((d) => {
                d.todo_implementation = e.target.value;
              })
            }
          >
            <option value="seamus">seamus (Native LMXML)</option>
            <option value="deepagents">deepagents (TodoListMiddleware)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Skills Implementation</label>
          <select
            className="config-select"
            value={currentSkillsImpl}
            onChange={(e) =>
              updateDraft((d) => {
                d.skills_implementation = e.target.value;
              })
            }
          >
            <option value="seamus">seamus (Native LMXML with load/unload)</option>
            <option value="deepagents">deepagents (SkillsMiddleware)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Artifacts Support</label>
          <select
            className="config-select"
            value={currentArtifactsImpl}
            onChange={(e) =>
              updateDraft((d) => {
                d.artifacts_implementation = e.target.value;
              })
            }
          >
            <option value="seamus">seamus (A2UI &amp; interactive artifacts enabled)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>

        <div className="config-field">
          <label className="config-label">Subagents</label>
          <select
            className="config-select"
            value={currentSubagents}
            onChange={(e) =>
              updateDraft((d) => {
                d.subagents = e.target.value;
              })
            }
          >
            <option value="deepagents">deepagents (task tool with general-purpose agent)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Web Search</label>
          <select
            className="config-select"
            value={currentWebSearch}
            onChange={(e) =>
              updateDraft((d) => {
                d.web_search = e.target.value;
              })
            }
          >
            <option value="duckduckgo">duckduckgo (DuckDuckGo Search & Extraction)</option>
            <option value="none">none (Disabled)</option>
          </select>
        </div>
      </div>

      <div className="config-form-row">
        <div className="config-field">
          <label className="config-label">Thread Message Overlap</label>
          <input
            type="number"
            min={0}
            className="config-input"
            value={currentOverlap}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              updateDraft((d) => {
                d.thread_message_overlap = Number.isNaN(parsed) ? 0 : Math.max(0, parsed);
              });
            }}
          />
        </div>

        <div className="config-field">
          <label className="config-label">Plan Supervision Interval (inferences)</label>
          <input
            type="number"
            min={1}
            className="config-input"
            placeholder="Disabled (blank)"
            value={currentPlanSupervisionInterval ?? ""}
            onChange={(e) => {
              const raw = e.target.value.trim();
              if (raw === "") {
                updateDraft((d) => {
                  d.plan_supervision_interval = null;
                });
                return;
              }
              const parsed = parseInt(raw, 10);
              updateDraft((d) => {
                d.plan_supervision_interval = Number.isNaN(parsed) ? null : Math.max(1, parsed);
              });
            }}
          />
        </div>
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">Custom System Prompt</label>
          {currentSystemPrompt !== null && (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  d.system_prompt = null;
                })
              }
            >
              Clear (set null)
            </button>
          )}
        </div>
        <textarea
          className="config-textarea"
          rows={4}
          value={currentSystemPrompt ?? ""}
          placeholder="Optional custom instructions injected into <custom_instructions>..."
          onChange={(e) => {
            const val = e.target.value;
            updateDraft((d) => {
              d.system_prompt = val === "" ? null : val;
            });
          }}
        />
      </div>
    </div>
  );
}

