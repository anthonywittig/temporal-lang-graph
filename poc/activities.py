"""Temporal activities that back the LangGraph nodes.

Each activity is where the non-deterministic, failure-prone work lives:
LLM calls, tool calls, network I/O. Temporal retries them independently and
persists their results, so a crash mid-graph never repeats completed steps.

The "LLM" here is simulated so the POC runs offline with no API keys. Swap the
bodies for real calls (e.g. langchain_anthropic.ChatAnthropic) without touching
the workflow or the graph wiring.
"""

import asyncio

from temporalio import activity
from temporalio.exceptions import ApplicationError

from poc.shared import (
    GradeInput,
    GradeOutput,
    PlanInput,
    PlanOutput,
    ResearchInput,
    ResearchOutput,
    WriteInput,
    WriteOutput,
)


async def _fake_llm(prompt: str) -> str:
    """Stand-in for a real chat-model call."""
    await asyncio.sleep(0.1)
    return f"[llm] {prompt[:80]}"


@activity.defn
async def plan_research(inp: PlanInput) -> PlanOutput:
    """LLM decides which topics to research for the question."""
    await _fake_llm(f"Plan research for: {inp.question}")
    words = [w.strip("?.,!").lower() for w in inp.question.split()]
    topics = [w for w in words if len(w) > 4][:3] or ["general"]
    return PlanOutput(topics=topics)


@activity.defn
async def research_topic(inp: ResearchInput) -> ResearchOutput:
    """Tool/LLM call that gathers notes on one topic.

    The first attempt for the first topic fails on purpose to demonstrate
    Temporal's automatic activity retries — the graph never notices.
    """
    if inp.topic.startswith(("a", "d", "t")) and activity.info().attempt == 1:
        raise ApplicationError(
            f"simulated transient failure researching {inp.topic!r} "
            f"(attempt {activity.info().attempt})"
        )
    summary = await _fake_llm(f"Research {inp.topic!r} to answer: {inp.question}")
    return ResearchOutput(topic=inp.topic, note=f"Notes on {inp.topic}: {summary}")


@activity.defn
async def grade_notes(inp: GradeInput) -> GradeOutput:
    """LLM-as-judge: are the notes enough to answer, or do we loop back?

    Deterministic stand-in: ask for one extra round of research the first
    time through, so the POC exercises LangGraph's conditional-edge loop.
    """
    await _fake_llm(f"Grade {len(inp.notes)} notes for: {inp.question}")
    if inp.revision < 1:
        return GradeOutput(verdict="needs_more", followup_topic="background context")
    return GradeOutput(verdict="sufficient")


@activity.defn
async def write_answer(inp: WriteInput) -> WriteOutput:
    """LLM writes the final answer from the accumulated notes."""
    summary = await _fake_llm(f"Answer {inp.question!r} using {len(inp.notes)} notes")
    bullet_notes = "\n".join(f"- {n}" for n in inp.notes)
    return WriteOutput(
        answer=(
            f"Q: {inp.question}\n"
            f"Sources considered ({len(inp.notes)}):\n{bullet_notes}\n"
            f"A: {summary}"
        )
    )
