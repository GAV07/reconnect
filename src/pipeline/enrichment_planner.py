"""Smart enrichment planner — decides daily enrichment budget allocation.

Prioritizes contacts where enrichment would have the most impact on
outreach quality and scoring accuracy.
"""

import logging
from datetime import datetime, timedelta

from sqlmodel import select

from src.config import settings
from src.database.engine import get_session
from src.database.models import Connection

logger = logging.getLogger(__name__)


def plan_enrichment(budget: int | None = None) -> dict:
    """Plan which contacts to enrich with the daily budget.

    Priority order:
    1. "Always prioritize" contacts missing critical data
    2. High pre-score contacts where email finding unlocks email outreach
    3. Contacts where activity data would provide conversation hooks
    4. Re-enrichment of stale data (enriched_at > 90 days)

    Args:
        budget: Max contacts to enrich (default: settings.daily_enrich_budget)

    Returns:
        Dict with plan details and prioritized contact IDs.
    """
    if budget is None:
        budget = settings.daily_enrich_budget

    plan = {
        "total_budget": budget,
        "priority_contacts": [],
        "email_finding": [],
        "activity_refresh": [],
        "re_enrichment": [],
        "allocated": 0,
    }

    remaining = budget

    with get_session() as session:
        # Tier 1: "Always" priority contacts missing critical data
        if remaining > 0:
            always_missing = session.exec(
                select(Connection)
                .where(Connection.user_priority == "always")
                .where(Connection.enriched_at.is_(None))
                .where(Connection.linkedin_url.isnot(None))
                .order_by(Connection.pre_score.desc())
                .limit(remaining)
            ).all()

            for conn in always_missing:
                plan["priority_contacts"].append({
                    "id": conn.id,
                    "name": conn.name,
                    "reason": "User-priority contact, not yet enriched",
                })
            remaining -= len(always_missing)

        # Tier 2: High pre-score contacts needing email (unlocks email channel)
        if remaining > 0:
            need_email = session.exec(
                select(Connection)
                .where(Connection.pre_score_tier == 1)
                .where(Connection.enriched_at.isnot(None))
                .where(
                    (Connection.email.is_(None)) | (Connection.email == "")
                )
                .where(Connection.reconnect_score.isnot(None))
                .where(Connection.reconnect_score >= settings.min_queue_score)
                .order_by(Connection.reconnect_score.desc())
                .limit(remaining)
            ).all()

            for conn in need_email:
                plan["email_finding"].append({
                    "id": conn.id,
                    "name": conn.name,
                    "score": conn.reconnect_score,
                    "reason": "High-score contact, email would unlock outreach",
                })
            remaining -= len(need_email)

        # Tier 3: Contacts where activity data would provide hooks
        if remaining > 0:
            need_activity = session.exec(
                select(Connection)
                .where(Connection.enriched_at.isnot(None))
                .where(Connection.reconnect_score.isnot(None))
                .where(Connection.reconnect_score >= settings.min_queue_score)
                .where(
                    (Connection.activity_log.is_(None))
                )
                .order_by(Connection.reconnect_score.desc())
                .limit(remaining)
            ).all()

            for conn in need_activity:
                plan["activity_refresh"].append({
                    "id": conn.id,
                    "name": conn.name,
                    "reason": "Missing activity data for conversation hooks",
                })
            remaining -= len(need_activity)

        # Tier 4: Re-enrichment of stale data (>90 days old)
        if remaining > 0:
            stale_cutoff = datetime.utcnow() - timedelta(days=90)
            stale = session.exec(
                select(Connection)
                .where(Connection.enriched_at.isnot(None))
                .where(Connection.enriched_at < stale_cutoff)
                .where(Connection.reconnect_score.isnot(None))
                .where(Connection.reconnect_score >= settings.min_queue_score)
                .where(Connection.linkedin_url.isnot(None))
                .order_by(Connection.reconnect_score.desc())
                .limit(remaining)
            ).all()

            for conn in stale:
                days_old = (datetime.utcnow() - conn.enriched_at).days
                plan["re_enrichment"].append({
                    "id": conn.id,
                    "name": conn.name,
                    "days_since_enrichment": days_old,
                    "reason": f"Enrichment data is {days_old} days old",
                })
            remaining -= len(stale)

    plan["allocated"] = budget - remaining

    logger.info(
        "Enrichment plan: %d priority, %d email-finding, %d activity, %d re-enrich (total: %d/%d)",
        len(plan["priority_contacts"]),
        len(plan["email_finding"]),
        len(plan["activity_refresh"]),
        len(plan["re_enrichment"]),
        plan["allocated"],
        budget,
    )
    return plan
