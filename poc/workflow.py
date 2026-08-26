r"""The Temporal workflow that durably executes a LangGraph graph.

The split of responsibilities:

- LangGraph owns the *shape* of the agent: the state schema, the nodes, the
  edges, and the conditional routing (including the grade -> research loop).
- Temporal owns *execution*: every node body is a Temporal activity call, so
  each step is persisted, retried on failure, and resumable after a crash.
  The graph itself runs inside the workflow, which is deterministic — on
  replay, completed activity results are fed back from history instead of
  re-running the LLM/tool calls.

The graph:

    START -> plan -> research -> grade --(needs_more)--> research  (loop)
                                   \--(sufficient)--> write -> END
"""

import asyncio
from datetime import timedelta
from typing import TypedDict

from temporalio import workflow
from temporalio.common import RetryPolicy

# Third-party (and our own) modules used inside the workflow must be passed
# through the sandbox so they are imported once, outside it. LangGraph's
# graph-building/running machinery is deterministic given deterministic nodes,
# which is exactly what activity calls give us.
with workflow.unsafe.imports_passed_through():
    from langgraph.graph import END, START, StateGraph

    from poc import activities
    from poc.shared import (
        GradeInput,
        PlanInput,
        ResearchInput,
        WriteInput,
    )

RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_attempts=5,
)
# A local qwen3:14b call can take minutes on CPU; budget generously.
ACTIVITY_TIMEOUT = timedelta(minutes=10)

# The grader is a real model now, so cap how many times a needs_more verdict
# may loop the graph back to research.
MAX_REVISIONS = 2


class ResearchState(TypedDict, total=False):
    """LangGraph state carried between nodes (checkpointed by Temporal history)."""

    question: str
    topics: list[str]
    notes: list[str]
    revision: int
    verdict: str
    answer: str


async def plan_node(state: ResearchState) -> ResearchState:
    out = await workflow.execute_activity(
        activities.plan_research,
        PlanInput(question=state["question"]),
        start_to_close_timeout=ACTIVITY_TIMEOUT,
        retry_policy=RETRY,
    )
    return {"topics": out.topics, "notes": [], "revision": 0}


async def research_node(state: ResearchState) -> ResearchState:
    # Fan out one activity per topic; asyncio.gather is deterministic under
    # Temporal's workflow event loop, so parallel research is safe.
    outs = await asyncio.gather(
        *(
            workflow.execute_activity(
                activities.research_topic,
                ResearchInput(question=state["question"], topic=topic),
                start_to_close_timeout=ACTIVITY_TIMEOUT,
                retry_policy=RETRY,
            )
            for topic in state["topics"]
        )
    )
    return {"notes": state.get("notes", []) + [o.note for o in outs]}


async def grade_node(state: ResearchState) -> ResearchState:
    out = await workflow.execute_activity(
        activities.grade_notes,
        GradeInput(
            question=state["question"],
            notes=state.get("notes", []),
            revision=state.get("revision", 0),
        ),
        start_to_close_timeout=ACTIVITY_TIMEOUT,
        retry_policy=RETRY,
    )
    verdict = out.verdict
    # A needs_more verdict without a follow-up topic would just re-research
    # the same topics; treat it as sufficient instead.
    if verdict == "needs_more" and not out.followup_topic:
        verdict = "sufficient"
    update: ResearchState = {
        "verdict": verdict,
        "revision": state.get("revision", 0) + 1,
    }
    if verdict == "needs_more":
        update["topics"] = [out.followup_topic]
    return update


async def write_node(state: ResearchState) -> ResearchState:
    out = await workflow.execute_activity(
        activities.write_answer,
        WriteInput(question=state["question"], notes=state.get("notes", [])),
        start_to_close_timeout=ACTIVITY_TIMEOUT,
        retry_policy=RETRY,
    )
    return {"answer": out.answer}


# Must be async: LangGraph runs sync functions via run_in_executor, which
# Temporal's deterministic workflow event loop does not implement. Every node
# and router in a workflow-hosted graph therefore has to be an async def.
async def route_after_grade(state: ResearchState) -> str:
    if (
        state.get("verdict") == "needs_more"
        and state.get("revision", 0) < MAX_REVISIONS
    ):
        return "research"
    return "write"


def build_graph():
    g = StateGraph(ResearchState)
    g.add_node("plan", plan_node)
    g.add_node("research", research_node)
    g.add_node("grade", grade_node)
    g.add_node("write", write_node)
    g.add_edge(START, "plan")
    g.add_edge("plan", "research")
    g.add_edge("research", "grade")
    g.add_conditional_edges("grade", route_after_grade, ["research", "write"])
    g.add_edge("write", END)
    return g.compile()


@workflow.defn
class LangGraphResearchWorkflow:
    def __init__(self) -> None:
        self._current_node = "pending"

    @workflow.run
    async def run(self, question: str) -> str:
        graph = build_graph()
        final: ResearchState = {}
        # Stream node-by-node instead of ainvoke() so the workflow can expose
        # live progress via the `current_node` query.
        async for chunk in graph.astream({"question": question}, stream_mode="updates"):
            for node_name, update in chunk.items():
                self._current_node = node_name
                final.update(update)
        self._current_node = "done"
        return final.get("answer", "")

    @workflow.query
    def current_node(self) -> str:
        """Which LangGraph node most recently completed (live progress)."""
        return self._current_node
