"""Shared constants and data types passed between the workflow and activities.

Activity inputs/outputs are dataclasses so Temporal can serialize them and so
both sides (workflow sandbox and activity worker) agree on the schema.
"""

from dataclasses import dataclass, field

TASK_QUEUE = "langgraph-temporal-poc"


@dataclass
class PlanInput:
    question: str


@dataclass
class PlanOutput:
    topics: list[str] = field(default_factory=list)


@dataclass
class ResearchInput:
    question: str
    topic: str


@dataclass
class ResearchOutput:
    topic: str
    note: str


@dataclass
class GradeInput:
    question: str
    notes: list[str]
    revision: int


@dataclass
class GradeOutput:
    verdict: str  # "sufficient" | "needs_more"
    followup_topic: str | None = None


@dataclass
class WriteInput:
    question: str
    notes: list[str]


@dataclass
class WriteOutput:
    answer: str
