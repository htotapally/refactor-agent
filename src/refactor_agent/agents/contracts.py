from pydantic import BaseModel, Field
from ..models import PlanStep

class ScoutReport(BaseModel):
    repo_dir: str
    goal: str
    base_package_path: str
    candidate_sources: list[str]
    discovered_rules_path: str | None = None


class ArchitecturePlan(BaseModel):
    repo_dir: str
    goal: str
    steps: list[PlanStep]


class RescueEpisode(BaseModel):
    step_num: int
    step_name: str
    gate: str
    targets: list[str]
    failed_tier: str
    rescued_by_tier: str
    first_error: str
    final_instructions: str


class ExecutionReport(BaseModel):
    repo_dir: str
    goal: str
    success: bool
    steps_completed: int
    total_steps: int
    modified_files: list[str] = Field(default_factory=list)
    rescue_episodes: list[RescueEpisode] = Field(default_factory=list)
    last_error: str = ""


class KnowledgeQuery(BaseModel):
    domain_pack: str = "java-spring"
    repo_dir: str
    query: str
    exclude_file: str | None = None
    top_k: int = 12
    include_episodic_hints: bool = False
    error_context: str = ""


class RetrievedKnowledge(BaseModel):
    domain_pack: str
    convention_blocks: list[str] = Field(default_factory=list)
    episodic_hint: str = ""
    active_policy_rules: list[str] = Field(default_factory=list)


class LearningArtifact(BaseModel):
    domain_pack: str = "java-spring"
    repo_dir: str
    category: str  # "episodic_fix" | "promoted_guardrail" | "discovered_rule"
    source_tier: str  # "heavy" | "frontier" | "bootstrap"
    trigger_signature: str
    rule_or_lesson: str
    targets: list[str] = Field(default_factory=list)


class CurationResult(BaseModel):
    accepted: bool
    reason: str
    artifact_id: str | None = None

class VerificationRequest(BaseModel):
    domain_pack: str = "java-spring"
    repo_dir: str
    targets: list[str]
    gate: str = "compile"
    use_rag: bool = True


class VerificationReport(BaseModel):
    passed: bool
    stage: str  # "heal" | "guardrails" | "build" | "passed"
    error_summary: str = ""
    healed_files: list[str] = Field(default_factory=list)
