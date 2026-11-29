# src/refactor_agent/models.py
from pydantic import BaseModel, Field

class RegexRule(BaseModel):
    id: str
    pattern: str | None = None
    must_match: bool = False
    when_contains: str | None = None
    when_regex: str | None = None
    must_also_contain: list[str] = Field(default_factory=list)
    ordered_substrings: list[str] = Field(default_factory=list)
    message: str

class GuardrailsConfig(BaseModel):
    require_public_top_level_type: bool = True
    main_rules: list[RegexRule] = Field(default_factory=list)
    test_rules: list[RegexRule] = Field(default_factory=list)

class TestReplacement(BaseModel):
    pattern: str
    replacement: str

class JavaPostProcessorsConfig(BaseModel):
    normalize_top_level_type: bool = True
    fix_imports_via_rag: bool = True
    strip_import_prefixes: list[str] = Field(default_factory=list)
    skip_import_fix_if_contains: list[str] = Field(default_factory=list)
    test_replacements: list[TestReplacement] = Field(default_factory=list)

class BuildConfig(BaseModel):
    windows_cmd: list[str] = ["cmd", "/c", "mvnw.cmd"]
    unix_cmd: list[str] = ["./mvnw"]
    gates: dict[str, list[str]] = {"compile": ["test-compile"], "test": ["test"]}
    timeout_seconds: int = 240
    error_markers: list[str] = Field(default_factory=list)

class RefactorPolicy(BaseModel):
    policy_name: str
    language: str
    source_roots: list[str]
    default_base_package: str = "com.example.demo"
    ignore_files: list[str] = Field(default_factory=list)
    ignore_dirs: list[str] = Field(default_factory=list)
    index_targets: list[str] = Field(default_factory=list)
    planner_prompt_template: str
    build: BuildConfig
    java_post_processors: JavaPostProcessorsConfig = Field(default_factory=JavaPostProcessorsConfig)
    guardrails: GuardrailsConfig = Field(default_factory=GuardrailsConfig)

class PlanStep(BaseModel):
    step: int
    name: str
    gate: str = "compile"
    targets: list[str]
    instructions: dict[str, str]

class RefactorResult(BaseModel):
    success: bool
    steps_completed: int
    total_steps: int
    modified_files: list[str]
    summary: str
    last_error: str = ""
