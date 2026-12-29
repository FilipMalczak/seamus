"""Unit tests for configuration models and template store."""

from pathlib import Path
from typing import Any

import pytest

from seamus.config.models import (
    AgentConfig,
    ArtifactsImplementation,
    InferenceConfig,
    InferenceFormat,
    OperationalMode,
    SkillsImplementation,
    TodoImplementation,
    ToolchainManifest,
    WebSearchImplementation,
)
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    resolve_skill_path,
)
from seamus.config.template import ConfigTemplateStore


def test_inference_config_defaults() -> None:
    cfg = InferenceConfig()
    assert cfg.format == InferenceFormat.OPENROUTER
    assert cfg.base_url == "https://openrouter.ai/api/v1"
    assert cfg.credential is None
    assert cfg.openrouter_session_tracking is True
    assert cfg.is_complete() is False
    assert cfg.requires_api_key() is True


def test_legacy_openrouter_auto_migration_and_fingerprint() -> None:
    legacy = InferenceConfig.model_validate(
        {
            "format": "openai",
            "base_url": "https://openrouter.ai/api/v1",
            "credential": "openrouter",
        }
    )
    assert legacy.format == InferenceFormat.OPENROUTER

    native = InferenceConfig(
        provider=InferenceFormat.OPENROUTER,
        base_url="https://openrouter.ai/api/v1",
        credential="openrouter",
    )
    assert (
        AgentConfig(inference=legacy, model_name="openai/gpt-oss-120b").execution_fingerprint()
        == AgentConfig(inference=native, model_name="openai/gpt-oss-120b").execution_fingerprint()
    )

    # Non-OpenRouter endpoint with legacy openai format is rejected
    with pytest.raises(ValueError, match="not currently supported"):
        InferenceConfig.model_validate(
            {
                "format": "openai",
                "base_url": "https://api.openai.com/v1",
                "credential": "openai-key",
            }
        )

    # Ollama stays OLLAMA
    ollama_cfg = InferenceConfig.model_validate(
        {"format": "ollama", "base_url": "http://localhost:11434/v1"}
    )
    assert ollama_cfg.provider == InferenceFormat.OLLAMA


def test_agent_config_completeness() -> None:
    incomplete = AgentConfig()
    assert incomplete.is_complete() is False
    assert incomplete.mode == "plan"
    with pytest.raises(ValueError, match="incomplete"):
        incomplete.validate_complete()

    complete = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="sk-test-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    assert complete.is_complete() is True
    # Should not raise
    complete.validate_complete()


def test_agent_config_copy_with_overrides() -> None:
    base = AgentConfig(
        inference=InferenceConfig(credential="base-key"),
        model_name="openai/gpt-oss-120b",
        mode="plan",
        system_prompt="Base prompt",
        todo_implementation=TodoImplementation.NONE,
        skills_implementation=SkillsImplementation.NONE,
        artifacts_implementation=ArtifactsImplementation.NONE,
    )
    overrides = AgentConfig(
        inference=InferenceConfig(credential="overridden-key"),
        model_name="custom/model",
        mode="chat",
        system_prompt="Overridden prompt",
        todo_implementation=TodoImplementation.DEEPAGENTS,
        skills_implementation=SkillsImplementation.DEEPAGENTS,
        artifacts_implementation=ArtifactsImplementation.SEAMUS,
    )
    derived = base.copy_with_overrides(overrides)

    assert derived.inference.credential == "overridden-key"
    assert derived.model_name == "custom/model"
    assert derived.mode == "chat"
    assert derived.system_prompt == "Overridden prompt"
    assert derived.todo_implementation == TodoImplementation.DEEPAGENTS
    assert derived.skills_implementation == SkillsImplementation.DEEPAGENTS
    assert derived.artifacts_implementation == ArtifactsImplementation.SEAMUS
    # Ensure original base was not mutated
    assert base.inference.credential == "base-key"
    assert base.model_name == "openai/gpt-oss-120b"
    assert base.mode == "plan"
    assert base.system_prompt == "Base prompt"
    assert base.todo_implementation == TodoImplementation.NONE
    assert base.skills_implementation == SkillsImplementation.NONE
    assert base.artifacts_implementation == ArtifactsImplementation.NONE
    assert base.thread_message_overlap == 5
    assert derived.thread_message_overlap == 5


def test_agent_config_thread_message_overlap() -> None:
    cfg = AgentConfig()
    assert cfg.thread_message_overlap == 5

    custom = AgentConfig(thread_message_overlap=12)
    assert custom.thread_message_overlap == 12


def test_agent_config_image_attachment_limits_defaults_and_serialization() -> None:
    config = AgentConfig()

    assert config.max_image_attachments == 5
    assert config.max_image_attachment_bytes == 20 * 1024 * 1024

    restored = AgentConfig.model_validate(config.model_dump(mode="json"))
    assert restored.max_image_attachments == 5
    assert restored.max_image_attachment_bytes == 20 * 1024 * 1024


def test_agent_config_image_attachment_limits_validate_and_override() -> None:
    with pytest.raises(ValueError):
        AgentConfig(max_image_attachments=-1)
    with pytest.raises(ValueError):
        AgentConfig(max_image_attachment_bytes=-1)

    base = AgentConfig()
    override = AgentConfig(max_image_attachments=3, max_image_attachment_bytes=8 * 1024 * 1024)
    derived = base.copy_with_overrides(override)
    assert derived.max_image_attachments == 3
    assert derived.max_image_attachment_bytes == 8 * 1024 * 1024


def test_agent_config_web_search_defaults_and_overrides() -> None:
    cfg = AgentConfig()
    assert cfg.web_search == WebSearchImplementation.DUCKDUCKGO

    disabled = AgentConfig(web_search=WebSearchImplementation.NONE)
    assert disabled.web_search == WebSearchImplementation.NONE

    derived = cfg.copy_with_overrides(disabled)
    assert derived.web_search == WebSearchImplementation.NONE

    # Base unchanged
    assert cfg.web_search == WebSearchImplementation.DUCKDUCKGO


def test_agent_config_rules_patterns_defaults_and_overrides() -> None:
    cfg = AgentConfig()
    assert cfg.rules_patterns == ["AGENTS.md", ".seamus/rules/**"]

    custom = AgentConfig(rules_patterns=["README.md", "guidelines/*.md"])
    assert custom.rules_patterns == ["README.md", "guidelines/*.md"]

    derived = cfg.copy_with_overrides(custom)
    assert derived.rules_patterns == ["README.md", "guidelines/*.md"]

    empty_overrides = AgentConfig()
    derived_preserve = custom.copy_with_overrides(empty_overrides)
    assert derived_preserve.rules_patterns == ["README.md", "guidelines/*.md"]


def test_agent_config_todo_and_skills_implementation_validation() -> None:
    from pydantic import ValidationError

    cfg = AgentConfig()
    assert cfg.todo_implementation == TodoImplementation.SEAMUS
    assert cfg.skills_implementation == SkillsImplementation.SEAMUS

    cfg_seamus = AgentConfig.model_validate(
        {"todo_implementation": "seamus", "skills_implementation": "seamus"}
    )
    assert cfg_seamus.todo_implementation == TodoImplementation.SEAMUS
    assert cfg_seamus.skills_implementation == SkillsImplementation.SEAMUS

    cfg_none = AgentConfig(
        todo_implementation=TodoImplementation.NONE,
        skills_implementation=SkillsImplementation.NONE,
    )
    assert cfg_none.todo_implementation == TodoImplementation.NONE
    assert cfg_none.skills_implementation == SkillsImplementation.NONE

    cfg_from_str = AgentConfig.model_validate(
        {"todo_implementation": "deepagents", "skills_implementation": "deepagents"}
    )
    assert cfg_from_str.todo_implementation == TodoImplementation.DEEPAGENTS
    assert cfg_from_str.skills_implementation == SkillsImplementation.DEEPAGENTS

    cfg_none_str = AgentConfig.model_validate(
        {"todo_implementation": "none", "skills_implementation": "none"}
    )
    assert cfg_none_str.todo_implementation == TodoImplementation.NONE
    assert cfg_none_str.skills_implementation == SkillsImplementation.NONE

    with pytest.raises(ValidationError):
        AgentConfig.model_validate({"todo_implementation": "unsupported_value"})

    with pytest.raises(ValidationError):
        AgentConfig.model_validate({"skills_implementation": "unsupported_value"})


def test_agent_config_artifacts_implementation_validation() -> None:
    from pydantic import ValidationError

    cfg = AgentConfig()
    assert cfg.artifacts_implementation == ArtifactsImplementation.SEAMUS

    cfg_seamus = AgentConfig.model_validate({"artifacts_implementation": "seamus"})
    assert cfg_seamus.artifacts_implementation == ArtifactsImplementation.SEAMUS

    cfg_none = AgentConfig(artifacts_implementation=ArtifactsImplementation.NONE)
    assert cfg_none.artifacts_implementation == ArtifactsImplementation.NONE

    cfg_none_str = AgentConfig.model_validate({"artifacts_implementation": "none"})
    assert cfg_none_str.artifacts_implementation == ArtifactsImplementation.NONE

    with pytest.raises(ValidationError):
        AgentConfig.model_validate({"artifacts_implementation": "unsupported_value"})


def test_config_template_store_crud() -> None:
    store = ConfigTemplateStore(
        initial_template=AgentConfig(
            inference=InferenceConfig(credential="initial-key"),
            model_name="test-model",
        )
    )
    current = store.get_template()
    assert current.inference.credential == "initial-key"
    assert current.model_name == "test-model"

    # Update template with full object and clearing credential
    new_template = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://api.openai.com/v1",
            credential=None,
        ),
        model_name="gpt-4o",
    )
    updated = store.set_template(new_template)
    assert updated.inference.credential is None
    assert updated.inference.base_url == "https://api.openai.com/v1"
    assert updated.model_name == "gpt-4o"
    assert updated.is_complete() is False


def test_system_settings_defaults_and_crud() -> None:
    settings = SystemSettings()
    assert settings.skill_directories == ["~/.seamus/skills", "~/.skills"]

    store = SystemSettingsStore(initial_settings=settings)
    assert store.get_settings().skill_directories == ["~/.seamus/skills", "~/.skills"]

    updated = store.set_settings(
        SystemSettings(skill_directories=["/opt/skills", "~/custom-skills"])
    )
    assert updated.skill_directories == ["/opt/skills", "~/custom-skills"]
    assert store.get_settings().skill_directories == ["/opt/skills", "~/custom-skills"]


def test_resolve_skill_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "user_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("SEAMUS_HOST_HOME", raising=False)

    existing_dir = fake_home / ".skills"
    existing_dir.mkdir()
    file_path = fake_home / "some_file.txt"
    file_path.write_text("hello")

    # Valid existing dir with ~
    resolved = resolve_skill_path("~/.skills")
    assert resolved == existing_dir.resolve()

    # Missing dir returns None
    assert resolve_skill_path("~/.nonexistent") is None

    # File rather than directory returns None
    assert resolve_skill_path("~/some_file.txt") is None

    # Empty or whitespace returns None
    assert resolve_skill_path("") is None
    assert resolve_skill_path("   ") is None

    # SEAMUS_HOST_HOME override for container environments
    container_host_home = tmp_path / "host_home"
    container_skills = container_host_home / ".seamus" / "skills"
    container_skills.mkdir(parents=True)
    monkeypatch.setenv("SEAMUS_HOST_HOME", str(container_host_home))

    assert resolve_skill_path("~/.seamus/skills") == container_skills.resolve()
    assert resolve_skill_path("~") == container_host_home.resolve()


def test_config_template_load_from_environment_preserves_secret_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from seamus.credentials import (
        ApiTokenCredential,
        CredentialsFile,
        CredentialStore,
        SecretLeaf,
        get_credential_store,
        reset_credential_store,
    )

    reset_credential_store(CredentialStore(initial_file=CredentialsFile()))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPEN_ROUTER_API_KEY", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENROUTER_API_KEY=${secret('/api-key/inference/openrouter')}\n",
        encoding="utf-8",
    )

    loaded = ConfigTemplateStore._load_from_environment(env_file=env_file)
    assert loaded.inference.credential == "openrouter"
    cred = get_credential_store().get("openrouter")
    assert isinstance(cred, ApiTokenCredential)
    assert isinstance(cred.token, SecretLeaf)
    assert cred.token.secret.path == "/api-key/inference/openrouter"


def test_config_template_load_from_environment_fresh_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from seamus.credentials import (
        ApiTokenCredential,
        CredentialsFile,
        CredentialStore,
        LiteralLeaf,
        LoginPasswordCredential,
        SecretLeaf,
        get_credential_store,
        reset_credential_store,
    )

    reset_credential_store(CredentialStore(initial_file=CredentialsFile()))
    for var in (
        "OPENROUTER_API_KEY",
        "OPEN_ROUTER_API_KEY",
        "OPENROUTER_MODEL",
        "MODEL_NAME",
        "DEFAULT_MODE",
        "SEAMUS_MODE",
    ):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    loaded = ConfigTemplateStore._load_from_environment(env_file=env_file)
    assert loaded.inference.format == InferenceFormat.OPENROUTER
    assert loaded.inference.base_url == "https://openrouter.ai/api/v1"
    assert loaded.inference.credential == "openrouter"
    assert loaded.model_name == "deepseek/deepseek-v4.1-flash-1017"
    assert loaded.mode == OperationalMode.CHAT.value
    assert loaded.persona == "coder"
    assert loaded.todo_implementation == TodoImplementation.SEAMUS
    assert loaded.skills_implementation == SkillsImplementation.SEAMUS
    assert loaded.web_search == WebSearchImplementation.DUCKDUCKGO
    assert loaded.artifacts_implementation == ArtifactsImplementation.NONE
    assert loaded.thread_message_overlap == 5
    assert len(loaded.repositories) == 1
    assert loaded.repositories[0].id == "df4a09ec"
    assert loaded.repositories[0].url == "https://github.com/FilipMalczak/seamus"
    assert loaded.repositories[0].branch == "master"
    assert loaded.repositories[0].credential == "github-seamus"
    assert loaded.daemons.naming.enabled is True
    assert loaded.daemons.naming.model == "openai/gpt-oss-20b"
    assert loaded.health.judge.enabled is True
    assert loaded.health.judge.model == "openai/gpt-oss-120b"

    cred_store = get_credential_store()
    openrouter_cred = cred_store.get("openrouter")
    assert isinstance(openrouter_cred, ApiTokenCredential)
    assert isinstance(openrouter_cred.token, SecretLeaf)
    assert openrouter_cred.token.secret.path == "/api-key/inference/openrouter"
    assert openrouter_cred.token.secret.field == "value"

    github_cred = cred_store.get("github-seamus")
    assert isinstance(github_cred, LoginPasswordCredential)
    assert isinstance(github_cred.username, LiteralLeaf)
    assert github_cred.username.literal == "filip.malczak"
    assert isinstance(github_cred.password, SecretLeaf)
    assert github_cred.password.secret.path == "/github/pat/seamus"
    assert github_cred.password.secret.field == "value"


def test_agent_config_sandbox_image() -> None:
    cfg = AgentConfig()
    assert cfg.sandbox_image is None

    custom = AgentConfig(sandbox_image="custom-sandbox:v1")
    assert custom.sandbox_image == "custom-sandbox:v1"

    derived = cfg.copy_with_overrides(custom)
    assert derived.sandbox_image == "custom-sandbox:v1"


def test_agent_config_toolchain_manifest() -> None:
    cfg = AgentConfig()
    assert cfg.toolchains is None

    custom = AgentConfig(toolchains=ToolchainManifest(java="25.0.5.1+2-tem"))
    assert custom.toolchains is not None
    assert custom.toolchains.java == "25.0.5.1+2-tem"

    derived = cfg.copy_with_overrides(custom)
    assert derived.toolchains is not None
    assert derived.toolchains.java == "25.0.5.1+2-tem"
    # Overrides are deep-copied, so later mutation cannot leak back into the source config.
    assert derived.toolchains is not custom.toolchains

    preserved = custom.copy_with_overrides(AgentConfig())
    assert preserved.toolchains is not None
    assert preserved.toolchains.java == "25.0.5.1+2-tem"


def test_toolchain_manifest_rejects_blank_and_template_versions() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        ToolchainManifest(python="")
    with pytest.raises(ValueError, match="Secret/template expressions"):
        ToolchainManifest(node="${NODE_VERSION}")


def test_toolchain_manifest_is_execution_relevant() -> None:
    base = AgentConfig(toolchains=ToolchainManifest())
    changed = base.copy_with_overrides(AgentConfig(toolchains=ToolchainManifest(python="3.14.4")))
    assert base.execution_fingerprint() != changed.execution_fingerprint()


def test_ollama_inference_config_completeness() -> None:
    # Format OLLAMA without API key is complete
    ollama_cfg = InferenceConfig(
        provider=InferenceFormat.OLLAMA,
        base_url="http://localhost:11434/v1",
    )
    assert ollama_cfg.is_complete() is True

    agent_cfg = AgentConfig(
        inference=ollama_cfg,
        model_name="llama3.2:3b",
    )
    assert agent_cfg.is_complete() is True
    # Should not raise
    agent_cfg.validate_complete()

    # Ollama without API key is complete
    ollama_local = InferenceConfig(
        provider=InferenceFormat.OLLAMA,
        base_url="http://127.0.0.1:11434/v1",
    )
    assert ollama_local.is_complete() is True

    # OpenRouter without API key is NOT complete
    remote_cfg = InferenceConfig(
        provider=InferenceFormat.OPENROUTER,
        base_url="https://openrouter.ai/api/v1",
        credential=None,
    )
    assert remote_cfg.is_complete() is False
    with pytest.raises(ValueError, match="inference.credential"):
        AgentConfig(inference=remote_cfg, model_name="openai/gpt-oss-120b").validate_complete()


def test_agent_config_execution_fingerprint_sensitivity() -> None:
    from seamus.config.models import (
        DaemonNamingConfig,
        DaemonsConfig,
        ExternalRepositoryConfig,
        HealthJudgeConfig,
        ReasoningEffort,
        SessionHealthConfig,
        WebSearchImplementation,
    )

    base = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="cred-1",
            reasoning_effort=ReasoningEffort.MEDIUM,
        ),
        model_name="openai/gpt-oss-120b",
        mode="plan",
        persona="coder",
        system_prompt="Be concise.",
    )
    base_fp = base.execution_fingerprint()

    # Mode, health, and daemon changes must NOT alter execution fingerprint
    cosmetic = base.model_copy(
        update={
            "mode": "chat",
            "daemons": DaemonsConfig(
                naming=DaemonNamingConfig(enabled=False),
            ),
            "health": SessionHealthConfig(
                judge=HealthJudgeConfig(enabled=False),
            ),
        }
    )
    assert cosmetic.execution_fingerprint() == base_fp

    # Execution-relevant fields MUST alter the fingerprint
    assert base.model_copy(update={"model_name": "gpt-4o"}).execution_fingerprint() != base_fp
    assert (
        base.model_copy(
            update={"inference": base.inference.model_copy(update={"credential": "cred-2"})}
        ).execution_fingerprint()
        != base_fp
    )
    assert (
        base.model_copy(
            update={
                "inference": base.inference.model_copy(
                    update={"reasoning_effort": ReasoningEffort.HIGH}
                )
            }
        ).execution_fingerprint()
        != base_fp
    )
    assert base.model_copy(update={"persona": "designer"}).execution_fingerprint() != base_fp
    assert (
        base.model_copy(update={"system_prompt": "New prompt"}).execution_fingerprint() != base_fp
    )
    assert (
        base.model_copy(
            update={"todo_implementation": TodoImplementation.NONE}
        ).execution_fingerprint()
        != base_fp
    )
    assert (
        base.model_copy(
            update={"skills_implementation": SkillsImplementation.NONE}
        ).execution_fingerprint()
        != base_fp
    )
    assert (
        base.model_copy(
            update={"artifacts_implementation": ArtifactsImplementation.NONE}
        ).execution_fingerprint()
        != base_fp
    )
    assert (
        base.model_copy(update={"web_search": WebSearchImplementation.NONE}).execution_fingerprint()
        != base_fp
    )
    assert base.model_copy(update={"thread_message_overlap": 10}).execution_fingerprint() != base_fp
    assert (
        base.model_copy(
            update={"repositories": [ExternalRepositoryConfig(url="https://example.com/a.git")]}
        ).execution_fingerprint()
        != base_fp
    )
    assert base.model_copy(update={"sandbox_image": "custom:v2"}).execution_fingerprint() != base_fp
    assert (
        base.model_copy(update={"rules_patterns": ["CUSTOM.md"]}).execution_fingerprint() != base_fp
    )
    assert (
        base.model_copy(update={"disabled_tools": ["execute"]}).execution_fingerprint() != base_fp
    )


def test_copy_with_overrides_carries_subagents() -> None:
    from seamus.config.models import AgentConfig, SubagentsImplementation

    base = AgentConfig()
    assert base.subagents == SubagentsImplementation.DEEPAGENTS
    overridden = base.copy_with_overrides(AgentConfig(subagents=SubagentsImplementation.NONE))
    assert overridden.subagents == SubagentsImplementation.NONE
    assert overridden.execution_fingerprint()["subagents"] == "none"
    assert overridden.execution_fingerprint() != base.execution_fingerprint()


def test_budget_rule_validators() -> None:
    from decimal import Decimal

    from seamus.config.models import BudgetRule

    session_rule = BudgetRule(scope="session", token_limit=1000, token_kind="total")
    assert session_rule.thresholds == [0.8, 0.95]
    assert session_rule.include_daemons is True
    assert session_rule.follow_forks is True
    assert len(session_rule.id) == 8

    usd_rule = BudgetRule(scope="agent", usd_limit=Decimal("5.00"))
    assert usd_rule.token_limit is None
    assert usd_rule.token_kind is None

    with pytest.raises(ValueError, match="exactly one of"):
        BudgetRule(scope="session")
    with pytest.raises(ValueError, match="exactly one of"):
        BudgetRule(
            scope="session",
            usd_limit=Decimal("1"),
            token_limit=10,
            token_kind="total",
        )
    with pytest.raises(ValueError, match="greater than zero"):
        BudgetRule(scope="session", usd_limit=Decimal("0"))
    with pytest.raises(ValueError, match="greater than zero"):
        BudgetRule(scope="session", token_limit=0, token_kind="total")
    with pytest.raises(ValueError, match="'token_kind' is required"):
        BudgetRule(scope="session", token_limit=100)
    with pytest.raises(ValueError, match="only valid together"):
        BudgetRule(scope="session", usd_limit=Decimal("1"), token_kind="total")
    with pytest.raises(ValueError, match="'mode' is required"):
        BudgetRule(scope="mode", token_limit=100, token_kind="total")
    with pytest.raises(ValueError, match="only valid when the rule scope is 'mode'"):
        BudgetRule(scope="session", mode="plan", token_limit=100, token_kind="total")
    with pytest.raises(ValueError, match="at least one fraction"):
        BudgetRule(scope="session", token_limit=100, token_kind="total", thresholds=[])
    with pytest.raises(ValueError, match="strictly between 0 and 1"):
        BudgetRule(scope="session", token_limit=100, token_kind="total", thresholds=[1.0])
    with pytest.raises(ValueError, match="strictly between 0 and 1"):
        BudgetRule(scope="session", token_limit=100, token_kind="total", thresholds=[0.0])
    with pytest.raises(ValueError, match="strictly increasing"):
        BudgetRule(scope="session", token_limit=100, token_kind="total", thresholds=[0.9, 0.5])

    mode_rule = BudgetRule(scope="mode", mode="execute", token_limit=100, token_kind="output")
    assert mode_rule.mode == "execute"


def test_budget_config_validators() -> None:
    from seamus.config.models import BudgetConfig, BudgetRule

    empty = BudgetConfig()
    assert empty.rules == []
    assert empty.on_exhausted == "pause"
    assert empty.when_over_budget == "nothing"
    assert empty.grace_inferences == 1
    assert empty.complaint_interval_inferences == 10

    rule = BudgetRule(id="abc12345", scope="session", token_limit=100, token_kind="total")
    cfg = BudgetConfig(rules=[rule])
    assert cfg.rules[0].id == "abc12345"

    with pytest.raises(ValueError, match="Duplicate budget rule id"):
        BudgetConfig(rules=[rule, rule.model_copy()])
    with pytest.raises(ValueError, match=r"budget.rules\[\].id"):
        BudgetConfig(
            rules=[BudgetRule(id="${SECRET}", scope="session", token_limit=1, token_kind="total")]
        )
    with pytest.raises(ValueError, match=r"budget.rules\[\].mode"):
        BudgetConfig(
            rules=[BudgetRule(scope="mode", mode="${SECRET}", token_limit=1, token_kind="total")]
        )


def test_budget_config_soft_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from seamus.config.models import BudgetConfig

    with caplog.at_level(logging.WARNING):
        BudgetConfig(grace_inferences=3, on_exhausted="pause")
        BudgetConfig(complaint_interval_inferences=4, when_over_budget="reset")
    messages = [rec.getMessage() for rec in caplog.records]
    assert any("grace_inferences" in m for m in messages)
    assert any("complaint_interval_inferences" in m for m in messages)

    with caplog.at_level(logging.WARNING):
        caplog.clear()
        BudgetConfig(grace_inferences=1, on_exhausted="grace_then_pause")
        BudgetConfig(grace_inferences=2, on_exhausted="grace_then_pause")
    # No warning: the value is meaningful for this policy.
    assert not any("grace_inferences" in rec.getMessage() for rec in caplog.records)


def test_budget_config_copy_with_overrides_and_fingerprint() -> None:
    from decimal import Decimal

    from seamus.config.models import AgentConfig, BudgetConfig, BudgetRule

    base = AgentConfig()
    base_fp = base.execution_fingerprint()
    assert base.budget.rules == []

    rule = BudgetRule(scope="session", usd_limit=Decimal("2.5"))
    overridden = base.copy_with_overrides(
        AgentConfig(budget=BudgetConfig(rules=[rule], on_exhausted="autoresume"))
    )
    assert len(overridden.budget.rules) == 1
    assert overridden.budget.rules[0].usd_limit == Decimal("2.5")
    assert overridden.budget.on_exhausted == "autoresume"
    # Budget changes must never fork a RECONFIGURE.
    assert overridden.execution_fingerprint() == base_fp

    merged = overridden.copy_with_overrides(AgentConfig(budget=BudgetConfig(grace_inferences=2)))
    # Unset sub-fields fall back to the current rule list.
    assert merged.budget.grace_inferences == 2
    assert len(merged.budget.rules) == 1

    cleared = overridden.copy_with_overrides(AgentConfig(budget=BudgetConfig(rules=[])))
    assert cleared.budget.rules == []


def test_no_subagent_middleware_removes_task_tool() -> None:
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from seamus.harness.runner import NoSubAgentMiddleware

    def _tool_names(middleware: list[Any]) -> set[str]:
        graph = create_deep_agent(
            model=FakeListChatModel(responses=["ok"]),
            tools=[],
            middleware=middleware,
        )
        tools_node = graph.nodes.get("tools")
        bound = getattr(tools_node, "bound", None)
        tools_dict = (
            getattr(bound, "tools_by_name", None) or getattr(bound, "_tools_by_name", None) or {}
        )
        return set(tools_dict.keys())

    with_task = _tool_names([])
    without_task = _tool_names([NoSubAgentMiddleware()])
    assert "task" in with_task
    assert "task" not in without_task
    # Harness tools provided by the DeepAgents stack are untouched.
    assert {"write_file", "read_file"} <= without_task
