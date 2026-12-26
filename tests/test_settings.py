"""Unit tests for SystemSettings models, batch size defaults, and validation."""

import pytest
from pydantic import ValidationError

from seamus.config.settings import SystemSettings, SystemSettingsStore


def test_system_settings_defaults() -> None:
    settings = SystemSettings()
    assert settings.show_tree_costs is True
    assert settings.api_batch_size == 50
    assert settings.ui_batch_size == 200
    assert settings.memory_batch_size == 300


def test_system_settings_validation_constraints() -> None:
    # Valid custom settings
    valid = SystemSettings(api_batch_size=20, ui_batch_size=100, memory_batch_size=150)
    assert valid.api_batch_size == 20
    assert valid.ui_batch_size == 100
    assert valid.memory_batch_size == 150

    # Equal is allowed
    equal = SystemSettings(api_batch_size=50, ui_batch_size=50, memory_batch_size=50)
    assert equal.api_batch_size == 50

    # api_batch_size > ui_batch_size fails
    with pytest.raises(ValidationError) as exc:
        SystemSettings(api_batch_size=250, ui_batch_size=200, memory_batch_size=300)
    assert "api_batch_size (250) cannot exceed ui_batch_size (200)" in str(exc.value)

    # ui_batch_size > memory_batch_size fails
    with pytest.raises(ValidationError) as exc:
        SystemSettings(api_batch_size=50, ui_batch_size=400, memory_batch_size=300)
    assert "ui_batch_size (400) cannot exceed memory_batch_size (300)" in str(exc.value)


def test_system_settings_store_update() -> None:
    store = SystemSettingsStore(initial_settings=SystemSettings())
    updated = store.set_settings(
        SystemSettings(
            show_tree_costs=False,
            api_batch_size=40,
            ui_batch_size=150,
            memory_batch_size=250,
        )
    )
    assert updated.show_tree_costs is False
    assert store.get_settings().show_tree_costs is False
    assert updated.api_batch_size == 40
    assert store.get_settings().ui_batch_size == 150


def test_system_settings_recursion_limit_default_and_runner_resolution() -> None:
    """SystemSettings exposes recursion_limit (default 5000) and runner reads it dynamically."""
    from unittest.mock import MagicMock
    from uuid import uuid4

    from seamus.config.models import AgentConfig, InferenceConfig, InferenceProvider
    from seamus.config.settings import reset_system_settings_store
    from seamus.domain.entities import Session
    from seamus.harness.runner import SessionAgentRunner

    defaults = SystemSettings()
    assert defaults.recursion_limit == 5000

    with pytest.raises(ValidationError):
        SystemSettings(recursion_limit=0)

    ws_mgr = MagicMock()
    ws_mgr.settings.enabled = False
    ws_mgr.read_system_settings.return_value = None

    store = SystemSettingsStore(
        initial_settings=SystemSettings(recursion_limit=2500), workspace_manager=ws_mgr
    )
    reset_system_settings_store(store)
    try:
        cfg = AgentConfig(
            inference=InferenceConfig(
                provider=InferenceProvider.STEERABLE, base_url="http://steerable"
            ),
            model_name="test-model",
        )
        session = Session(agent_id=uuid4(), config=cfg)
        runner = SessionAgentRunner(session=session, agent=MagicMock())
        assert runner.recursion_limit == 2500

        store.set_settings(SystemSettings(recursion_limit=8000))
        assert runner.recursion_limit == 8000
    finally:
        reset_system_settings_store(None)
