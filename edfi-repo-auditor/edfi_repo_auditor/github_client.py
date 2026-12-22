# SPDX-License-Identifier: Apache-2.0
# Licensed to the Ed-Fi Alliance under one or more agreements.
# The Ed-Fi Alliance licenses this file to you under the Apache License, Version 2.0.
# See the LICENSE and NOTICES files in the project root for more information.

import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
from json import dumps

import base64
import pandas as pd
import requests
from requests import Response

from edfi_repo_auditor.log_helper import http_error

API_URL = "https://api.github.com"
GRAPHQL_ENDPOINT = f"{API_URL}/graphql"

# Note that this doesn't handle paging and thus will not be sufficient if there
# are more than 100 repositories.
REPOSITORIES_TEMPLATE = """
query($owner: String!) {
  organization(login: $owner) {
    id
    repositories(first: 100) {
      totalCount
      nodes {
        name
      }
    }
  }
}
""".strip()

# Note that this doesn't handle paging and thus will not be sufficient if there
# are more than 100 alerts.
REPOSITORY_INFORMATION_TEMPLATE = """
query($owner: String!, $repository: String!) {
  repository(name: $repository, owner: $owner) {
    vulnerabilityAlerts(first: 100, states: [OPEN]) {
      nodes {
        createdAt
        securityVulnerability {
          package {
            name
          }
          advisory {
            severity
          }
        }
      }
    }
    rulesets(first: 10) {
      nodes {
        bypassActors(first: 10) {
          edges {
            node {
              organizationAdmin
              actor {
                __typename
              }
            }
          }
        }
        conditions {
          refName {
            include
          }
        }
        enforcement
        name
        rules(first: 20) {
          nodes {
            type
          }
        }
        target
      }
    }
    hasWikiEnabled
    hasIssuesEnabled
    hasProjectsEnabled
    deleteBranchOnMerge
    squashMergeAllowed
    licenseInfo {
      key
    }
  }
}
""".strip()

PULL_REQUESTS_WITH_REVIEWS_TEMPLATE = """
query($owner: String!, $repo: String!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequests(
      first: 20
      states: [MERGED]
      orderBy: {field: UPDATED_AT, direction: DESC}
      after: $cursor
    ) {
      nodes {
        number
        createdAt
        closedAt
        mergedAt
        author { login }
        additions
        deletions
        changedFiles
        reviews(first: 100) {
          pageInfo { hasNextPage }
          nodes {
            author { login }
            state
            submittedAt
          }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
""".strip()

logger: logging.Logger = logging.getLogger(__name__)


class GitHubClient:
    def __init__(self, access_token: str):
        if len(access_token.strip()) == 0:
            raise ValueError("access_token cannot be blank")
        self.access_token = access_token

    def _execute_api_call(
        self, description: str, method: str, url: str, payload: str = ""
    ) -> dict:
        headers = {
            "Authorization": f"bearer {self.access_token}",
            "Content-Type": "application/json",
        }

        logger.debug(f"{description}")

        response: Response = requests.request(
            method, url, headers=headers, data=payload
        )

        if response.status_code == requests.codes.ok:
            body = response.json()

            # GitHub API will return 200 with error messages if the query is malformed.
            if "errors" in body:
                msg = f"Query for {description}."
                raise http_error(msg, response)

            return body
        elif response.status_code == requests.codes.no_content:
            # There's a failure when attempting to convert a 204 response to JSON
            return {"status_code": response.status_code}
        else:
            msg = f"Query for {description}."
            raise http_error(msg, response)

    def _execute_graphql(
        self, description: str, query: str, variables: dict | None = None
    ) -> dict:
        payload_variables = {} if variables is None else variables
        payload = dumps({"query": query, "variables": payload_variables})

        body = self._execute_api_call(
            f"Querying for {description}", "POST", f"{GRAPHQL_ENDPOINT}", payload
        )

        return body

    def get_repositories(self, owner: str) -> List[str]:
        logger.info(f"Getting all repositories for organization {owner}")
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")

        body = self._execute_graphql(
            f"repositories for {owner}",
            REPOSITORIES_TEMPLATE,
            {"owner": owner},
        )

        total_repos = body["data"]["organization"]["repositories"]["totalCount"]
        if total_repos > 100:
            logger.warning(
                f"There are over 100 repos in {owner}. Update the query to handle pagination"
            )

        df = pd.DataFrame(body["data"]["organization"]["repositories"]["nodes"])
        return df["name"].to_list()

    def get_actions(self, owner: str, repository: str) -> dict:
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        actions = self._execute_api_call(
            f"Getting actions for {owner}/{repository}",
            "GET",
            f"{API_URL}/repos/{owner}/{repository}/actions/workflows",
        )
        return actions

    def get_repository_information(self, owner: str, repository: str) -> dict:
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        body = self._execute_graphql(
            f"protection rules for {owner}/{repository}",
            REPOSITORY_INFORMATION_TEMPLATE,
            {"owner": owner, "repository": repository},
        )

        return body["data"]["repository"]

    def has_dependabot_enabled(self, owner: str, repository: str) -> bool:
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        has_dependabot = False
        try:
            dependabot = self._execute_api_call(
                f"Detecting if Dependabot is enabled for {owner}/{repository}",
                "GET",
                f"{API_URL}/repos/{owner}/{repository}/vulnerability-alerts",
            )
            has_dependabot = dependabot["status_code"] == requests.codes.no_content
        except RuntimeError as e:
            logger.warning(
                f"Failed to detect Dependabot status for {owner}/{repository}: {e}"
            )
            has_dependabot = False

        return has_dependabot

    def get_file_content(self, owner: str, repository: str, path: str) -> Optional[str]:
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")
        if len(path.strip()) == 0:
            raise ValueError("path cannot be blank")

        file_result = None
        try:
            file_result = self._execute_api_call(
                f"Getting file {path} for {owner}/{repository}",
                "GET",
                f"{API_URL}/repos/{owner}/{repository}/contents/{path}",
            )
        except RuntimeError as e:
            logger.warning(f"Failed to get file {path} for {owner}/{repository}: {e}")

        return (
            base64.b64decode(file_result["content"]).decode("UTF-8")
            if file_result
            else None
        )

    def get_pull_requests(
        self, owner: str, repository: str, state: str = "closed", per_page: int = 100
    ) -> List[dict]:
        """
        Get pull requests with full pagination.

        Args:
            owner: Repository owner
            repository: Repository name
            state: PR state filter ('open', 'closed', or 'all')
            per_page: Results per page (max 100)

        Returns:
            List of PR records with number, created_at, closed_at, merged_at,
            user, additions, deletions, changed_files
        """
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        all_prs: List[dict] = []
        page = 1

        while True:
            logger.info(f"Getting pull requests for {owner}/{repository}, page {page}")
            url = (
                f"{API_URL}/repos/{owner}/{repository}/pulls"
                f"?state={state}&per_page={per_page}&page={page}"
            )

            prs = self._execute_api_call(
                f"Getting PRs for {owner}/{repository}",
                "GET",
                url,
            )

            if not prs:
                break

            for pr in prs:
                pr_record = {
                    "number": pr["number"],
                    "created_at": pr.get("created_at"),
                    "closed_at": pr.get("closed_at"),
                    "merged_at": pr.get("merged_at"),
                    "user": pr.get("user", {}).get("login"),
                    "additions": pr.get("additions"),
                    "deletions": pr.get("deletions"),
                    "changed_files": pr.get("changed_files"),
                }
                all_prs.append(pr_record)

            if len(prs) < per_page:
                break

            page += 1

        return all_prs

    def get_pull_request_detail(
        self, owner: str, repository: str, pr_number: int
    ) -> dict:
        """
        Get detailed information for a specific pull request.

        Args:
            owner: Repository owner
            repository: Repository name
            pr_number: Pull request number

        Returns:
            PR record with detailed fields including additions, deletions, changed_files
        """
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        url = f"{API_URL}/repos/{owner}/{repository}/pulls/{pr_number}"
        pr = self._execute_api_call(
            f"Getting PR #{pr_number} details for {owner}/{repository}",
            "GET",
            url,
        )

        return {
            "number": pr["number"],
            "created_at": pr.get("created_at"),
            "closed_at": pr.get("closed_at"),
            "merged_at": pr.get("merged_at"),
            "user": pr.get("user", {}).get("login"),
            "additions": pr.get("additions"),
            "deletions": pr.get("deletions"),
            "changed_files": pr.get("changed_files"),
        }

    def get_pull_request_reviews(
        self, owner: str, repository: str, pr_number: int, per_page: int = 100
    ) -> List[dict]:
        """
        Get reviews for a specific pull request with full pagination.

        Args:
            owner: Repository owner
            repository: Repository name
            pr_number: Pull request number
            per_page: Results per page (max 100)

        Returns:
            List of review records with user, state, submitted_at
        """
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        all_reviews: List[dict] = []
        page = 1

        while True:
            logger.info(
                f"Getting reviews for PR #{pr_number} in {owner}/{repository}, page {page}"
            )
            url = (
                f"{API_URL}/repos/{owner}/{repository}/pulls/{pr_number}/reviews"
                f"?per_page={per_page}&page={page}"
            )

            page_reviews = self._execute_api_call(
                f"Getting reviews for PR #{pr_number} in {owner}/{repository}",
                "GET",
                url,
            )

            if not page_reviews:
                break

            for review in page_reviews:
                all_reviews.append(
                    {
                        "user": review.get("user", {}).get("login"),
                        "state": review.get("state"),
                        "submitted_at": review.get("submitted_at"),
                    }
                )

            if len(page_reviews) < per_page:
                break

            page += 1

        return all_reviews

    def get_workflow_runs(
        self, owner: str, repository: str, since_days: int = 30, per_page: int = 100
    ) -> List[dict]:
        """
        Get GitHub Actions workflow runs created within the last `since_days`
        days, with full pagination.

        Args:
            owner: Repository owner
            repository: Repository name
            since_days: How many days back to fetch runs for. The `created`
                        query parameter filters server-side so pagination
                        naturally stops once older runs are reached.
            per_page: Results per page (max 100)

        Returns:
            List of run records with name, conclusion, created_at, path,
            run_started_at, updated_at, run_attempt, head_branch
        """
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")

        cutoff = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime(
            "%Y-%m-%d"
        )

        runs, total_count = self._fetch_workflow_run_pages(
            owner, repository, f">={cutoff}", per_page
        )

        # The actions/runs endpoint caps combined pagination (page * per_page)
        # at 1000 results and silently stops returning runs beyond that, even
        # though `total_count` reports the true (larger) total. When that
        # happens, the single windowed query above has silently dropped the
        # oldest runs in the window, so re-fetch one calendar day at a time
        # instead -- each day's result set stays comfortably under the cap.
        if total_count is not None and total_count > 1000:
            logger.warning(
                f"{owner}/{repository} has {total_count} workflow runs in the "
                f"last {since_days} days, which exceeds the GitHub API's "
                "pagination limit; re-fetching one day at a time"
            )
            today = datetime.now(timezone.utc).date()
            runs = []
            for days_ago in range(since_days, -1, -1):
                day = (today - timedelta(days=days_ago)).strftime("%Y-%m-%d")
                day_runs, _ = self._fetch_workflow_run_pages(
                    owner, repository, day, per_page
                )
                runs.extend(day_runs)

        return runs

    def _fetch_workflow_run_pages(
        self, owner: str, repository: str, created_filter: str, per_page: int
    ) -> Tuple[List[dict], Optional[int]]:
        """
        Fetch all pages of workflow runs matching a `created` query filter.

        Returns a tuple of (runs, total_count), where total_count is the
        value reported on the first page (or None if the API omitted it).
        """
        all_runs: List[dict] = []
        total_count: Optional[int] = None
        page = 1

        while True:
            logger.info(f"Getting workflow runs for {owner}/{repository}, page {page}")
            url = (
                f"{API_URL}/repos/{owner}/{repository}/actions/runs"
                f"?created={created_filter}&per_page={per_page}&page={page}"
            )

            body = self._execute_api_call(
                f"Getting workflow runs for {owner}/{repository}",
                "GET",
                url,
            )

            if page == 1:
                total_count = body.get("total_count")

            runs = body.get("workflow_runs", [])
            if not runs:
                break

            for run in runs:
                all_runs.append(
                    {
                        "name": run.get("name"),
                        "conclusion": run.get("conclusion"),
                        "created_at": run.get("created_at"),
                        "path": run.get("path"),
                        "run_started_at": run.get("run_started_at"),
                        "updated_at": run.get("updated_at"),
                        "run_attempt": run.get("run_attempt"),
                        "head_branch": run.get("head_branch"),
                    }
                )

            if len(runs) < per_page:
                break

            page += 1

        return all_runs, total_count

    def get_merged_prs_with_reviews(
        self, owner: str, repository: str, since_days: int = 30
    ) -> List[dict]:
        """
        Fetch merged PRs and their reviews in a single paginated GraphQL query,
        replacing the N+1 REST call pattern.

        Args:
            owner: Repository owner
            repository: Repository name
            since_days: Used to compute a merge-date cutoff for early
                        pagination exit (since_days * 3). Caller is responsible
                        for filtering results to the desired window.

        Returns:
            List of PR dicts with standard PR fields plus an embedded "reviews"
            list. Each review has "user", "state", and "submitted_at" keys.
        """
        if len(owner.strip()) == 0:
            raise ValueError("owner cannot be blank")
        if len(repository.strip()) == 0:
            raise ValueError("repository cannot be blank")

        page_cutoff_days = since_days * 3
        now_utc = datetime.now(timezone.utc)

        all_prs: List[dict] = []
        cursor: Optional[str] = None

        while True:
            variables: dict = {"owner": owner, "repo": repository, "cursor": cursor}
            body = self._execute_graphql(
                f"PRs with reviews for {owner}/{repository}",
                PULL_REQUESTS_WITH_REVIEWS_TEMPLATE,
                variables,
            )

            pull_requests = body["data"]["repository"]["pullRequests"]
            nodes = pull_requests["nodes"]

            if not nodes:
                break

            for node in nodes:
                review_data = node.get("reviews") or {}
                if review_data.get("pageInfo", {}).get("hasNextPage"):
                    logger.warning(
                        f"PR #{node['number']} has >100 reviews; only first 100 fetched"
                    )
                reviews = [
                    {
                        "user": (r.get("author") or {}).get("login"),
                        "state": r.get("state"),
                        "submitted_at": r.get("submittedAt"),
                    }
                    for r in review_data.get("nodes", [])
                ]
                all_prs.append(
                    {
                        "number": node["number"],
                        "created_at": node.get("createdAt"),
                        "closed_at": node.get("closedAt"),
                        "merged_at": node.get("mergedAt"),
                        "user": (node.get("author") or {}).get("login"),
                        "additions": node.get("additions"),
                        "deletions": node.get("deletions"),
                        "changed_files": node.get("changedFiles"),
                        "reviews": reviews,
                    }
                )

            page_info = pull_requests["pageInfo"]
            if not page_info["hasNextPage"]:
                break

            # Early exit: stop paginating once the most recently merged PR on
            # this page was merged far enough back that subsequent pages
            # (ordered by UPDATED_AT DESC) cannot fall within the window.
            oldest_merged_str = min(
                (n["mergedAt"] for n in nodes if n.get("mergedAt")),
                default=None,
            )
            if oldest_merged_str:
                try:
                    oldest_dt = datetime.fromisoformat(oldest_merged_str)
                    if (now_utc - oldest_dt).days > page_cutoff_days:
                        break
                except (ValueError, AttributeError):
                    pass

            cursor = page_info["endCursor"]

        return all_prs
