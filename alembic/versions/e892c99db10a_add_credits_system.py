"""add_credits_system

Revision ID: e892c99db10a
Revises: ca9c3b894e07
Create Date: 2026-06-19 18:45:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'e892c99db10a'
down_revision = 'ca9c3b894e07'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Add credit_balance column to suppliers table (defaulting to 5 credits)
    op.add_column('suppliers', sa.Column('credit_balance', sa.Integer(), nullable=False, server_default='5'))

    # 2. Create supplier_credit_transactions table
    op.create_table('supplier_credit_transactions',
        sa.Column('supplier_id', sa.UUID(as_uuid=False), nullable=False),
        sa.Column('transaction_type', sa.String(length=40), nullable=False),
        sa.Column('amount', sa.Integer(), nullable=False),
        sa.Column('balance_after', sa.Integer(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('metadata_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_supplier_credit_transactions_supplier_id'), 'supplier_credit_transactions', ['supplier_id'], unique=False)
    op.create_index(op.f('ix_supplier_credit_transactions_transaction_type'), 'supplier_credit_transactions', ['transaction_type'], unique=False)

    # 3. Create supplier_payment_transactions table
    op.create_table('supplier_payment_transactions',
        sa.Column('supplier_id', sa.UUID(as_uuid=False), nullable=False),
        sa.Column('txnid', sa.String(length=80), nullable=False),
        sa.Column('amount', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('credits', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=40), nullable=False),
        sa.Column('metadata_json', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('id', sa.UUID(as_uuid=False), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_supplier_payment_transactions_supplier_id'), 'supplier_payment_transactions', ['supplier_id'], unique=False)
    op.create_index(op.f('ix_supplier_payment_transactions_txnid'), 'supplier_payment_transactions', ['txnid'], unique=True)
    op.create_index(op.f('ix_supplier_payment_transactions_status'), 'supplier_payment_transactions', ['status'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_supplier_payment_transactions_status'), table_name='supplier_payment_transactions')
    op.drop_index(op.f('ix_supplier_payment_transactions_txnid'), table_name='supplier_payment_transactions')
    op.drop_index(op.f('ix_supplier_payment_transactions_supplier_id'), table_name='supplier_payment_transactions')
    op.drop_table('supplier_payment_transactions')

    op.drop_index(op.f('ix_supplier_credit_transactions_transaction_type'), table_name='supplier_credit_transactions')
    op.drop_index(op.f('ix_supplier_credit_transactions_supplier_id'), table_name='supplier_credit_transactions')
    op.drop_table('supplier_credit_transactions')

    op.drop_column('suppliers', 'credit_balance')
