"""Sandbox configuration for running LangGraph inside Temporal workflows.

Temporal's workflow sandbox re-imports modules per workflow run and restricts
non-deterministic APIs (os.environ, time, network, ...). LangGraph and
langchain-core lazily import tracing/HTTP modules (langsmith -> httpx ->
zstandard) which touch os.environ at import time and would be rejected.

These libraries are safe to pass through the sandbox: the workflow only uses
them to *route* between nodes, and every side effect (LLM/tool call) happens
in activities. Passing them through also avoids re-importing the heavy
dependency tree on every workflow run.
"""

from temporalio.worker.workflow_sandbox import (
    SandboxedWorkflowRunner,
    SandboxRestrictions,
)

PASSTHROUGH_MODULES = [
    "langgraph",
    "langchain_core",
    "langsmith",
    "httpx",
    "zstandard",
    "requests",
    "urllib3",
    "packaging",
    "poc",
]


def new_sandbox_runner() -> SandboxedWorkflowRunner:
    return SandboxedWorkflowRunner(
        restrictions=SandboxRestrictions.default.with_passthrough_modules(
            *PASSTHROUGH_MODULES
        )
    )
