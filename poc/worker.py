"""Temporal worker hosting the LangGraph workflow and its activities.

Usage:
    temporal server start-dev   # in another terminal
    python -m poc.worker
"""

import asyncio
import logging

from temporalio.client import Client
from temporalio.worker import Worker

from poc import activities
from poc.runner import new_sandbox_runner
from poc.shared import TASK_QUEUE
from poc.workflow import LangGraphResearchWorkflow


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    client = await Client.connect("localhost:7233")
    worker = Worker(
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
    )
    logging.info("Worker started on task queue %r", TASK_QUEUE)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
