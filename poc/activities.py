"""Temporal activities that back the LangGraph nodes.

Each activity is where the non-deterministic, failure-prone work lives: the
LLM calls. Temporal retries them independently and persists their results, so
a crash mid-graph never repeats completed steps.

The model runs locally via Ollama (same setup as temporal-local-agent):
qwen3:14b by default, overridable with $OLLAMA_MODEL, server at
http://localhost:11434 overridable with $OLLAMA_BASE_URL.
"""

import json
import os

import httpx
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

# A local 14B model can be slow, especially on CPU; give each call plenty of
# room. The activity's start-to-close timeout is the real budget.
_HTTP_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


async def _ollama_chat(
    messages: list[dict[str, str]], format_schema: dict | None = None
) -> str:
    """Send one non-streaming chat request to Ollama and return the reply text.

    When format_schema is given, Ollama constrains the output to that JSON
    schema (structured outputs), which is how plan/grade get parseable JSON
    out of the model.
    """
    base_url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
    payload: dict = {
        "model": os.environ.get("OLLAMA_MODEL", "qwen3:14b"),
        "messages": messages,
        "stream": False,
        # Thinking is off by default: qwen3's reasoning phase multiplies
        # latency several times over for calls this size. Non-thinking models
        # ignore the field. Set OLLAMA_THINK=true to trade speed for more
        # careful answers.
        "think": os.environ.get("OLLAMA_THINK") == "true",
    }
    if format_schema is not None:
        payload["format"] = format_schema

    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        resp = await client.post(f"{base_url}/api/chat", json=payload)

    try:
        data = resp.json()
    except json.JSONDecodeError:
        raise ApplicationError(
            f"ollama returned status {resp.status_code}: {resp.text[:500]}"
        )
    if data.get("error"):
        raise ApplicationError(f"ollama error: {data['error']}")
    if resp.status_code != 200:
        raise ApplicationError(
            f"ollama returned status {resp.status_code}: {resp.text[:500]}"
        )
    return data["message"]["content"]


def _parse_json(content: str) -> dict:
    """Parse a structured-output reply; retryable failure if it isn't JSON."""
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        raise ApplicationError(f"model returned non-JSON content: {content[:500]}")


_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 3,
        }
    },
    "required": ["topics"],
}

_GRADE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["sufficient", "needs_more"]},
        "followup_topic": {"type": "string"},
    },
    "required": ["verdict"],
}


@activity.defn
async def plan_research(inp: PlanInput) -> PlanOutput:
    """LLM decides which topics to research for the question."""
    content = await _ollama_chat(
        [
            {
                "role": "system",
                "content": (
                    "You are a research planner. Given a question, list 1-3 "
                    "short research topics that would help answer it."
                ),
            },
            {"role": "user", "content": inp.question},
        ],
        format_schema=_PLAN_SCHEMA,
    )
    topics = [t for t in _parse_json(content).get("topics", []) if t.strip()]
    if not topics:
        raise ApplicationError("planner returned no topics")
    return PlanOutput(topics=topics[:3])


@activity.defn
async def research_topic(inp: ResearchInput) -> ResearchOutput:
    """LLM call that gathers notes on one topic.

    With POC_SIMULATE_FAILURE=true, the first attempt fails before calling the
    model to demonstrate Temporal's automatic activity retries — the graph
    never notices. (Off by default so real runs aren't artificially flaky.)
    """
    if (
        os.environ.get("POC_SIMULATE_FAILURE") == "true"
        and activity.info().attempt == 1
    ):
        raise ApplicationError(
            f"simulated transient failure researching {inp.topic!r} "
            f"(attempt {activity.info().attempt})"
        )
    note = await _ollama_chat(
        [
            {
                "role": "system",
                "content": (
                    "You are a researcher. Write 2-3 sentences of factual "
                    "notes on the given topic, focused on the question."
                ),
            },
            {
                "role": "user",
                "content": f"Question: {inp.question}\nTopic: {inp.topic}",
            },
        ]
    )
    return ResearchOutput(topic=inp.topic, note=f"Notes on {inp.topic}: {note}")


@activity.defn
async def grade_notes(inp: GradeInput) -> GradeOutput:
    """LLM-as-judge: are the notes enough to answer, or do we loop back?

    The workflow caps how many times a needs_more verdict can loop, so the
    model can't send the graph around forever.
    """
    notes = "\n".join(f"- {n}" for n in inp.notes) or "(none)"
    content = await _ollama_chat(
        [
            {
                "role": "system",
                "content": (
                    "You judge whether research notes are enough to answer a "
                    "question. If not, name one short follow-up topic in "
                    "followup_topic."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Question: {inp.question}\n"
                    f"Revision: {inp.revision}\n"
                    f"Notes:\n{notes}"
                ),
            },
        ],
        format_schema=_GRADE_SCHEMA,
    )
    parsed = _parse_json(content)
    verdict = parsed.get("verdict", "sufficient")
    if verdict not in ("sufficient", "needs_more"):
        verdict = "sufficient"
    return GradeOutput(verdict=verdict, followup_topic=parsed.get("followup_topic"))


@activity.defn
async def write_answer(inp: WriteInput) -> WriteOutput:
    """LLM writes the final answer from the accumulated notes."""
    notes = "\n".join(f"- {n}" for n in inp.notes) or "(none)"
    answer = await _ollama_chat(
        [
            {
                "role": "system",
                "content": (
                    "Answer the question concisely using the research notes "
                    "provided."
                ),
            },
            {
                "role": "user",
                "content": f"Question: {inp.question}\nNotes:\n{notes}",
            },
        ]
    )
    return WriteOutput(answer=answer)
