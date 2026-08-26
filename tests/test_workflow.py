"""End-to-end test: runs the LangGraph graph under a real (local) Temporal server.

WorkflowEnvironment.start_local() downloads and runs an in-memory Temporal dev
server, so this exercises the actual workflow/activity round trip, including
the simulated activity failure + retry and the grade->research loop.
"""

import uuid

import pytest
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from poc import activities
from poc.runner import new_sandbox_runner
from poc.shared import TASK_QUEUE
from poc.workflow import LangGraphResearchWorkflow


@pytest.mark.asyncio
async def test_langgraph_workflow_end_to_end():
    async with await WorkflowEnvironment.start_local() as env:
        client: Client = env.client
        async with Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=[LangGraphResearchWorkflow],
            activities=[
                activities.plan_research,
                activities.research_topic,
                activities.grade_notes,
                activities.write_answer,
            ],
            workflow_runner=new_sandbox_runner(),
        ):
            question = "How does durable execution help agentic workflows?"
            handle = await client.start_workflow(
                LangGraphResearchWorkflow.run,
                question,
                id=f"test-langgraph-{uuid.uuid4()}",
                task_queue=TASK_QUEUE,
            )
            answer = await handle.result()

    assert question in answer
    assert "A: [llm]" in answer
    # The grade node asks for one follow-up round, so notes from both the
    # initial topics and the follow-up topic must be present.
    assert "background context" in answer
