import { X } from "lucide-react";
import { CredentialPicker } from "./CredentialPicker";

interface EnvironmentContextSectionProps {
  draft: Record<string, any>;
  updateDraft: (updater: (draft: Record<string, any>) => void) => void;
}

function deriveMountName(url: string | undefined): string | null {
  if (!url) return null;
  const cleaned = url.trim().replace(/\/+$/, "").replace(/\.git$/, "");
  const last = cleaned.split(/[/:]/).pop();
  return last && last.length > 0 ? last : null;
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

      <div className="config-field config-section-divider">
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
        <div className="config-help-text">
          External Git repositories mounted under <code>/projects/&lt;name&gt;</code>. Assign a{" "}
          <code>login_password</code> or <code>ssh_key</code> credential to enable private mirrors
          and UI upstream pushes.
        </div>
        {Array.isArray(draft.repositories) && draft.repositories.length > 0 ? (
          <div className="config-item-list">
            {draft.repositories.map((repo: any, idx: number) => {
              const mountName = deriveMountName(repo.url);
              return (
                <div key={repo.id || idx} className="config-item-card">
                  <div className="config-item-card-header">
                    <div className="config-item-card-title">
                      <span className="config-item-index">Repository #{idx + 1}</span>
                      {mountName && (
                        <code className="config-item-mount-pill">/projects/{mountName}</code>
                      )}
                    </div>
                    <button
                      type="button"
                      className="config-item-remove-btn"
                      title="Remove repository"
                      onClick={() =>
                        updateDraft((d) => {
                          d.repositories.splice(idx, 1);
                        })
                      }
                    >
                      <X className="config-btn-icon" />
                    </button>
                  </div>
                  <div className="config-repo-inputs-row">
                    <input
                      type="text"
                      className="config-input config-repo-url-input"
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
                      className="config-input config-repo-branch-input"
                      placeholder="Branch"
                      value={repo.branch || "main"}
                      onChange={(e) =>
                        updateDraft((d) => {
                          d.repositories[idx].branch = e.target.value;
                        })
                      }
                    />
                  </div>
                  <div className="config-item-subdivider">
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
                  <div className="config-item-subdivider">
                    <CredentialPicker
                      credential={repo.forge_credential ?? null}
                      allowedTypes={["api_token"]}
                      label="Forge API Token Credential (optional)"
                      placeholder="-- None (PR creation disabled) --"
                      onChangeCredential={(val) =>
                        updateDraft((d) => {
                          d.repositories[idx].forge_credential = val;
                        })
                      }
                    />
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="config-empty-note">No external repositories mounted.</div>
        )}

        <div className="config-field" style={{ marginTop: "0.75rem" }}>
          <label className="config-checkbox-row">
            <input
              type="checkbox"
              checked={(draft.close_prs_on_archive ?? true) === true}
              onChange={(e) =>
                updateDraft((d) => {
                  d.close_prs_on_archive = e.target.checked;
                })
              }
            />
            <span>Auto-close open external PRs when archiving session</span>
          </label>
          <div className="config-help-text">
            When enabled, archiving a session automatically closes any open external forge PRs (and
            their Gitea session-fork twins).
          </div>
        </div>
      </div>

      <div className="config-field config-section-divider">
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
        <div className="config-help-text">
          Glob patterns searched in <code>/workspace</code> and mounted{" "}
          <code>/projects/*</code>, injected into dynamic prompt{" "}
          <code>&lt;discovered_context&gt;</code>.
        </div>
        {Array.isArray(draft.rules_patterns) && draft.rules_patterns.length > 0 ? (
          <div className="config-pattern-list">
            {draft.rules_patterns.map((pat: string, idx: number) => (
              <div key={idx} className="config-pattern-row">
                <input
                  type="text"
                  className="config-input config-pattern-input"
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
                  className="config-item-remove-btn"
                  title="Remove pattern"
                  onClick={() =>
                    updateDraft((d) => {
                      d.rules_patterns.splice(idx, 1);
                    })
                  }
                >
                  <X className="config-btn-icon" />
                </button>
              </div>
            ))}
          </div>
        ) : (
          <div className="config-empty-note">
            No rules patterns defined (defaults to AGENTS.md and .seamus/rules/**).
          </div>
        )}
      </div>
    </div>
  );
}

