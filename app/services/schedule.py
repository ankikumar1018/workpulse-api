
"""Schedule configuration and lifecycle business logic."""

from __future__ import annotations
from fastapi.encoders import jsonable_encoder

from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.responses import schedule
from sqlalchemy import delete, select

from app.api.errors import NotFoundError, UnprocessableEntityError
from app.domain.enums import AuditAction, EntityStatus, ScheduleStatus
from app.domain.scheduling import calculate_next_execution_at_utc
from app.infrastructure.db.models import (
    Department,
    Project,
    Schedule,
    ScheduleWorker,
    ScheduleWorkItem,
    Template,
    Worker,
    WorkItem,
)
from app.repositories.audit import AuditRepository
from app.repositories.schedule import ScheduleRepository


class ScheduleService:
    """Manage schedules within active tenant-owned project configuration."""

    def __init__(
        self,
        repository: ScheduleRepository,
        audit_repository: AuditRepository | None = None,
    ):
        self.repository = repository
        self.audit_repository = audit_repository

    async def _validate_scope(
        self,
        *,
        project_id: UUID,
        department_id: UUID,
        template_id: UUID,
        organization_id: UUID,
    ) -> tuple[Project, Department, Template]:
        session = self.repository.session
        project = await session.get(Project, project_id)
        if project is None or project.organization_id != organization_id:
            raise NotFoundError(f"Project '{project_id}' not found")
        department = await session.get(Department, department_id)
        if department is None or department.organization_id != organization_id:
            raise NotFoundError(f"Department '{department_id}' not found")
        template = await session.get(Template, template_id)
        if template is None or template.organization_id != organization_id:
            raise NotFoundError(f"Template '{template_id}' not found")
        if department.project_id != project_id:
            raise UnprocessableEntityError("Department must belong to the selected project")
        if template.project_id != project_id:
            raise UnprocessableEntityError("Template must belong to the selected project")
        if project.status == EntityStatus.ARCHIVED:
            raise UnprocessableEntityError("Archived projects cannot have active schedules")
        if department.status == EntityStatus.ARCHIVED:
            raise UnprocessableEntityError("Archived departments cannot have active schedules")
        if template.status == EntityStatus.ARCHIVED:
            raise UnprocessableEntityError("Archived templates cannot be scheduled")
        return project, department, template

    async def _validate_work_items(
        self,
        *,
        work_item_ids: list[UUID],
        organization_id: UUID,
        project_id: UUID,
        department_id: UUID,
    ) -> list[WorkItem]:
        if len(work_item_ids) != len(set(work_item_ids)):
            raise UnprocessableEntityError("Duplicate work item IDs are not allowed")

        if not work_item_ids:
            return []

        result = await self.repository.session.execute(
            select(WorkItem).where(
                WorkItem.id.in_(work_item_ids),
                WorkItem.organization_id == organization_id,
                WorkItem.project_id == project_id,
                WorkItem.department_id == department_id,
            )
        )
        work_items = list(result.scalars().all())

        if len(work_items) != len(work_item_ids):
            raise UnprocessableEntityError(
                "All selected work items must belong to the selected project and department"
            )

        return work_items

    async def _validate_workers(
        self,
        *,
        worker_ids: list[UUID],
        organization_id: UUID,
    ) -> list[Worker]:
        """Validate selected workers belong to the organization."""

        if len(worker_ids) != len(set(worker_ids)):
            raise UnprocessableEntityError("Duplicate worker IDs are not allowed")

        if not worker_ids:
            return []

        result = await self.repository.session.execute(
            select(Worker).where(
                Worker.id.in_(worker_ids),
                Worker.organization_id == organization_id,
            )
        )
        workers = list(result.scalars().all())

        if len(workers) != len(worker_ids):
            raise UnprocessableEntityError(
                "All selected workers must belong to the current organization"
            )

        return workers

    async def _replace_schedule_work_items(
        self,
        *,
        schedule_id: UUID,
        organization_id: UUID,
        work_item_ids: list[UUID],
    ) -> None:
        session = self.repository.session

        await session.execute(
            delete(ScheduleWorkItem).where(
                ScheduleWorkItem.schedule_id == schedule_id,
                ScheduleWorkItem.organization_id == organization_id,
            )
        )

        session.add_all(
            [
                ScheduleWorkItem(
                    organization_id=organization_id,
                    schedule_id=schedule_id,
                    work_item_id=work_item_id,
                )
                for work_item_id in work_item_ids
            ]
        )

    async def _replace_schedule_workers(
        self,
        *,
        schedule_id: UUID,
        organization_id: UUID,
        worker_ids: list[UUID],
    ) -> None:
        """Replace workers selected for a schedule."""

        session = self.repository.session

        await session.execute(
            delete(ScheduleWorker).where(
                ScheduleWorker.schedule_id == schedule_id,
                ScheduleWorker.organization_id == organization_id,
            )
        )

        session.add_all(
            [
                ScheduleWorker(
                    organization_id=organization_id,
                    schedule_id=schedule_id,
                    worker_id=worker_id,
                )
                for worker_id in worker_ids
            ]
        )

    async def _get_schedule_worker_ids(
        self,
        *,
        schedule_id: UUID,
        organization_id: UUID,
    ) -> list[UUID]:
        result = await self.repository.session.execute(
            select(ScheduleWorker.worker_id).where(
                ScheduleWorker.schedule_id == schedule_id,
                ScheduleWorker.organization_id == organization_id,
            )
        )
        return list(result.scalars().all())

    @staticmethod
    def _validate_configuration(
        *,
        timezone: str,
        window_start_local: time,
        window_end_local: time,
        interval_seconds: int,
    ) -> None:
        try:
            ZoneInfo(timezone)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise UnprocessableEntityError(f"Unknown timezone '{timezone}'") from error
        if window_start_local >= window_end_local:
            raise UnprocessableEntityError("Schedule end time must be later than start time")
        if interval_seconds <= 0:
            raise UnprocessableEntityError("Schedule interval must be greater than zero")

    async def create_schedule(
        self,
        *,
        organization_id: UUID,
        actor_user_id: UUID,
        project_id: UUID,
        department_id: UUID,
        template_id: UUID,
        work_item_ids: list[UUID],
        worker_ids: list[UUID],
        timezone: str,
        window_start_local: time,
        window_end_local: time,
        interval_seconds: int,
    ) -> Schedule:
        self._validate_configuration(
            timezone=timezone,
            window_start_local=window_start_local,
            window_end_local=window_end_local,
            interval_seconds=interval_seconds,
        )
        await self._validate_scope(
            project_id=project_id,
            department_id=department_id,
            template_id=template_id,
            organization_id=organization_id,
        )
        await self._validate_work_items(
            work_item_ids=work_item_ids,
            organization_id=organization_id,
            project_id=project_id,
            department_id=department_id,
        )
        await self._validate_workers(
            worker_ids=worker_ids,
            organization_id=organization_id,
        )

        session = self.repository.session
        schedule = Schedule(
            organization_id=organization_id,
            project_id=project_id,
            department_id=department_id,
            template_id=template_id,
            timezone=timezone,
            window_start_local=window_start_local,
            window_end_local=window_end_local,
            interval_seconds=interval_seconds,
            status=ScheduleStatus.PAUSED,
        )

        try:
            session.add(schedule)
            await session.flush()

            await self._replace_schedule_work_items(
                schedule_id=schedule.id,
                organization_id=organization_id,
                work_item_ids=work_item_ids,
            )
            await self._replace_schedule_workers(
                schedule_id=schedule.id,
                organization_id=organization_id,
                worker_ids=worker_ids,
            )

            await session.commit()
            await session.refresh(schedule)
        except Exception:
            await session.rollback()
            raise

        await self._audit(
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            action=AuditAction.CREATE,
            schedule=schedule,
            metadata={
                "project_id": str(project_id),
                "template_id": str(template_id),
                "work_item_ids": [str(work_item_id) for work_item_id in work_item_ids],
                "worker_ids": [str(worker_id) for worker_id in worker_ids],
            },
        )
        return schedule

    async def get_schedule(self, *, schedule_id: UUID, organization_id: UUID) -> Schedule:
        schedule = await self.repository.get_in_organization(
            schedule_id=schedule_id,
            organization_id=organization_id,
        )
        if schedule is None:
            raise NotFoundError(f"Schedule '{schedule_id}' not found")
        return schedule

    async def list_schedules(
        self,
        *,
        project_id: UUID,
        organization_id: UUID,
        limit: int,
        offset: int,
        status: str | None = None,
    ) -> tuple[list[Schedule], int]:
        project = await self.repository.session.get(Project, project_id)
        if project is None or project.organization_id != organization_id:
            raise NotFoundError(f"Project '{project_id}' not found")
        return await self.repository.list_in_project(
            project_id=project_id,
            organization_id=organization_id,
            limit=limit,
            offset=offset,
            status=status,
        )

    async def update_schedule(
        self,
        *,
        schedule_id: UUID,
        organization_id: UUID,
        actor_user_id: UUID,
        update_data: dict[str, Any],
    ) -> Schedule:
        schedule = await self.get_schedule(
            schedule_id=schedule_id,
            organization_id=organization_id,
        )
        if schedule.status == ScheduleStatus.ACTIVE:
            raise UnprocessableEntityError("Pause a schedule before changing its configuration")
        if any(value is None for value in update_data.values()):
            raise UnprocessableEntityError("Schedule configuration values cannot be null")

        update_data = dict(update_data)
        work_item_ids = update_data.pop("work_item_ids", None)
        worker_ids = update_data.pop("worker_ids", None)

        values = {
            "timezone": update_data.get("timezone", schedule.timezone),
            "window_start_local": update_data.get(
                "window_start_local", schedule.window_start_local
            ),
            "window_end_local": update_data.get("window_end_local", schedule.window_end_local),
            "interval_seconds": update_data.get("interval_seconds", schedule.interval_seconds),
        }
        self._validate_configuration(**values)

        scope = {
            "project_id": schedule.project_id,
            "department_id": update_data.get("department_id", schedule.department_id),
            "template_id": update_data.get("template_id", schedule.template_id),
            "organization_id": organization_id,
        }
        await self._validate_scope(**scope)

        if work_item_ids is not None:
            await self._validate_work_items(
                work_item_ids=work_item_ids,
                organization_id=organization_id,
                project_id=schedule.project_id,
                department_id=scope["department_id"],
            )

        if worker_ids is not None:
            await self._validate_workers(
                worker_ids=worker_ids,
                organization_id=organization_id,
            )

        session = self.repository.session

        try:
            for key, value in update_data.items():
                setattr(schedule, key, value)

            if work_item_ids is not None:
                await self._replace_schedule_work_items(
                    schedule_id=schedule.id,
                    organization_id=organization_id,
                    work_item_ids=work_item_ids,
                )

            if worker_ids is not None:
                await self._replace_schedule_workers(
                    schedule_id=schedule.id,
                    organization_id=organization_id,
                    worker_ids=worker_ids,
                )

            await session.commit()
            await session.refresh(schedule)
        except Exception:
            await session.rollback()
            raise

        await self._audit(
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            action=AuditAction.UPDATE,
            schedule=schedule,
            metadata=jsonable_encoder({
                **update_data,
                **(
                    {"work_item_ids": [str(item_id) for item_id in work_item_ids]}
                    if work_item_ids is not None
                    else {}
                ),
                **(
                    {"worker_ids": [str(worker_id) for worker_id in worker_ids]}
                    if worker_ids is not None
                    else {}
                ),
            }
        ),
        )
        return schedule
    async def set_schedule_status(
        self,
        *,
        schedule_id: UUID,
        organization_id: UUID,
        actor_user_id: UUID,
        status: ScheduleStatus,
    ) -> Schedule:
        schedule = await self.get_schedule(
            schedule_id=schedule_id,
            organization_id=organization_id,
        )
        if status == ScheduleStatus.ACTIVE:
            await self._validate_scope(
                project_id=schedule.project_id,
                department_id=schedule.department_id,
                template_id=schedule.template_id,
                organization_id=organization_id,
            )
            worker_ids = await self._get_schedule_worker_ids(
                schedule_id=schedule.id,
                organization_id=organization_id,
            )
            await self._validate_workers(
                worker_ids=worker_ids,
                organization_id=organization_id,
            )
            schedule.next_run_at_utc = calculate_next_execution_at_utc(
                reference_at=datetime.now(UTC),
                timezone=schedule.timezone,
                window_start_local=schedule.window_start_local,
                window_end_local=schedule.window_end_local,
                interval_seconds=schedule.interval_seconds,
            )
        schedule.status = status
        if status == ScheduleStatus.PAUSED:
            schedule.next_run_at_utc = None
        await self.repository.session.commit()
        await self.repository.session.refresh(schedule)
        await self._audit(
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            action=AuditAction.UPDATE,
            schedule=schedule,
            metadata={"status": status.value},
        )
        return schedule

    async def _audit(
        self,
        *,
        organization_id: UUID,
        actor_user_id: UUID,
        action: AuditAction,
        schedule: Schedule,
        metadata: dict[str, Any],
    ) -> None:
        if self.audit_repository is not None:
            await self.audit_repository.record(
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                action=action,
                resource_type="schedule",
                resource_id=schedule.id,
                metadata=metadata,
            )


__all__ = ["ScheduleService"]
