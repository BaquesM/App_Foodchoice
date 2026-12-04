"""add cookbooks, cookbook_recipes, and cookbook_shares tables

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'cookbooks',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('user_accounts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('title', sa.String(length=150), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('source_cookbook_id', sa.Integer(), sa.ForeignKey('cookbooks.id', ondelete='SET NULL'), nullable=True),
        sa.UniqueConstraint('account_id', 'title', name='unique_account_cookbook_title'),
    )
    op.create_index('ix_cookbooks_account_id', 'cookbooks', ['account_id'])
    op.create_index('ix_cookbooks_source_cookbook_id', 'cookbooks', ['source_cookbook_id'])

    op.create_table(
        'cookbook_recipes',
        sa.Column('cookbook_id', sa.Integer(), sa.ForeignKey('cookbooks.id', ondelete='CASCADE'), nullable=False),
        sa.Column('recipe_id', sa.Integer(), sa.ForeignKey('recipes.id', ondelete='CASCADE'), nullable=False),
        sa.PrimaryKeyConstraint('cookbook_id', 'recipe_id'),
    )

    op.create_table(
        'cookbook_shares',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('cookbook_id', sa.Integer(), sa.ForeignKey('cookbooks.id', ondelete='CASCADE'), nullable=False),
        sa.Column('shared_with_account_id', sa.Integer(), sa.ForeignKey('user_accounts.id', ondelete='CASCADE'), nullable=False),
        sa.UniqueConstraint('cookbook_id', 'shared_with_account_id', name='unique_cookbook_account_share'),
    )
    op.create_index('ix_cookbook_shares_shared_with', 'cookbook_shares', ['shared_with_account_id'])


def downgrade() -> None:
    op.drop_index('ix_cookbook_shares_shared_with', table_name='cookbook_shares')
    op.drop_table('cookbook_shares')
    op.drop_table('cookbook_recipes')
    op.drop_index('ix_cookbooks_source_cookbook_id', table_name='cookbooks')
    op.drop_index('ix_cookbooks_account_id', table_name='cookbooks')
    op.drop_table('cookbooks')
