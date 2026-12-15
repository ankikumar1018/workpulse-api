"""add schedule workers

Revision ID: c8d7e6f5a4b3
Revises: 271452486fae
Create Date: 2026-12-14
"""

import sqlalchemy as sa

from alembic import op

revision = "c8d7e6f5a4b3"
down_revision = "271452486fae"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schedule_workers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "schedule_id"],
            ["schedules.organization_id", "schedules.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "worker_id"],
            ["workers.organization_id", "workers.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "schedule_id",
            "worker_id",
            name="uq_schedule_workers_org_schedule_worker",
        ),
    )


def downgrade() -> None:
    op.drop_table("schedule_workers")
