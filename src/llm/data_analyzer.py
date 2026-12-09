"""Data completeness analyzer for connections.

Algorithmic scoring (no LLM) — runs as a pipeline step after scoring.
Computes a 0-100 data completeness score and identifies missing fields.
"""

import logging

from sqlmodel import select

from src.database.engine import get_session
from src.database.models import Connection, get_enrichment_data

logger = logging.getLogger(__name__)

# Field weights for completeness scoring
FIELD_WEIGHTS: list[tuple[str, int, str]] = [
    # (field_check_name, weight, enrichment_source)
    ("current_role", 15, "enrichment"),
    ("current_company", 15, "enrichment"),
    ("email", 15, "hunter"),
    ("headline", 10, "enrichment"),
    ("about_summary", 10, "enrichment"),
    ("experiences_2plus", 10, "enrichment"),
    ("recent_activity", 10, "rapidapi"),
    ("location", 5, "enrichment"),
    ("skills", 5, "enrichment"),
    ("conversation_history", 5, "linkedin_dump"),
]


def compute_completeness(connection: Connection) -> tuple[float, list[str], list[dict]]:
    """Compute data completeness for a single connection.

    Args:
        connection: The connection to analyze.

    Returns:
        Tuple of (score 0-100, missing_field_names, suggested_actions).
    """
    enrichment = get_enrichment_data(connection)
    score = 0
    missing: list[str] = []
    suggestions: list[dict] = []

    for field_name, weight, source in FIELD_WEIGHTS:
        has_data = _check_field(connection, enrichment, field_name)
        if has_data:
            score += weight
        else:
            missing.append(field_name)
            suggestions.append({
                "field": field_name,
                "weight": weight,
                "source": source,
                "description": f"Adding {field_name} would improve score by {weight} points",
            })

    # Sort suggestions by weight descending (most impactful first)
    suggestions.sort(key=lambda s: s["weight"], reverse=True)

    return score, missing, suggestions


def _check_field(connection: Connection, enrichment: dict, field_name: str) -> bool:
    """Check if a specific data field is present."""
    if field_name == "current_role":
        return bool(connection.current_role or enrichment.get("job_title") or enrichment.get("title"))

    if field_name == "current_company":
        return bool(connection.current_company or enrichment.get("company"))

    if field_name == "email":
        return bool(connection.email)

    if field_name == "headline":
        return bool(enrichment.get("headline"))

    if field_name == "about_summary":
        return bool(enrichment.get("about") or enrichment.get("summary"))

    if field_name == "experiences_2plus":
        experiences = enrichment.get("experiences") or enrichment.get("experience") or []
        return len(experiences) >= 2

    if field_name == "recent_activity":
        return bool(connection.activity_log and len(connection.activity_log) > 0)

    if field_name == "location":
        return bool(connection.location or enrichment.get("location"))

    if field_name == "skills":
        skills = enrichment.get("skills")
        if isinstance(skills, list) and len(skills) > 0:
            return True
        # Check skills embedded in experiences
        for exp in (enrichment.get("experiences") or enrichment.get("experience") or []):
            if exp.get("skills"):
                return True
        return False

    if field_name == "conversation_history":
        return bool(connection.message_count and connection.message_count > 0)

    return False


def analyze_all_connections(min_score: float | None = None) -> dict:
    """Run data completeness analysis on all scored connections.

    Args:
        min_score: Only analyze connections with reconnect_score >= this value.

    Returns:
        Dict with stats: {"analyzed": N, "updated": N, "avg_completeness": float}
    """
    stats = {"analyzed": 0, "updated": 0, "total_completeness": 0.0}

    with get_session() as session:
        query = select(Connection).where(
            Connection.reconnect_score.isnot(None)
        )
        if min_score is not None:
            query = query.where(Connection.reconnect_score >= min_score)

        connections = session.exec(query).all()

        for conn in connections:
            score, missing, suggestions = compute_completeness(conn)

            conn.data_completeness_score = score
            conn.missing_data_fields = missing
            session.add(conn)

            stats["analyzed"] += 1
            stats["updated"] += 1
            stats["total_completeness"] += score

    stats["avg_completeness"] = (
        stats["total_completeness"] / stats["analyzed"]
        if stats["analyzed"] > 0
        else 0
    )

    logger.info(
        "Data completeness: analyzed %d contacts, avg score %.1f",
        stats["analyzed"],
        stats["avg_completeness"],
    )
    return stats
