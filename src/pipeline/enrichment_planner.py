"""Decide which contacts get the day's enrichment budget, and why.

Order (each contact appears once, with the reason it was chosen):
1. priority        Contacts in the deal pipeline or marked "always", if never enriched
                   or enriched more than 60 days ago
2. new_connection  Connections made in the last 90 days
3. relationship    People you've messaged or who engaged with you, most recent first
4. goal_fit        Best fit with your goals, by pre-score (tiers 1 and 2)
5. refresh         High-value contacts whose profile is more than 6 months old.
                   About 10% of the budget is reserved for this; unused reserve
                   goes back to the buckets above.

Skipped: contacts without a LinkedIn URL, contacts marked "never suggest", and
contacts whose last attempt failed and are still backing off (see
src/ingestion/rapidapi_linkedin.py). A changed LinkedIn URL clears the back-off.
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import or_, select

from src.config import settings
from src.database.engine import get_session
from src.database.models import Connection, EnrichmentAttempt

logger = logging.getLogger(__name__)

PIPELINE_REFRESH_DAYS = 60
NEW_CONNECTION_DAYS = 90
STALE_DAYS = 180
REFRESH_SHARE = 0.1


def _days(dt: Optional[datetime], now: datetime) -> Optional[int]:
    return (now - dt).days if dt else None


def plan_enrichment(budget: Optional[int] = None, now: Optional[datetime] = None) -> list[dict]:
    """Return up to `budget` contacts to enrich, in priority order.

    Each item: {"id", "name", "bucket", "reason"}.
    """
    budget = settings.daily_enrich_budget if budget is None else budget
    now = now or datetime.utcnow()
    if budget <= 0:
        return []

    refresh_reserve = round(budget * REFRESH_SHARE) if budget >= 10 else 0
    plan: list[dict] = []
    seen: set[str] = set()

    with get_session() as session:
        backing_off = {
            cid: url
            for cid, url in session.exec(
                select(EnrichmentAttempt.connection_id, EnrichmentAttempt.linkedin_url).where(
                    EnrichmentAttempt.retry_after > now
                )
            ).all()
        }

        def eligible():
            return select(Connection).where(
                Connection.linkedin_url.isnot(None),
                or_(Connection.user_priority.is_(None), Connection.user_priority != "never"),
            )

        def take(query, bucket: str, reason, limit: int) -> None:
            if limit <= 0:
                return
            # Over-fetch so skipped rows don't leave the bucket short
            rows = session.exec(query.limit(limit + len(seen) + len(backing_off))).all()
            added = 0
            for c in rows:
                if added >= limit:
                    break
                if c.id in seen or backing_off.get(c.id) == c.linkedin_url:
                    continue
                seen.add(c.id)
                plan.append({"id": c.id, "name": c.name, "bucket": bucket, "reason": reason(c)})
                added += 1

        def remaining() -> int:
            return budget - len(plan)

        def fill_main(limit_total: int) -> None:
            stale_pipeline = now - timedelta(days=PIPELINE_REFRESH_DAYS)
            take(
                eligible()
                .where(
                    or_(
                        Connection.acquisition_role.isnot(None),
                        Connection.pipeline_stage.isnot(None),
                        Connection.user_priority == "always",
                    ),
                    or_(Connection.pipeline_stage.is_(None), Connection.pipeline_stage != "lost"),
                    or_(Connection.enriched_at.is_(None), Connection.enriched_at < stale_pipeline),
                )
                .order_by(Connection.enriched_at.is_not(None), Connection.pipeline_updated_at.desc()),
                "priority",
                lambda c: (
                    f"In your pipeline ({c.pipeline_stage or c.acquisition_role})"
                    if (c.pipeline_stage or c.acquisition_role)
                    else "Marked always-suggest"
                )
                + (f"; profile is {_days(c.enriched_at, now)} days old" if c.enriched_at else ""),
                limit_total - len(plan),
            )
            take(
                eligible()
                .where(
                    Connection.enriched_at.is_(None),
                    Connection.connected_on >= now - timedelta(days=NEW_CONNECTION_DAYS),
                )
                .order_by(Connection.connected_on.desc()),
                "new_connection",
                lambda c: f"New connection ({c.connected_on:%Y-%m-%d})",
                limit_total - len(plan),
            )
            take(
                eligible()
                .where(
                    Connection.enriched_at.is_(None),
                    or_(
                        Connection.message_count > 0,
                        Connection.engagement_score > 0,
                        Connection.has_recommendation == True,  # noqa: E712
                        Connection.endorsement_count > 0,
                    ),
                )
                .order_by(
                    Connection.last_message_date.desc().nulls_last(),
                    Connection.last_engagement_date.desc().nulls_last(),
                ),
                "relationship",
                lambda c: (
                    f"{c.message_count} messages, last {c.last_message_date:%Y-%m-%d}"
                    if c.message_count and c.last_message_date
                    else "Engaged with you (reactions, endorsements or a recommendation)"
                ),
                limit_total - len(plan),
            )
            take(
                eligible()
                .where(Connection.enriched_at.is_(None), Connection.pre_score_tier.in_([1, 2]))
                .order_by(Connection.pre_score.desc()),
                "goal_fit",
                lambda c: f"Goal-fit pre-score {c.pre_score:.0f}",
                limit_total - len(plan),
            )

        fill_main(budget - refresh_reserve)
        take(
            eligible()
            .where(
                Connection.enriched_at < now - timedelta(days=STALE_DAYS),
                Connection.reconnect_score >= settings.min_queue_score,
            )
            .order_by(Connection.reconnect_score.desc()),
            "refresh",
            lambda c: f"Score {c.reconnect_score:.0f}, profile is {_days(c.enriched_at, now)} days old",
            remaining(),
        )
        if remaining() > 0:
            fill_main(budget)

    counts: dict[str, int] = {}
    for item in plan:
        counts[item["bucket"]] = counts.get(item["bucket"], 0) + 1
    logger.info("Enrichment plan: %s (backing off: %d)", counts, len(backing_off))
    return plan
