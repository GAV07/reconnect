"""RapidAPI LinkedIn enrichment (Fresh LinkedIn Profile Data API).

Every attempt is recorded in ``enrichment_attempts`` so that profiles LinkedIn
can't find are not retried every day, and transient errors back off.
"""

from datetime import datetime, timedelta
from typing import Optional

import requests

from src.config import settings
from src.database.engine import get_session
from src.database.models import Connection, EnrichmentAttempt
from src.pipeline.enrichment_extractor import extract_enrichment_fields

RAPIDAPI_HOST = "fresh-linkedin-profile-data.p.rapidapi.com"
RAPIDAPI_BASE_URL = f"https://{RAPIDAPI_HOST}"

# How long to wait before trying a contact again after a failure
NOT_FOUND_RETRY_DAYS = 90  # LinkedIn says the URL doesn't exist (deleted, private, renamed)
ERROR_RETRY_DAYS = [1, 3, 7, 30]  # Transient errors: back off with each consecutive failure


class EnrichmentError(Exception):
    """A failed profile fetch. ``kind`` is not_found, quota, no_key or error."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def fetch_linkedin_profile(linkedin_url: str) -> dict:
    """Fetch a LinkedIn profile from RapidAPI.

    Returns the response dict. Raises EnrichmentError on any failure, including a
    missing API key, so nothing is ever written from placeholder data.
    """
    if not settings.rapidapi_key:
        raise EnrichmentError("no_key", "RAPIDAPI_KEY is not set")

    try:
        response = requests.get(
            f"{RAPIDAPI_BASE_URL}/enrich-lead",
            headers={"x-rapidapi-key": settings.rapidapi_key, "x-rapidapi-host": RAPIDAPI_HOST},
            params={
                "linkedin_url": linkedin_url,
                "include_skills": "true",
                "include_certifications": "false",
                "include_publications": "false",
                "include_honors": "false",
                "include_volunteers": "false",
                "include_projects": "false",
                "include_patents": "false",
                "include_courses": "false",
                "include_organizations": "false",
                "include_profile_status": "false",
                "include_company_public_url": "false",
            },
            timeout=30,
        )
    except requests.RequestException as e:
        raise EnrichmentError("error", f"request failed: {e}") from e

    if response.status_code == 404:
        raise EnrichmentError("not_found", response.text[:200])
    if response.status_code in (401, 403, 429):
        # Bad key, not subscribed, rate limit or monthly quota: stop the run
        raise EnrichmentError("quota", f"{response.status_code}: {response.text[:200]}")
    if response.status_code != 200:
        raise EnrichmentError("error", f"{response.status_code}: {response.text[:200]}")

    profile_data = response.json()
    if profile_data.get("error") or not profile_data.get("data", profile_data):
        raise EnrichmentError("error", str(profile_data.get("message", "empty response"))[:200])

    profile_data["_fetched_at"] = datetime.utcnow().isoformat()
    profile_data["_source"] = "rapidapi"
    return profile_data


def extract_activity_log(profile_data: dict) -> list[dict]:
    """
    Extract and normalize posts/updates into activity_log format.

    Args:
        profile_data: Full RapidAPI profile response

    Returns:
        List of activity items in normalized format
    """
    activity_log = []

    # RapidAPI may have different field names - adapt as needed
    for post in profile_data.get("posts", []):
        activity_log.append({
            "type": "post",
            "content": post.get("text", ""),
            "url": post.get("url", ""),
            "post_type": "Post",
            "source": "rapidapi",
        })

    return activity_log


def _apply_profile(connection: Connection, profile_data: dict) -> None:
    """Store a fetched profile on the connection and update derived fields."""
    data = profile_data.get("data", profile_data)
    connection.raw_enrichment = data

    # Activity log (posts may be at the top level of the response)
    activity_log = extract_activity_log(profile_data)
    if activity_log:
        existing = connection.activity_log or []
        existing_urls = {a.get("url") for a in existing if a.get("url")}
        for item in activity_log:
            if item.get("url") and item.get("url") not in existing_urls:
                existing.append(item)
        connection.activity_log = existing

    if data.get("company"):
        connection.current_company = data["company"]

    # Role: prefer job_title, fall back to headline parsing
    if data.get("job_title"):
        connection.current_role = data["job_title"]
    elif data.get("headline"):
        headline = data["headline"]
        if " | " in headline:
            connection.current_role = headline.split(" | ")[0].strip()
        elif " at " in headline.lower():
            connection.current_role = headline.lower().split(" at ")[0].strip().title()
        else:
            connection.current_role = headline[:100]

    if data.get("location"):
        connection.location = data["location"]
    elif data.get("city"):
        location_parts = [data.get("city"), data.get("state"), data.get("country")]
        connection.location = ", ".join(p for p in location_parts if p)

    extract_enrichment_fields(connection, data, overwrite=True)

    connection.enriched_at = datetime.utcnow()
    connection.updated_at = datetime.utcnow()


def _record_attempt(session, connection: Connection, status: str, error: Optional[str] = None) -> None:
    """Record the outcome so failing contacts back off instead of retrying daily."""
    now = datetime.utcnow()
    attempt = session.get(EnrichmentAttempt, connection.id) or EnrichmentAttempt(connection_id=connection.id)
    if attempt.linkedin_url != connection.linkedin_url:
        attempt.attempts = 0  # A new URL starts fresh
    attempt.linkedin_url = connection.linkedin_url
    attempt.last_status = status
    attempt.last_error = error
    attempt.last_attempt_at = now
    if status == "success":
        attempt.attempts = 0
        attempt.retry_after = None
    else:
        attempt.attempts += 1
        if status == "not_found":
            attempt.retry_after = now + timedelta(days=NOT_FOUND_RETRY_DAYS)
        else:
            idx = min(attempt.attempts, len(ERROR_RETRY_DAYS)) - 1
            attempt.retry_after = now + timedelta(days=ERROR_RETRY_DAYS[idx])
    session.add(attempt)


def enrich_connection(connection_id: str) -> str:
    """Fetch and store a contact's LinkedIn profile.

    Returns "success", "not_found", "error" or "skipped" (no contact or no URL).
    Raises EnrichmentError for "quota" and "no_key", which should stop the whole run.
    """
    with get_session() as session:
        connection = session.get(Connection, connection_id)
        if not connection or not connection.linkedin_url:
            return "skipped"
        try:
            profile_data = fetch_linkedin_profile(connection.linkedin_url)
        except EnrichmentError as e:
            if e.kind in ("quota", "no_key"):
                raise
            _record_attempt(session, connection, e.kind, str(e))
            return e.kind
        _apply_profile(connection, profile_data)
        session.add(connection)
        _record_attempt(session, connection, "success")
        return "success"


def update_connection_from_profile(connection_id: str) -> bool:
    """Enrich one contact. Returns True on success (compatibility wrapper)."""
    try:
        return enrich_connection(connection_id) == "success"
    except EnrichmentError:
        return False


def enrich_connections_batch(
    connection_ids: list[str],
    progress_callback=None,
) -> dict:
    """
    Enrich multiple connections, stopping early on quota or a missing key.

    Returns:
        Dict with counts: {"success": N, "not_found": N, "failed": N, "stopped": reason|None}
    """
    results = {"success": 0, "not_found": 0, "failed": 0, "stopped": None}
    total = len(connection_ids)

    for i, conn_id in enumerate(connection_ids):
        try:
            outcome = enrich_connection(conn_id)
        except EnrichmentError as e:
            results["stopped"] = f"{e.kind}: {e}"
            break
        if outcome == "success":
            results["success"] += 1
        elif outcome == "not_found":
            results["not_found"] += 1
        elif outcome == "error":
            results["failed"] += 1

        if progress_callback:
            progress_callback(i + 1, total)

    return results
