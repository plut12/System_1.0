"""Organization counters and member-owned suite installations."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SkillMarketMetric(Base):
    __tablename__ = 'skill_market_metrics'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id'], ondelete='CASCADE'),
        CheckConstraint('uses >= 0 AND additions >= 0', name='ck_skill_market_counts'),
    )

    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    skill_id: Mapped[UUID] = mapped_column(primary_key=True)
    uses: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))
    additions: Mapped[int] = mapped_column(BigInteger, server_default=text('0'))


class MemberSkillSuite(Base):
    __tablename__ = 'member_skill_suites'
    __table_args__ = (
        ForeignKeyConstraint(['org_id', 'member_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'),
        CheckConstraint('length(suite_id) between 1 and 64', name='ck_member_skill_suite_id'),
    )

    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    member_id: Mapped[UUID] = mapped_column(primary_key=True)
    suite_id: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text('true'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
