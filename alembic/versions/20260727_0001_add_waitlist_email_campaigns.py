"""add production waitlist email campaigns

Revision ID: 20260727_0001
Revises: 20260725_0001
"""

from alembic import op


revision = "20260727_0001"
down_revision = "20260725_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The staging Supabase project already has this table. Production does not,
    # so keep the migration safe for both database histories.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.waitlist (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            email text NOT NULL UNIQUE,
            created_at timestamptz NOT NULL DEFAULT timezone('utc', now()),
            name text,
            city text,
            referral_code text UNIQUE,
            referred_by text,
            position integer,
            referral_count integer NOT NULL DEFAULT 0,
            is_bumped boolean NOT NULL DEFAULT false,
            role text NOT NULL DEFAULT 'seeker',
            meta jsonb NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute("ALTER TABLE public.waitlist ADD COLUMN IF NOT EXISTS email_consent boolean")
    op.execute("ALTER TABLE public.waitlist ADD COLUMN IF NOT EXISTS consent_source varchar(80)")
    op.execute("ALTER TABLE public.waitlist ADD COLUMN IF NOT EXISTS consent_at timestamptz")
    op.execute("ALTER TABLE public.waitlist ADD COLUMN IF NOT EXISTS email_status varchar(24)")
    op.execute("ALTER TABLE public.waitlist ADD COLUMN IF NOT EXISTS unsubscribed_at timestamptz")
    op.execute("ALTER TABLE public.waitlist ADD COLUMN IF NOT EXISTS suppression_reason text")
    op.execute(
        """
        UPDATE public.waitlist
        SET email_consent = true,
            consent_source = COALESCE(consent_source, 'legacy_waitlist'),
            consent_at = COALESCE(consent_at, created_at),
            email_status = COALESCE(email_status, 'active')
        WHERE email_consent IS NULL OR email_status IS NULL
        """
    )
    op.execute("ALTER TABLE public.waitlist ALTER COLUMN email_consent SET DEFAULT true")
    op.execute("ALTER TABLE public.waitlist ALTER COLUMN email_consent SET NOT NULL")
    op.execute("ALTER TABLE public.waitlist ALTER COLUMN email_status SET DEFAULT 'active'")
    op.execute("ALTER TABLE public.waitlist ALTER COLUMN email_status SET NOT NULL")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_waitlist_email_consent ON public.waitlist (email_consent)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_waitlist_email_status ON public.waitlist (email_status)"
    )

    op.execute(
        """
        CREATE TABLE email_campaigns (
            id uuid PRIMARY KEY,
            name varchar(160) NOT NULL,
            subject varchar(240) NOT NULL,
            preview_text varchar(240),
            headline varchar(240) NOT NULL,
            body_text text NOT NULL,
            cta_label varchar(80),
            cta_url text,
            status varchar(24) NOT NULL DEFAULT 'draft',
            audience_filter jsonb NOT NULL DEFAULT '{}'::jsonb,
            from_name varchar(120) NOT NULL,
            from_address varchar(320) NOT NULL,
            reply_to varchar(320),
            recipient_count integer NOT NULL DEFAULT 0,
            test_sent_at timestamptz,
            launched_at timestamptz,
            completed_at timestamptz,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX ix_email_campaigns_status ON email_campaigns (status)")

    op.execute(
        """
        CREATE TABLE email_campaign_recipients (
            id uuid PRIMARY KEY,
            campaign_id uuid NOT NULL REFERENCES email_campaigns(id) ON DELETE CASCADE,
            contact_id uuid REFERENCES public.waitlist(id) ON DELETE SET NULL,
            email varchar(320) NOT NULL,
            name varchar(200),
            status varchar(24) NOT NULL DEFAULT 'queued',
            attempts integer NOT NULL DEFAULT 0,
            provider_email_id varchar(160) UNIQUE,
            last_error text,
            sent_at timestamptz,
            delivered_at timestamptz,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            CONSTRAINT uq_email_campaign_recipient UNIQUE (campaign_id, email)
        )
        """
    )
    for column in ("campaign_id", "contact_id", "email", "status", "provider_email_id"):
        op.execute(
            f"CREATE INDEX ix_email_campaign_recipients_{column} "
            f"ON email_campaign_recipients ({column})"
        )

    op.execute(
        """
        CREATE TABLE email_delivery_events (
            id uuid PRIMARY KEY,
            recipient_id uuid REFERENCES email_campaign_recipients(id) ON DELETE SET NULL,
            provider_event_id varchar(180) NOT NULL UNIQUE,
            event_type varchar(80) NOT NULL,
            payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL
        )
        """
    )
    for column in ("recipient_id", "provider_event_id", "event_type"):
        op.execute(
            f"CREATE INDEX ix_email_delivery_events_{column} "
            f"ON email_delivery_events ({column})"
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS email_delivery_events")
    op.execute("DROP TABLE IF EXISTS email_campaign_recipients")
    op.execute("DROP TABLE IF EXISTS email_campaigns")
    # Keep waitlist contacts and consent history on downgrade.
