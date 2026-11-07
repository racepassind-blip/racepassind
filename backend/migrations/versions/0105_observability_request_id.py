"""Persist request correlation IDs for admin investigations."""
from alembic import op
import sqlalchemy as sa

revision = '0105_observability_request_id'
down_revision = '0104_registration_approval'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('traffic_events', sa.Column('request_id', sa.String(36), nullable=True))
    op.create_index('ix_traffic_events_request_id', 'traffic_events', ['request_id'])


def downgrade():
    op.drop_index('ix_traffic_events_request_id', table_name='traffic_events')
    op.drop_column('traffic_events', 'request_id')
