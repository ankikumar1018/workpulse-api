
"""Poll recurring schedules and dispatch their communication jobs."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.domain.enums import Channel, CommunicationJobStatus
from app.domain.idempotency import build_communication_job_key
from app.infrastructure.db.models import (
    CommunicationJob,
    ScheduleWorkItem,
    ScheduleWorker,
    WorkItem,
)
from app.infrastructure.factory import Factory
from app.infrastructure.providers.whatsapp import WhatsAppCloudProvider
from app.repositories.schedule import ScheduleRepository
from app.domain.scheduling import calculate_next_execution_at_utc
from core.config import settings
from core.database import async_session_maker

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 5
BATCH_SIZE = 50


async def run_scheduler_cycle() -> None:
    now = datetime.now(UTC)

    async with async_session_maker() as session:
        schedule_repository = ScheduleRepository(session)
        due_schedules = await schedule_repository.get_due_schedules(
            now=now,
            limit=BATCH_SIZE,
        )

        for schedule in due_schedules:
            execution_at = schedule.next_run_at_utc

            if execution_at is None:
                continue

            worker_result = await session.execute(
                select(ScheduleWorker.worker_id).where(
                    ScheduleWorker.organization_id == schedule.organization_id,
                    ScheduleWorker.schedule_id == schedule.id,
                )
            )
            worker_ids = set(worker_result.scalars().all())

            if not worker_ids:
                logger.warning(
                    "Schedule %s has no selected workers",
                    schedule.id,
                )
                schedule.next_run_at_utc = calculate_next_execution_at_utc(
                    reference_at=now,
                    timezone=schedule.timezone,
                    window_start_local=schedule.window_start_local,
                    window_end_local=schedule.window_end_local,
                    interval_seconds=schedule.interval_seconds,
                )
                continue

            work_item_result = await session.execute(
                select(WorkItem.id, WorkItem.worker_id)
                .join(
                    ScheduleWorkItem,
                    ScheduleWorkItem.work_item_id == WorkItem.id,
                )
                .where(
                    ScheduleWorkItem.organization_id == schedule.organization_id,
                    ScheduleWorkItem.schedule_id == schedule.id,
                    WorkItem.organization_id == schedule.organization_id,
                    WorkItem.worker_id.in_(worker_ids),
                )
            )

            assigned_work_items = work_item_result.all()

            for work_item_id, worker_id in assigned_work_items:
                job_key = build_communication_job_key(
                    organization_id=schedule.organization_id,
                    schedule_id=schedule.id,
                    template_id=schedule.template_id,
                    worker_id=worker_id,
                    work_item_id=work_item_id,
                    execution_at=execution_at,
                )

                existing_result = await session.execute(
                    select(CommunicationJob.id).where(
                        CommunicationJob.organization_id == schedule.organization_id,
                        CommunicationJob.job_key == job_key,
                    )
                )

                if existing_result.scalar_one_or_none() is not None:
                    continue

                job = CommunicationJob(
                    organization_id=schedule.organization_id,
                    schedule_id=schedule.id,
                    template_id=schedule.template_id,
                    work_item_id=work_item_id,
                    worker_id=worker_id,
                    channel=Channel.WHATSAPP,
                    execution_at=execution_at,
                    job_key=job_key,
                    status=CommunicationJobStatus.PENDING,
                )

                session.add(job)

            if not assigned_work_items:
                logger.warning(
                    "Schedule %s has no selected work items assigned to its selected workers",
                    schedule.id,
                )

            schedule.next_run_at_utc = calculate_next_execution_at_utc(
                reference_at=now,
                timezone=schedule.timezone,
                window_start_local=schedule.window_start_local,
                window_end_local=schedule.window_end_local,
                interval_seconds=schedule.interval_seconds,
            )

        await session.commit()

        pending_result = await session.execute(
            select(
                CommunicationJob.id,
                CommunicationJob.organization_id,
            )
            .where(
                CommunicationJob.status == CommunicationJobStatus.PENDING,
                CommunicationJob.execution_at <= now,
            )
            .order_by(
                CommunicationJob.execution_at,
                CommunicationJob.id,
            )
            .limit(BATCH_SIZE)
        )

        pending_jobs = list(pending_result.all())

        if not pending_jobs:
            return

        processor = Factory.get_message_job_processor(session)

        provider = WhatsAppCloudProvider(
            access_token=settings.WHATSAPP_ACCESS_TOKEN,
            phone_number_id=settings.WHATSAPP_PHONE_NUMBER_ID,
            api_version=settings.WHATSAPP_API_VERSION,
        )

        for job_id, organization_id in pending_jobs:
            try:
                await processor.process(
                    job_id=job_id,
                    organization_id=organization_id,
                    provider=provider,
                )
            except Exception:
                await session.rollback()
                logger.exception(
                    "Failed to process communication job %s",
                    job_id,
                )


async def run_scheduler() -> None:
    while True:
        try:
            await run_scheduler_cycle()
        except Exception:
            logger.exception("Scheduler cycle failed")

        await asyncio.sleep(POLL_INTERVAL_SECONDS)
