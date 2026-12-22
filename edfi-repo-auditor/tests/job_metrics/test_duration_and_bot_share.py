# SPDX-License-Identifier: Apache-2.0
# Licensed to the Ed-Fi Alliance under one or more agreements.
# The Ed-Fi Alliance licenses this file to you under the Apache License, Version 2.0.
# See the LICENSE and NOTICES files in the project root for more information.

from typing import Dict, List, Optional

from edfi_repo_auditor.job_metrics import audit_job_failure_rate

PATH = ".github/workflows/ci.yml"
MEDIAN_KEY = "Median Duration - CI (min)"
P90_KEY = "P90 Duration - CI (min)"
BOT_SHARE_KEY = "Bot Failure Share - CI (%)"


def _run(
    conclusion: str = "success",
    minutes: int = 1,
    attempt: Optional[int] = 1,
    branch: Optional[str] = "main",
) -> Dict:
    return {
        "name": "CI",
        "path": PATH,
        "conclusion": conclusion,
        "created_at": "2024-01-01T10:00:00Z",
        "run_started_at": "2024-01-01T10:00:00Z",
        "updated_at": f"2024-01-01T{10 + minutes // 60:02d}:{minutes % 60:02d}:00Z",
        "run_attempt": attempt,
        "head_branch": branch,
    }


def describe_duration_metrics() -> None:
    def describe_given_fewer_than_five_successful_runs() -> None:
        def it_reports_none() -> None:
            runs: List[Dict] = [_run(minutes=m) for m in (1, 2, 3, 4)]

            result = audit_job_failure_rate(runs)

            assert result[MEDIAN_KEY] is None
            assert result[P90_KEY] is None

    def describe_given_five_successful_runs() -> None:
        def it_uses_the_nearest_rank_below() -> None:
            runs: List[Dict] = [_run(minutes=m) for m in (5, 1, 4, 2, 3)]

            result = audit_job_failure_rate(runs)

            # sorted [1, 2, 3, 4, 5]: index floor(5 * 0.5) = 2, floor(5 * 0.9) = 4
            assert result[MEDIAN_KEY] == 3.0
            assert result[P90_KEY] == 5.0

    def describe_given_ten_successful_runs() -> None:
        def it_uses_the_nearest_rank_below() -> None:
            runs: List[Dict] = [_run(minutes=m) for m in range(1, 11)]

            result = audit_job_failure_rate(runs)

            # sorted [1..10]: index 5 -> 6 minutes, index 9 -> 10 minutes
            assert result[MEDIAN_KEY] == 6.0
            assert result[P90_KEY] == 10.0

    def describe_given_failed_runs_and_re_runs() -> None:
        def it_counts_only_successful_first_attempts() -> None:
            runs: List[Dict] = [_run(minutes=m) for m in (1, 2, 3, 4, 5)]
            runs.append(_run(conclusion="failure", minutes=50))
            runs.append(_run(minutes=60, attempt=2))

            result = audit_job_failure_rate(runs)

            assert result[MEDIAN_KEY] == 3.0
            assert result[P90_KEY] == 5.0

    def describe_given_a_run_without_an_attempt_number() -> None:
        def it_treats_it_as_a_first_attempt() -> None:
            runs: List[Dict] = [_run(minutes=m, attempt=None) for m in (1, 2, 3, 4, 5)]

            result = audit_job_failure_rate(runs)

            assert result[MEDIAN_KEY] == 3.0

    def describe_given_unusable_timestamps() -> None:
        def it_skips_those_runs() -> None:
            runs: List[Dict] = [_run(minutes=m) for m in (1, 2, 3, 4)]
            missing = _run(minutes=9)
            missing["run_started_at"] = None
            malformed = _run(minutes=9)
            malformed["updated_at"] = "not-a-date"
            backwards = _run(minutes=9)
            backwards["run_started_at"] = "2024-01-01T11:00:00Z"
            runs.extend([missing, malformed, backwards])

            result = audit_job_failure_rate(runs)

            # Only four usable runs remain, below the minimum sample size.
            assert result[MEDIAN_KEY] is None


def describe_bot_failure_share() -> None:
    def describe_given_no_failures() -> None:
        def it_reports_none() -> None:
            result = audit_job_failure_rate([_run(), _run()])

            assert result[BOT_SHARE_KEY] is None

    def describe_given_failures_from_bot_and_human_branches() -> None:
        def it_reports_the_share_from_dependabot_branches() -> None:
            runs: List[Dict] = [
                _run(conclusion="failure", branch="dependabot/nuget/Foo-1.2.3"),
                _run(conclusion="timed_out", branch="dependabot/docker/bar-2"),
                _run(conclusion="failure", branch="feature/x"),
                _run(conclusion="success", branch="dependabot/nuget/Baz-1.0.0"),
            ]

            result = audit_job_failure_rate(runs)

            assert result[BOT_SHARE_KEY] == 66.67

    def describe_given_a_failure_without_a_branch() -> None:
        def it_counts_it_as_not_from_a_bot() -> None:
            runs: List[Dict] = [
                _run(conclusion="failure", branch=None),
                _run(conclusion="failure", branch="dependabot/nuget/Foo-1.2.3"),
            ]

            result = audit_job_failure_rate(runs)

            assert result[BOT_SHARE_KEY] == 50.0
