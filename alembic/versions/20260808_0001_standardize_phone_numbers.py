"""standardize phone numbers

Revision ID: 20260808_0001
Revises: 20260728_0002
Create Date: 2026-08-08
"""

from alembic import op


revision = "20260808_0001"
down_revision = "20260728_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Fail clearly instead of letting the unique phone index fail midway when
    # legacy +919... and 919... records represent the same identity.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM users
                GROUP BY regexp_replace(phone, '[^0-9]', '', 'g')
                HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION 'Duplicate user identities exist after phone normalization';
            END IF;
        END $$;
        """
    )
    op.execute("UPDATE users SET phone = regexp_replace(phone, '[^0-9]', '', 'g')")
    op.execute(
        "UPDATE message_logs SET phone = regexp_replace(phone, '[^0-9]', '', 'g') WHERE phone IS NOT NULL"
    )
    op.execute(
        "UPDATE outbound_message_outbox SET to_phone = regexp_replace(to_phone, '[^0-9]', '', 'g')"
    )

    op.create_check_constraint(
        "ck_users_phone_canonical",
        "users",
        "phone ~ '^[0-9]{8,15}$'",
    )
    op.create_check_constraint(
        "ck_message_logs_phone_canonical",
        "message_logs",
        "phone IS NULL OR phone ~ '^[0-9]{8,15}$'",
    )
    op.create_check_constraint(
        "ck_outbox_phone_canonical",
        "outbound_message_outbox",
        "to_phone ~ '^[0-9]{8,15}$'",
    )


def downgrade() -> None:
    op.drop_constraint("ck_outbox_phone_canonical", "outbound_message_outbox", type_="check")
    op.drop_constraint("ck_message_logs_phone_canonical", "message_logs", type_="check")
    op.drop_constraint("ck_users_phone_canonical", "users", type_="check")
