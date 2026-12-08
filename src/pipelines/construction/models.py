"""Structured outputs exchanged with construction agents."""

from datetime import date, datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from src.domain.models import (
    CausalRelationType,
    Domain,
    EventCandidate,
    EventType,
    ExplanationSection,
    ImpactDirection,
    QuestionType,
)


class GeneratedQuestionDraft(BaseModel):
    """One resolved forecasting question proposed from source reporting."""

    question_text: str = Field(min_length=20)
    question_type: QuestionType
    domain: Domain
    difficulty: int = Field(ge=1, le=5)
    resolution_date: datetime
    estimated_start_time: datetime
    resolution_criteria: str
    ground_truth: str
    resolution_reasoning: str
    context: Optional[str] = None
    options: List[str] = Field(default_factory=list)
    source_article_ids: List[str] = Field(default_factory=list)

    @field_validator("domain", mode="before")
    @classmethod
    def normalize_domain(cls, value: object) -> object:
        """Canonicalize common model labels before enum validation."""
        if isinstance(value, Domain):
            return value
        normalized = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "economics": Domain.FINANCE,
            "economy": Domain.FINANCE,
            "financial": Domain.FINANCE,
            "markets": Domain.FINANCE,
            "technology": Domain.TECH,
            "environment": Domain.CLIMATE,
            "environmental": Domain.CLIMATE,
            "entertainment": Domain.CULTURE,
            "arts": Domain.CULTURE,
            "media": Domain.CULTURE,
            "sport": Domain.SPORTS,
            "public_health": Domain.HEALTH,
            "government": Domain.POLITICS,
            "public_policy": Domain.POLITICS,
        }
        return aliases.get(normalized, normalized)

    @field_validator("question_type", mode="before")
    @classmethod
    def normalize_question_type(cls, value: object) -> object:
        """Canonicalize common answer-format labels before enum validation."""
        if isinstance(value, QuestionType):
            return value
        normalized = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "boolean": QuestionType.BINARY,
            "yes_no": QuestionType.BINARY,
            "multiple_choice": QuestionType.MCQ,
            "multiple_choice_question": QuestionType.MCQ,
            "categorical": QuestionType.MCQ,
            "numeric": QuestionType.QUANTITY,
            "numerical": QuestionType.QUANTITY,
            "date": QuestionType.TIMEFRAME,
            "time": QuestionType.TIMEFRAME,
            "date_time": QuestionType.TIMEFRAME,
        }
        return aliases.get(normalized, normalized)


class SearchQuery(BaseModel):
    """One bounded evidence-search query and its purpose."""

    query: str
    rationale: str
    evidence_need: str = "general"
    required_entities: List[str] = Field(default_factory=list)
    date_start: Optional[date] = None
    date_end: Optional[date] = None
    preferred_source_types: List[str] = Field(default_factory=list)


class SearchPlanDraft(BaseModel):
    """Queries intended to recover outcome and causal-chain evidence."""

    queries: List[SearchQuery] = Field(min_length=2, max_length=6)
    intended_coverage: List[str] = Field(default_factory=list)


class EvidenceCoverageLedgerDraft(BaseModel):
    """Semantic coverage dimensions assessed over an approved dossier."""

    outcome_resolution_supported: bool = False
    timeline_covered: bool = False
    key_developments_supported: bool = False
    counterevidence_considered: bool = False
    citations_traceable: bool = False
    critical_gaps: List[str] = Field(default_factory=list)


class CoverageAssessmentDraft(BaseModel):
    """Model assessment consumed alongside deterministic readiness gates."""

    ready: bool
    ledger: EvidenceCoverageLedgerDraft = Field(
        default_factory=EvidenceCoverageLedgerDraft
    )
    covered_aspects: List[str] = Field(default_factory=list)
    missing_evidence_needs: List[str] = Field(default_factory=list)
    rationale: str


class ArticleRelevanceDraft(BaseModel):
    """Question-specific dossier-inclusion decision for one cleaned article."""

    relevant: bool
    supports_evidence_need: bool
    evidence_role: Literal[
        "outcome_resolution",
        "antecedent",
        "counterevidence",
        "context",
        "irrelevant",
    ]
    matched_entities: List[str] = Field(default_factory=list)
    reason: str


class EventInventoryDraft(BaseModel):
    """Quoted occurrences extracted before explanation or graph generation."""

    event_candidates: List[EventCandidate] = Field(default_factory=list)


class ExplanationDraft(BaseModel):
    """Human-readable explanation plus graph-ready event inventory."""

    sections: List[ExplanationSection] = Field(min_length=1)
    event_candidates: List[EventCandidate] = Field(min_length=1)


class GraphNodeDraft(BaseModel):
    """SDK-constrained event node before persistence."""

    alias: str
    title: str
    description: str
    domain: Domain
    event_type: EventType = EventType.MILESTONE
    occurred_date: Optional[datetime] = None
    evidence_aliases: List[str] = Field(default_factory=list)
    is_outcome: bool = False


class GraphEdgeDraft(BaseModel):
    """SDK-constrained graph edge before persistence."""

    source_alias: str
    target_alias: str
    relation: CausalRelationType
    reasoning: str
    strength: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_aliases: List[str] = Field(default_factory=list)


class OutcomeImpactDraft(BaseModel):
    """SDK-constrained event-to-outcome impact before persistence."""

    event_alias: str
    outcome_alias: str
    direction: ImpactDirection
    magnitude: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str
    evidence_aliases: List[str] = Field(default_factory=list)


class GraphDraft(BaseModel):
    """Complete graph proposal produced or repaired in one model call."""

    nodes: List[GraphNodeDraft] = Field(min_length=1)
    edges: List[GraphEdgeDraft] = Field(default_factory=list)
    outcome_impacts: List[OutcomeImpactDraft] = Field(default_factory=list)


class AgentUsage(BaseModel):
    """Best-effort usage metadata reported by the Agents SDK."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    requests: int = 0
    cost_usd: float = 0.0


class AgentResult(BaseModel):
    """Typed agent output with usage and trace metadata."""

    output: object
    usage: AgentUsage = Field(default_factory=AgentUsage)
    trace_id: Optional[str] = None
