"""REST API endpoints for typed credentials under /api/v-alpha/credentials."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, TypeAdapter

from seamus.config.template import get_config_template_store
from seamus.credentials import (
    Credential,
    CredentialExposure,
    CredentialStatus,
    CredentialType,
    LiteralLeaf,
    SecretLeaf,
    get_credential_resolver,
    get_credential_store,
    iter_credential_leaves,
)
from seamus.harness.store import get_harness_store

router = APIRouter(prefix="/credentials", tags=["credentials"])
logger = logging.getLogger(__name__)

_CREDENTIAL_ADAPTER: TypeAdapter[Credential] = TypeAdapter(Credential)


class CredentialItemResponse(BaseModel):
    """API representation of a credential with redacted leaf values and health status."""

    id: str
    type: CredentialType
    description: str | None = None
    exposure: CredentialExposure = CredentialExposure.NEVER
    archived: bool = False
    leaves: dict[str, dict[str, Any]] = Field(default_factory=dict)
    status: CredentialStatus = CredentialStatus.OK
    status_reason: str | None = None
    used_by_count: int = 0


class CredentialListResponse(BaseModel):
    """List of configured credentials."""

    credentials: list[CredentialItemResponse]


class CredentialImpactResponse(BaseModel):
    """Entities referencing a given credential ID."""

    id: str
    template: bool = False
    agent_ids: list[str] = Field(default_factory=list)
    session_ids: list[str] = Field(default_factory=list)
    total_count: int = 0


def _redact_leaves(cred: Credential) -> dict[str, dict[str, Any]]:
    redacted: dict[str, dict[str, Any]] = {}
    for field_name, leaf in iter_credential_leaves(cred):
        if isinstance(leaf, LiteralLeaf):
            redacted[field_name] = {"$literal": True}
        elif isinstance(leaf, SecretLeaf):
            redacted[field_name] = {
                "$secret": {
                    "path": leaf.secret.path,
                    "field": leaf.secret.field,
                }
            }
    return redacted


def _collect_usage_counts(cred_id: str) -> dict[str, Any]:
    store = get_credential_store()
    template_cfg = get_config_template_store().get_template()
    harness = get_harness_store()
    agents = harness.list_agents()
    sessions = [s for a in agents for s in a.sessions.values()]
    return store.compute_usage(
        cred_id,
        config_template=template_cfg,
        agents=agents,
        sessions=sessions,
    )


async def _to_item_response(
    cred: Credential, *, force_check: bool = False
) -> CredentialItemResponse:
    resolver = get_credential_resolver()
    cred_status, reason = await resolver.check_status_async(
        cred.id,
        expected_type=cred.type,
        force=force_check,
    )
    usage = _collect_usage_counts(cred.id)
    return CredentialItemResponse(
        id=cred.id,
        type=cred.type,
        description=cred.description,
        exposure=cred.exposure,
        archived=cred.archived,
        leaves=_redact_leaves(cred),
        status=cred_status,
        status_reason=reason,
        used_by_count=int(usage["total_count"]),
    )


@router.get("", response_model=CredentialListResponse)
async def list_credentials(
    include_archived: Annotated[
        bool, Query(description="Include archived credential tombstones")
    ] = False,
    type: Annotated[CredentialType | None, Query(description="Filter by credential type")] = None,
) -> CredentialListResponse:
    """List configured credentials with redacted leaves, health status, and usage count."""
    store = get_credential_store()
    creds = store.list_credentials(include_archived=include_archived)
    if type is not None:
        creds = [c for c in creds if c.type == type]
    items = [await _to_item_response(c, force_check=False) for c in creds]
    return CredentialListResponse(credentials=items)


@router.post("", response_model=CredentialItemResponse)
async def upsert_credential(payload: dict[str, Any]) -> CredentialItemResponse:
    """Create or update a typed credential in the system repository."""
    try:
        cred = _CREDENTIAL_ADAPTER.validate_python(payload)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid credential payload: {exc}",
        ) from exc

    store = get_credential_store()
    existing = store.get(cred.id)
    try:
        if existing is None:
            saved = store.create(cred)
        else:
            saved = store.update(cred.id, cred)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    get_credential_resolver().invalidate_cache(saved.id)
    return await _to_item_response(saved, force_check=True)


@router.get("/{cred_id}/impact", response_model=CredentialImpactResponse)
async def get_credential_impact(cred_id: str) -> CredentialImpactResponse:
    """Return which template, agents, and sessions reference the given credential."""
    store = get_credential_store()
    if store.get(cred_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Credential '{cred_id}' not found.",
        )
    usage = _collect_usage_counts(cred_id)
    return CredentialImpactResponse(
        id=cred_id,
        template=bool(usage["template"]),
        agent_ids=list(usage["agent_ids"]),
        session_ids=list(usage["session_ids"]),
        total_count=int(usage["total_count"]),
    )


@router.post("/{cred_id}/test", response_model=CredentialItemResponse)
async def test_credential(cred_id: str) -> CredentialItemResponse:
    """Force a live OpenBao resolution check for the given credential."""
    store = get_credential_store()
    cred = store.get(cred_id)
    if cred is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Credential '{cred_id}' not found.",
        )
    get_credential_resolver().invalidate_cache(cred_id)
    return await _to_item_response(cred, force_check=True)


@router.post("/{cred_id}/archive", response_model=CredentialItemResponse)
async def archive_credential(cred_id: str) -> CredentialItemResponse:
    """Soft-delete (archive) a credential, preserving its tombstone for historical checkpoints."""
    store = get_credential_store()
    try:
        archived = store.archive(cred_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Credential '{cred_id}' not found.",
        ) from exc
    get_credential_resolver().invalidate_cache(cred_id)
    return await _to_item_response(archived, force_check=False)
