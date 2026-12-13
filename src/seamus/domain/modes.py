"""Domain definitions for operational modes, execution phases, and tool policies."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from seamus.config.models import ArtifactsImplementation


class ModeName(StrEnum):
    """Canonical operational mode identifiers."""

    CHAT = "chat"
    PLAN = "plan"


class PlanPhase(StrEnum):
    """Canonical phases within Plan mode."""

    DISCUSS = "discuss"
    MAKE = "make"
    EXECUTE = "execute"


ARTIFACT_RELATED_TOOLS: frozenset[str] = frozenset(
    {"make_artifact", "make_questionnaire", "make_form", "make_plan", "update_plan", "edit_plan"}
)

ALL_HARNESS_TOOLS: frozenset[str] = frozenset(
    {
        "make_artifact",
        "make_questionnaire",
        "make_form",
        "make_plan",
        "update_plan",
        "edit_plan",
        "wait_for_click",
        "plan",
        "start_executing",
        "discard",
        "pr_comment",
        "pr_reply_thread",
        "pr_start_thread",
        "pr_list_elements",
    }
)

PR_TOOLS: tuple[str, ...] = (
    "pr_comment",
    "pr_reply_thread",
    "pr_start_thread",
    "pr_list_elements",
)


class PhaseDescriptor(BaseModel):
    """Descriptor for an execution phase within a phased operational mode."""

    model_config = ConfigDict(frozen=True)

    name: str
    title: str
    description: str
    tools: tuple[str, ...] = ()


class ModeDescriptor(BaseModel):
    """Descriptor for a top-level operational mode."""

    model_config = ConfigDict(frozen=True)

    name: str
    title: str
    description: str
    tools: tuple[str, ...] = ()
    phases: tuple[PhaseDescriptor, ...] = ()
    default_phase: str | None = None

    def get_phase(self, phase_name: str | None) -> PhaseDescriptor | None:
        """Look up a phase descriptor by name."""
        if not self.phases:
            return None
        target = phase_name or self.default_phase
        for phase in self.phases:
            if phase.name == target:
                return phase
        return None


CHAT_MODE = ModeDescriptor(
    name=ModeName.CHAT.value,
    title="Chat",
    description=(
        "Direct conversational and coding mode for answering questions, exploring code, "
        "and applying minimal, verified changes."
    ),
    tools=("make_artifact", "make_questionnaire", "wait_for_click", *PR_TOOLS),
    phases=(),
    default_phase=None,
)

PLAN_DISCUSS_PHASE = PhaseDescriptor(
    name=PlanPhase.DISCUSS.value,
    title="Discuss",
    description=(
        "Explore the codebase, clarify requirements and trade-offs with the user, and record "
        "self-sufficient notes in `/workspace` before calling `plan()`."
    ),
    tools=(
        "make_artifact",
        "make_questionnaire",
        "make_form",
        "plan",
        "discard",
        "wait_for_click",
        *PR_TOOLS,
    ),
)

PLAN_MAKE_PHASE = PhaseDescriptor(
    name=PlanPhase.MAKE.value,
    title="Make",
    description=(
        "Synthesize Discuss notes from `/workspace` into a self-contained Markdown implementation "
        "plan and await user approval before execution."
    ),
    tools=("make_plan", "update_plan", "edit_plan", "start_executing", "discard", *PR_TOOLS),
)

PLAN_EXECUTE_PHASE = PhaseDescriptor(
    name=PlanPhase.EXECUTE.value,
    title="Execute",
    description="Implement and verify the approved plan surgically.",
    tools=("discard", *PR_TOOLS),
)

PLAN_MODE = ModeDescriptor(
    name=ModeName.PLAN.value,
    title="Plan",
    description=(
        "Three-phase planning and execution workflow (Discuss -> Make -> Execute) with "
        "thread-isolated phases and disk-backed handoffs."
    ),
    tools=(),
    phases=(PLAN_DISCUSS_PHASE, PLAN_MAKE_PHASE, PLAN_EXECUTE_PHASE),
    default_phase=PlanPhase.DISCUSS.value,
)

MODES_REGISTRY: dict[str, ModeDescriptor] = {
    CHAT_MODE.name: CHAT_MODE,
    PLAN_MODE.name: PLAN_MODE,
}


def get_mode_descriptor(mode: str) -> ModeDescriptor:
    """Resolve a ModeDescriptor by name, defaulting to Plan mode if unknown."""
    return MODES_REGISTRY.get(mode, PLAN_MODE)


def normalize_mode_and_phase(mode: str | None, phase: str | None = None) -> tuple[str, str | None]:
    """Normalize a mode and optional phase into a valid canonical (mode, phase) pair."""
    resolved_mode = mode if mode in MODES_REGISTRY else ModeName.PLAN.value
    descriptor = MODES_REGISTRY[resolved_mode]
    if not descriptor.phases:
        return descriptor.name, None
    phase_desc = descriptor.get_phase(phase)
    resolved_phase = phase_desc.name if phase_desc is not None else descriptor.default_phase
    return descriptor.name, resolved_phase


def resolve_available_harness_tools(
    mode: str,
    phase: str | None = None,
    *,
    has_active_plan: bool = False,
    artifacts_implementation: str | ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
) -> set[str]:
    """Determine which harness/artifact tools are exposed for a given mode and phase."""
    descriptor = get_mode_descriptor(mode)
    phase_desc = descriptor.get_phase(phase)
    raw_tools = set(phase_desc.tools if phase_desc is not None else descriptor.tools)

    if artifacts_implementation in (ArtifactsImplementation.NONE, "none"):
        raw_tools.difference_update(ARTIFACT_RELATED_TOOLS)
        raw_tools.discard("wait_for_click")
        return raw_tools

    raw_tools.discard("start_executing")
    if descriptor.name == ModeName.PLAN.value and phase_desc is not None:
        if phase_desc.name == PlanPhase.MAKE.value:
            if has_active_plan:
                raw_tools.discard("make_plan")
            else:
                raw_tools.discard("update_plan")
                raw_tools.discard("edit_plan")

    if raw_tools & ARTIFACT_RELATED_TOOLS:
        raw_tools.add("wait_for_click")
    else:
        raw_tools.discard("wait_for_click")

    return raw_tools
