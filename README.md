# temporal-lang-graph

Proof of concept: running a **[LangGraph](https://langchain-ai.github.io/langgraph/)** agent graph on **[Temporal](https://temporal.io/)** for durable, fault-tolerant execution.

## The idea

LangGraph is great at describing an agent: state schema, nodes, edges, conditional routing, loops. But a plain LangGraph run lives in one process — if that process dies mid-run, the agent's progress is gone, and every LLM/tool call is retried from scratch (or not at all).

Temporal solves exactly that problem, so this POC splits responsibilities:

| Concern | Owner |
|---|---|
| Agent shape: state, nodes, edges, loops | LangGraph (`StateGraph`) |
| Executing each step durably, with retries | Temporal activities |
| Surviving worker crashes / resuming mid-graph | Temporal workflow replay |
| Live progress, history, observability | Temporal (queries + Web UI) |

The compiled LangGraph graph runs **inside a Temporal workflow**. Each graph node's body is just a `workflow.execute_activity(...)` call, so all real work (LLM calls, tools, network I/O) happens in activities:

- Every completed node/activity result is persisted in workflow history. If the worker crashes, a new worker replays history and resumes exactly where the graph left off — completed LLM calls are **not** re-executed.
- Failed activities are retried automatically with backoff (`research_topic` simulates a transient failure on its first attempt to demonstrate this — the graph never notices).
- The graph's conditional edge (`grade` → back to `research`, or on to `write`) and parallel fan-out (`asyncio.gather` over one activity per topic) work unchanged, because LangGraph's orchestration is deterministic when its nodes are.

### The demo graph

A small "research agent" (the LLM is simulated so the POC runs offline — swap `poc/activities.py` internals for real model calls):

```
START → plan → research → grade ──(needs_more)──► research   (loop)
                             └──(sufficient)───► write → END
```

## Layout

```
poc/
  shared.py      # task queue name + dataclasses for activity inputs/outputs
  activities.py  # the failure-prone work: (simulated) LLM and tool calls
  workflow.py    # LangGraph StateGraph built + streamed inside the workflow
  runner.py      # workflow sandbox config (passthrough for langgraph et al.)
  worker.py      # Temporal worker hosting workflow + activities
  starter.py     # kicks off a workflow and prints the answer
tests/
  test_workflow.py  # end-to-end test against a local in-memory Temporal server
```

## Running it

Requires Python 3.10+ and [uv](https://docs.astral.sh/uv/) (or plain pip) plus the [Temporal CLI](https://docs.temporal.io/cli).

```bash
uv venv && source .venv/bin/activate
uv pip install -e . --group dev

# Terminal 1: local Temporal server (Web UI at http://localhost:8233)
temporal server start-dev

# Terminal 2: the worker
python -m poc.worker

# Terminal 3: start a run
python -m poc.starter "How does durable execution help agentic workflows?"
```

Watch the run in the Temporal Web UI: you'll see one activity per LangGraph node execution, including the retried `research_topic` attempts and the second `research` round triggered by the grading loop. The workflow also exposes a `current_node` query for live progress.

### Tests

No separate server needed — the test downloads and runs an in-memory Temporal dev server:

```bash
python -m pytest tests/ -v
```

## Gotchas (the actual lessons of this POC)

Temporal workflows must be deterministic and run in a sandbox; LangGraph mostly cooperates, with three caveats found while building this:

1. **Sandbox passthrough** (`poc/runner.py`): `langchain_core` lazily imports its tracing stack (`langsmith` → `httpx` → `zstandard`), which reads `os.environ` at import time and gets rejected by the sandbox. Marking `langgraph`/`langchain_core`/`langsmith` (and friends) as passthrough modules fixes this — safe because the workflow only uses them for routing; all side effects live in activities.
2. **Everything async**: LangGraph runs *sync* node/router functions via `run_in_executor`, which Temporal's deterministic event loop doesn't implement. Every node **and** every conditional-edge router must be `async def`.
3. **No LangGraph checkpointer needed**: Temporal's workflow history *is* the checkpoint. The graph is compiled without a checkpointer; durability comes from activity results being replayed from history.

Trade-off to know: the graph topology becomes part of the workflow's deterministic code, so changing the graph while runs are in flight needs the usual Temporal versioning care (`workflow.patched`, worker versioning). If per-node durability isn't needed, a simpler integration is to run the whole `graph.ainvoke()` inside a single activity — one retryable unit, no sandbox concerns, but a crash re-runs the whole graph.
