# SPDX-License-Identifier: Apache-2.0
# Licensed to the Ed-Fi Alliance under one or more agreements.
# The Ed-Fi Alliance licenses this file to you under the Apache License, Version 2.0.
# See the LICENSE and NOTICES files in the project root for more information.

"""
Workflow reliability metrics module.

Computes, over the last 30 days of GitHub Actions workflow runs: the
percentage of runs that concluded as a failure (overall and per workflow),
the median and p90 duration of successful runs per workflow, and the share
of each workflow's failures that came from Dependabot branches.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set

from edfi_repo_auditor.github_client import GitHubClient

logger: logging.Logger = logging.getLogger(__name__)

LAST_N_DAYS = 30

# Conclusions that count as a failed run.
FAILURE_CONCLUSIONS = {"failure", "timed_out", "action_required", "startup_failure"}

# Conclusions that count as a successful run.
SUCCESS_CONCLUSIONS = {"success"}

# Fewer successful runs than this and the median / p90 are not meaningful.
MIN_DURATION_SAMPLE = 5

BOT_BRANCH_PREFIX = "dependabot/"

# Dependabot runs all share one path, but each run's name describes the
# individual update ("nuget in /Application ... Update #123"), so the run
# name is not a useful label for that path.
WORKFLOW_LABELS = {"dynamic/dependabot/dependabot-updates": "Dependabot Updates"}

JOB_FAILURE_RATE_KEY = "Job Failure Rate (%)"
TOTAL_WORKFLOW_RUNS_KEY = "Total Workflow Runs (last 30 days)"


def _job_failure_rate_key(label: str) -> str:
    return f"Job Failure Rate - {label} (%)"


def _median_duration_key(label: str) -> str:
    return f"Median Duration - {label} (min)"


def _p90_duration_key(label: str) -> str:
    return f"P90 Duration - {label} (min)"


def _bot_failure_share_key(label: str) -> str:
    return f"Bot Failure Share - {label} (%)"


def _parse_datetime(value: object) -> Optional[datetime]:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _workflow_label(group_key: str, workflow_runs: List[Dict]) -> str:
    """
    Label a workflow with the name of its most recent run, so a workflow
    renamed mid-window keeps one row under its current name.
    """
    if group_key in WORKFLOW_LABELS:
        return WORKFLOW_LABELS[group_key]
    latest = max(workflow_runs, key=lambda run: run.get("created_at") or "")
    return latest.get("name") or "Unknown"


def _successful_durations_minutes(workflow_runs: List[Dict]) -> List[float]:
    """
    Durations of successful first-attempt runs. Re-runs are excluded because
    `run_started_at` is reset on each attempt while the wait between attempts
    is not part of the run's own duration.
    """
    durations: List[float] = []
    for run in workflow_runs:
        if run.get("conclusion") not in SUCCESS_CONCLUSIONS:
            continue
        if (run.get("run_attempt") or 1) != 1:
            continue
        started = _parse_datetime(run.get("run_started_at"))
        ended = _parse_datetime(run.get("updated_at"))
        if started is None or ended is None or ended < started:
            continue
        durations.append((ended - started).total_seconds() / 60)
    return sorted(durations)


def _nearest_rank(sorted_values: List[float], fraction: float) -> Optional[float]:
    if len(sorted_values) < MIN_DURATION_SAMPLE:
        return None
    return round(sorted_values[int(len(sorted_values) * fraction)], 2)


def _bot_failure_share(workflow_runs: List[Dict]) -> Optional[float]:
    failures = [
        run for run in workflow_runs if run["conclusion"] in FAILURE_CONCLUSIONS
    ]
    if not failures:
        return None
    from_bots = sum(
        1
        for run in failures
        if (run.get("head_branch") or "").startswith(BOT_BRANCH_PREFIX)
    )
    return round((from_bots / len(failures)) * 100, 2)


def audit_job_failure_rate(runs: List[Dict]) -> Dict[str, object]:
    """
    Compute the Job Failure Rate overall, and per workflow the failure rate,
    the median / p90 duration of successful runs, and the bot failure share.

    Only runs with conclusion in FAILURE_CONCLUSIONS or SUCCESS_CONCLUSIONS
    are counted; runs with conclusion "cancelled", "skipped", "neutral", or
    no conclusion (still in progress) are excluded from both the numerator
    and the denominator.

    Runs are grouped by workflow file `path` (falling back to `name` when the
    path is missing) and each group is labeled with its most recent run name.

    Args:
        runs: List of workflow run dicts, each with "name", "path",
              "conclusion", "created_at", "run_started_at", "updated_at",
              "run_attempt" and "head_branch"

    Returns:
        Dictionary with:
        - Total Workflow Runs (last 30 days): count of countable runs
        - Job Failure Rate (%): overall failure rate (float or None if no
          countable runs)
        - per workflow, in this order:
          - Job Failure Rate - <workflow> (%)
          - Median Duration - <workflow> (min): None if fewer than
            MIN_DURATION_SAMPLE successful first-attempt runs
          - P90 Duration - <workflow> (min): same rule as the median
          - Bot Failure Share - <workflow> (%): share of the failures that
            ran on a Dependabot branch, None if there were no failures
    """
    counted_runs = [
        run
        for run in runs
        if run.get("conclusion") in FAILURE_CONCLUSIONS
        or run.get("conclusion") in SUCCESS_CONCLUSIONS
    ]

    result: Dict[str, object] = {
        TOTAL_WORKFLOW_RUNS_KEY: len(counted_runs),
    }

    if not counted_runs:
        result[JOB_FAILURE_RATE_KEY] = None
        return result

    total_failures = sum(
        1 for run in counted_runs if run["conclusion"] in FAILURE_CONCLUSIONS
    )
    result[JOB_FAILURE_RATE_KEY] = round((total_failures / len(counted_runs)) * 100, 2)

    runs_by_workflow: Dict[str, List[Dict]] = {}
    for run in counted_runs:
        group_key = run.get("path") or run.get("name") or "Unknown"
        runs_by_workflow.setdefault(group_key, []).append(run)

    used_labels: Set[str] = set()
    for group_key, workflow_runs in runs_by_workflow.items():
        label = _workflow_label(group_key, workflow_runs)
        # Two workflow files can share a display name; keep their rows apart.
        if label in used_labels:
            label = f"{label} ({group_key})"
        used_labels.add(label)

        failures = sum(
            1 for run in workflow_runs if run["conclusion"] in FAILURE_CONCLUSIONS
        )
        result[_job_failure_rate_key(label)] = round(
            (failures / len(workflow_runs)) * 100, 2
        )

        durations = _successful_durations_minutes(workflow_runs)
        result[_median_duration_key(label)] = _nearest_rank(durations, 0.5)
        result[_p90_duration_key(label)] = _nearest_rank(durations, 0.9)
        result[_bot_failure_share_key(label)] = _bot_failure_share(workflow_runs)

    return result


def get_job_failure_metrics(
    client: GitHubClient, owner: str, repository: str
) -> Dict[str, object]:
    """
    Get workflow reliability metrics for a repository.

    Args:
        client: GitHubClient instance
        owner: Repository owner
        repository: Repository name

    Returns:
        Dictionary with Job Failure Rate metrics; see audit_job_failure_rate.
    """
    logger.info(f"Computing job failure rate metrics for {owner}/{repository}")

    now_utc = datetime.now(timezone.utc)
    runs = client.get_workflow_runs(owner, repository, since_days=LAST_N_DAYS)

    # get_workflow_runs already filters server-side via the `created` query
    # parameter, but that cutoff has only day-level granularity, so it can
    # return runs up to ~24h older than the true window. Re-filter here with
    # an exact timedelta comparison to enforce the precise boundary.
    recent_runs: List[Dict] = []
    for run in runs:
        created_at_str = run.get("created_at")
        if created_at_str is None:
            continue
        try:
            created_at = datetime.fromisoformat(
                str(created_at_str).replace("Z", "+00:00")
            )
        except (ValueError, AttributeError):
            continue
        if now_utc - created_at > timedelta(days=LAST_N_DAYS):
            continue
        recent_runs.append(run)

    return audit_job_failure_rate(recent_runs)
