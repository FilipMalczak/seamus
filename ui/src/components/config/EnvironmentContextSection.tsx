import { X } from "lucide-react";
import { CredentialPicker } from "./CredentialPicker";

interface EnvironmentContextSectionProps {
  draft: Record<string, any>;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

export function EnvironmentContextSection({
  draft,
  updateDraft,
}: EnvironmentContextSectionProps) {
  return (
    <div className="config-form">
      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">Sandbox Container Image</label>
          {draft.sandbox_image && (
            <button
              type="button"
              className="config-clear-btn"
              onClick={() =>
                updateDraft((d) => {
                  d.sandbox_image = null;
                })
              }
            >
              Reset to default
            </button>
          )}
        </div>
        <input
          type="text"
          className="config-input"
          value={draft.sandbox_image || ""}
          placeholder="seamus-sandbox:latest (default)"
          onChange={(e) => {
            const val = e.target.value.trim();
            updateDraft((d) => {
              d.sandbox_image = val === "" ? null : val;
            });
          }}
        />
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">Mounted Git Repositories (/projects/)</label>
          <button
            type="button"
            className="config-clear-btn"
            onClick={() =>
              updateDraft((d) => {
                if (!Array.isArray(d.repositories)) {
                  d.repositories = [];
                }
                d.repositories.push({
                  url: "",
                  branch: "main",
                });
              })
            }
          >
            + Add Repository
          </button>
        </div>
        <div className="text-xs text-zinc-400 mb-2">
          External Git repositories mounted under <code>/projects/&lt;name&gt;</code>. Assign a{" "}
          <code>login_password</code> or <code>ssh_key</code> credential to enable private mirrors
          and UI upstream pushes.
        </div>
        {Array.isArray(draft.repositories) && draft.repositories.length > 0 ? (
          <div className="space-y-2 mb-2">
            {draft.repositories.map((repo: any, idx: number) => (
              <div
                key={repo.id || idx}
                className="space-y-2 bg-zinc-900/60 p-2 rounded border border-zinc-800"
              >
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    className="config-input flex-1"
                    placeholder="Git URL (e.g. https://github.com/org/repo.git)"
                    value={repo.url || ""}
                    onChange={(e) =>
                      updateDraft((d) => {
                        d.repositories[idx].url = e.target.value;
                      })
                    }
                  />
                  <input
                    type="text"
                    className="config-input w-28"
                    placeholder="Branch"
                    value={repo.branch || "main"}
                    onChange={(e) =>
                      updateDraft((d) => {
                        d.repositories[idx].branch = e.target.value;
                      })
                    }
                  />
                  <button
                    type="button"
                    className="icon-btn text-rose-400 hover:text-rose-300"
                    title="Remove repository"
                    onClick={() =>
                      updateDraft((d) => {
                        d.repositories.splice(idx, 1);
                      })
                    }
                  >
                    <X className="size-4" />
                  </button>
                </div>
                <CredentialPicker
                  credential={repo.credential ?? null}
                  allowedTypes={["login_password", "ssh_key"]}
                  label="Git Credential (optional)"
                  placeholder="-- Anonymous (public repo) --"
                  onChangeCredential={(val) =>
                    updateDraft((d) => {
                      d.repositories[idx].credential = val;
                    })
                  }
                />
              </div>
            ))}
          </div>
        ) : (
          <div className="text-xs text-zinc-500 italic mb-2">
            No external repositories mounted.
          </div>
        )}
      </div>

      <div className="config-field">
        <div className="config-label-row">
          <label className="config-label">Rules &amp; Context Patterns (rules_patterns)</label>
          <button
            type="button"
            className="config-clear-btn"
            onClick={() =>
              updateDraft((d) => {
                if (!Array.isArray(d.rules_patterns)) {
                  d.rules_patterns = ["AGENTS.md", ".seamus/rules/**"];
                }
                d.rules_patterns.push("");
              })
            }
          >
            + Add Pattern
          </button>
        </div>
        <div className="text-xs text-zinc-400 mb-2">
          Glob patterns searched in <code>/workspace</code> and mounted{" "}
          <code>/projects/*</code>, injected into dynamic prompt{" "}
          <code>&lt;discovered_context&gt;</code>.
        </div>
        {Array.isArray(draft.rules_patterns) && draft.rules_patterns.length > 0 ? (
          <div className="space-y-2 mb-2">
            {draft.rules_patterns.map((pat: string, idx: number) => (
              <div
                key={idx}
                className="flex items-center gap-2 bg-zinc-900/60 p-2 rounded border border-zinc-800"
              >
                <input
                  type="text"
                  className="config-input flex-1"
                  placeholder="e.g. AGENTS.md or .seamus/rules/**"
                  value={pat || ""}
                  onChange={(e) =>
                    updateDraft((d) => {
                      d.rules_patterns[idx] = e.target.value;
                    })
                  }
                />
                <button
                  type="button"
                  className="icon-btn text-rose-400 hover:text-rose-300"
                  title="Remove pattern"
                  onClick={() =>
                    updateDraft((d) => {
                      d.rules_patterns.splice(idx, 1);
                    })
                  }
                >
                  <X className="size-4" />
                </button>
              </div>
            ))}
          </div>
        ) : (
          <div className="text-xs text-zinc-500 italic mb-2">
            No rules patterns defined (defaults to AGENTS.md and .seamus/rules/**).
          </div>
        )}
      </div>
    </div>
  );
}

