"""Daily pipeline for Reconnect.

Orchestrates the full daily workflow:
1. Import the latest LinkedIn export (explicit path, or auto-detected in Downloads)
2. Update the user profile from the export (explicit path only)
3. Pre-score un-scored contacts
4. Enrich the day's contacts via RapidAPI, in enrichment_planner order (budgeted)
5. Full-score enriched contacts
6. Generate the outreach queue, backfill enrichment columns, build embeddings
7. Score data completeness
8. Sync to the cloud DB (Railway) when CLOUD_DB_URL is set

The cloud DB is what the Reconnect MCP connector (connector/) serves to Claude.
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from sqlmodel import select

from src.config import settings
from src.database.engine import get_session
from src.database.models import Connection, PipelineRun, UserProfile


@dataclass
class PipelineResult:
    """Result of a pipeline run."""

    run_id: str
    status: str  # "completed" | "failed"
    steps_completed: list[str] = field(default_factory=list)
    step_results: dict[str, Any] = field(default_factory=dict)
    error_message: Optional[str] = None
    error_step: Optional[str] = None


def run_daily_pipeline(
    linkedin_dump_path: Optional[Path] = None,
    user_name: Optional[str] = None,
    skip_enrichment: bool = False,
    skip_queue_generation: bool = False,
    enrich_budget: Optional[int] = None,
    queue_size: Optional[int] = None,
) -> dict:
    """
    Run the daily pipeline.

    Args:
        linkedin_dump_path: Optional path to LinkedIn export ZIP
        user_name: User's name for message direction detection
        skip_enrichment: Skip the RapidAPI enrichment step
        skip_queue_generation: Skip queue generation step
        enrich_budget: Max contacts to enrich (default: settings.daily_enrich_budget)
        queue_size: Max queue items to generate (default: settings.daily_queue_size)

    Returns:
        Dict with results from each step
    """
    if enrich_budget is None:
        enrich_budget = settings.daily_enrich_budget
    if queue_size is None:
        queue_size = settings.daily_queue_size

    # Create pipeline run record
    run_id = None
    with get_session() as session:
        run = PipelineRun(
            run_type="daily",
            status="running",
            input_params={
                "linkedin_dump": str(linkedin_dump_path) if linkedin_dump_path else None,
                "skip_enrichment": skip_enrichment,
                "skip_queue_generation": skip_queue_generation,
                "enrich_budget": enrich_budget,
                "queue_size": queue_size,
            },
        )
        session.add(run)
        session.flush()
        run_id = run.id

    results = {}
    steps_completed = []
    error_message = None
    error_step = None

    try:
        # Step 1: Import LinkedIn dump
        # Priority: explicit path > auto-detect from Downloads
        from src.ingestion.linkedin_dump import (
            auto_import_linkedin_dump,
            extract_linkedin_dump,
            import_linkedin_dump,
        )

        # Get user name from profile if not provided
        if not user_name:
            with get_session() as session:
                profile = session.get(UserProfile, 1)
                if profile:
                    user_name = profile.name

        import_result = None

        if linkedin_dump_path and linkedin_dump_path.exists():
            # Explicit path provided
            import_result = import_linkedin_dump(
                linkedin_dump_path,
                user_name=user_name,
                summarize_conversations=True,
            )
        else:
            # Try auto-import from default location (Downloads)
            import_result = auto_import_linkedin_dump(
                user_name=user_name,
                summarize_conversations=False,  # Skip LLM for auto-import
            )

        if import_result:
            results["import"] = {
                "batch_id": import_result.batch_id,
                "imported": import_result.connections_imported,
                "updated": import_result.connections_updated,
                "new_ids": import_result.new_connection_ids,
                "messages_processed": import_result.messages_processed,
                "conversations_summarized": import_result.conversations_summarized,
                "source": "explicit" if linkedin_dump_path else "auto",
            }
            steps_completed.append("import")

            # Step 2: Update user profile from dump (only if explicit path)
            if linkedin_dump_path:
                from src.ingestion.profile_inference import update_user_profile_from_dump

                dump = extract_linkedin_dump(linkedin_dump_path)
                update_user_profile_from_dump(dump)
                steps_completed.append("profile_update")

        # Step 3: Pre-score un-scored contacts
        from src.llm.prescoring import prescore_unscored_connections

        prescore_result = prescore_unscored_connections(use_llm=True)
        results["prescore"] = prescore_result
        steps_completed.append("prescore")

        # Step 4: Enrich the day's contacts, in planner order (unless skipped)
        if not skip_enrichment:
            from src.ingestion.rapidapi_linkedin import EnrichmentError, enrich_connection
            from src.pipeline.enrichment_planner import plan_enrichment

            plan = plan_enrichment(budget=enrich_budget)
            enrich_results = {
                "planned": len(plan), "success": 0, "not_found": 0, "failed": 0,
                "by_bucket": {}, "stopped": None,
            }
            for item in plan:
                try:
                    outcome = enrich_connection(item["id"])
                except EnrichmentError as e:
                    # Missing key, bad key or quota: stop instead of burning through the list
                    enrich_results["stopped"] = f"{e.kind}: {str(e)[:120]}"
                    break
                key = {"success": "success", "not_found": "not_found"}.get(outcome, "failed")
                enrich_results[key] += 1
                bucket = enrich_results["by_bucket"].setdefault(
                    item["bucket"], {"success": 0, "not_found": 0, "failed": 0}
                )
                bucket[key] += 1

            results["enrich"] = enrich_results
            steps_completed.append("enrich")

        # Step 5: Full-score enriched contacts that need scoring
        # Runs even when enrichment is skipped — picks up enriched-but-unscored contacts
        from src.llm.scoring import score_connection

        score_results = {"scored": 0, "failed": 0, "skipped": 0}

        with get_session() as session:
            # Find all enriched contacts that either have no score or no rubric
            unscored = session.exec(
                select(Connection)
                .where(Connection.enriched_at.isnot(None))
                .where(Connection.reconnect_score.is_(None))
            ).all()
            to_score = [(c.id, c.name) for c in unscored]

        for conn_id, conn_name in to_score:
            try:
                result = score_connection(conn_id)
                if result:
                    score_results["scored"] += 1
                else:
                    score_results["failed"] += 1
            except Exception:
                score_results["failed"] += 1

        results["score"] = score_results
        steps_completed.append("score")

        # Note: cadence re-queuing is integrated into generate_daily_queue():
        # contacts with expired cadence_due_at compete for slots alongside fresh
        # scored candidates (capped at 50%).

        # Step 6: Generate outreach queue (unless skipped)
        if not skip_queue_generation:
            from src.pipeline.queue_generator import generate_daily_queue

            queue_result = generate_daily_queue(limit=queue_size)
            results["queue"] = queue_result
            steps_completed.append("queue")

        # Step 6b: Gap-fill enrichment extracted columns
        # Fills NULL enrichment columns for contacts enriched in prior runs
        # (before Phase 12 extraction was added). Idempotent, non-fatal.
        try:
            from src.pipeline.enrichment_extractor import backfill_enrichment_fields

            gap_fill_result = backfill_enrichment_fields()
            results["enrichment_gap_fill"] = gap_fill_result
            steps_completed.append("enrichment_gap_fill")
        except Exception as gf_error:
            import logging
            logging.getLogger(__name__).warning(
                "Enrichment gap-fill failed (non-fatal): %s", gf_error
            )
            results["enrichment_gap_fill"] = {"error": str(gf_error)}

        # Step 6c: Generate profile text and embeddings for semantic search
        try:
            from src.pipeline.embeddings import generate_embeddings

            embedding_result = generate_embeddings()
            results["embeddings"] = embedding_result
            steps_completed.append("embeddings")
        except Exception as emb_error:
            import logging
            logging.getLogger(__name__).warning(
                "Embedding generation failed (non-fatal): %s", emb_error
            )
            results["embeddings"] = {"error": str(emb_error)}

        # Mark run as completed
        with get_session() as session:
            run = session.get(PipelineRun, run_id)
            if run:
                run.status = "completed"
                run.steps_completed = steps_completed
                run.step_results = results
                run.completed_at = datetime.utcnow()
                session.add(run)

        # Step 7: Compute data completeness scores
        try:
            from src.llm.data_analyzer import analyze_all_connections

            completeness_result = analyze_all_connections()
            results["data_completeness"] = completeness_result
            steps_completed.append("data_completeness")
        except Exception as dc_error:
            import logging
            logging.getLogger(__name__).warning(
                "Data completeness analysis failed (non-fatal): %s", dc_error
            )
            results["data_completeness"] = {"error": str(dc_error)}

        # Step 8: Sync to the cloud DB (Railway) when configured
        if settings.cloud_db_url:
            try:
                from src.sync.runner import run_sync

                sync_result = run_sync()
                results["sync"] = sync_result
                steps_completed.append("sync")

                # Update the pipeline run with sync step
                with get_session() as session:
                    run = session.get(PipelineRun, run_id)
                    if run:
                        run.steps_completed = steps_completed
                        run.step_results = results
                        session.add(run)
            except Exception as sync_error:
                import logging

                logging.getLogger(__name__).warning(
                    "Cloud sync failed (non-fatal): %s", sync_error
                )
                results["sync"] = {"error": str(sync_error)}

    except Exception as e:
        error_message = str(e)
        error_step = steps_completed[-1] if steps_completed else "init"

        # Mark run as failed
        with get_session() as session:
            run = session.get(PipelineRun, run_id)
            if run:
                run.status = "failed"
                run.steps_completed = steps_completed
                run.step_results = results
                run.error_message = error_message
                run.error_step = error_step
                run.completed_at = datetime.utcnow()
                session.add(run)

        results["error"] = {"message": error_message, "step": error_step}

    return results


def get_recent_pipeline_runs(limit: int = 10) -> list[PipelineRun]:
    """
    Get recent pipeline run history.

    Args:
        limit: Max runs to return

    Returns:
        List of PipelineRun records, most recent first
    """
    with get_session() as session:
        runs = session.exec(
            select(PipelineRun)
            .order_by(PipelineRun.started_at.desc())
            .limit(limit)
        ).all()

        # Detach from session
        result = []
        for run in runs:
            _ = run.id, run.status, run.step_results
            result.append(run)

        return result


def get_pipeline_stats() -> dict:
    """
    Get aggregate pipeline statistics.

    Returns:
        Dict with run counts, success rate, etc.
    """
    with get_session() as session:
        from sqlmodel import func

        total = session.exec(
            select(func.count(PipelineRun.id))
        ).one()

        completed = session.exec(
            select(func.count(PipelineRun.id))
            .where(PipelineRun.status == "completed")
        ).one()

        failed = session.exec(
            select(func.count(PipelineRun.id))
            .where(PipelineRun.status == "failed")
        ).one()

        # Get last run
        last_run = session.exec(
            select(PipelineRun)
            .order_by(PipelineRun.started_at.desc())
            .limit(1)
        ).first()

        return {
            "total_runs": total,
            "completed": completed,
            "failed": failed,
            "success_rate": (completed / total * 100) if total > 0 else 0,
            "last_run": last_run.started_at if last_run else None,
            "last_status": last_run.status if last_run else None,
        }
