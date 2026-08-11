"""add mobile attachments and threaded support messages

Revision ID: 20260811_0001
Revises: 20260810_0001
"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260811_0001"
down_revision = "20260810_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inquiry_attachments",
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("uploaded_by_user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("object_uri", sa.Text(), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_inquiry_attachments_inquiry_id", "inquiry_attachments", ["inquiry_id"]
    )
    op.create_index(
        "ix_inquiry_attachments_uploaded_by_user_id",
        "inquiry_attachments",
        ["uploaded_by_user_id"],
    )

    op.create_table(
        "support_messages",
        sa.Column("support_request_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("sender", sa.String(length=16), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["support_request_id"], ["support_requests.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_support_messages_support_request_id",
        "support_messages",
        ["support_request_id"],
    )
    op.create_index("ix_support_messages_sender", "support_messages", ["sender"])

    bind = op.get_bind()
    requests = bind.execute(
        sa.text(
            "SELECT id, message, admin_response, created_at, updated_at "
            "FROM support_requests"
        )
    ).mappings()
    for request in requests:
        bind.execute(
            sa.text(
                "INSERT INTO support_messages "
                "(id, support_request_id, sender, message, created_at, updated_at) "
                "VALUES (:id, :request_id, 'user', :message, :created_at, :updated_at)"
            ),
            {
                "id": str(uuid4()),
                "request_id": request["id"],
                "message": request["message"],
                "created_at": request["created_at"],
                "updated_at": request["created_at"],
            },
        )
        if request["admin_response"]:
            bind.execute(
                sa.text(
                    "INSERT INTO support_messages "
                    "(id, support_request_id, sender, message, created_at, updated_at) "
                    "VALUES (:id, :request_id, 'admin', :message, :created_at, :updated_at)"
                ),
                {
                    "id": str(uuid4()),
                    "request_id": request["id"],
                    "message": request["admin_response"],
                    "created_at": request["updated_at"],
                    "updated_at": request["updated_at"],
                },
            )


def downgrade() -> None:
    op.drop_table("support_messages")
    op.drop_table("inquiry_attachments")
