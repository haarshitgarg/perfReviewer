"""
Jira scraper — collects tickets assigned to or created by the user,
plus all comments on those tickets, within a date window.
"""

import logging
from datetime import datetime, timezone

from jira import JIRA

logger = logging.getLogger(__name__)

# Fields to request from Jira (keeps response size reasonable)
_FIELDS = (
    "summary,description,status,priority,issuetype,"
    "assignee,reporter,creator,"
    "created,updated,resolutiondate,"
    "labels,components,fixVersions,"
    "parent,subtasks,comment"
)


def _build_jql(cfg: dict, start: datetime, end: datetime) -> str:
    """Build the JQL query for fetching the user's tickets in the window."""
    jira_cfg = cfg["jira"]
    username = cfg["user"]["jira_username"]
    projects = [p for p in jira_cfg.get("projects", []) if p]

    start_str = start.strftime("%Y-%m-%d")
    end_str = end.strftime("%Y-%m-%d")

    clauses = []

    # Project filter
    if projects:
        proj_list = ", ".join(f'"{p}"' for p in projects)
        clauses.append(f"project in ({proj_list})")

    # User filter — tickets assigned to OR reported by the user
    if username:
        clauses.append(
            f'(assignee = "{username}" OR reporter = "{username}")'
        )

    # Date window — ticket was updated within the quarter
    clauses.append(f"updated >= {start_str} AND updated <= {end_str}")

    # Status filter
    statuses = jira_cfg.get("include_statuses", [])
    if statuses:
        status_list = ", ".join(f'"{s}"' for s in statuses)
        clauses.append(f"status in ({status_list})")

    jql = " AND ".join(clauses)

    extra = jira_cfg.get("extra_jql", "").strip()
    if extra:
        jql = f"({jql}) {extra}"

    logger.debug("JQL: %s", jql)
    return jql


def scrape(cfg: dict, start: datetime, end: datetime) -> dict:
    """
    Scrape Jira for a given date window.

    Returns a dict with key:
      - issues: list of issue dicts (with nested comments)
    """
    jira_cfg = cfg["jira"]
    base_url: str = jira_cfg["base_url"]
    token: str = jira_cfg["api_token"]
    auth_type: str = jira_cfg.get("auth_type", "token")
    username: str = cfg["user"]["jira_username"]

    # ── Connect ──────────────────────────────────────────────────────────────
    if auth_type == "pat":
        # Self-hosted / Data Center — Bearer token
        jira = JIRA(server=base_url, token_auth=token)
    else:
        # Jira Cloud — Basic auth with email + API token
        jira = JIRA(server=base_url, basic_auth=(username, token))

    logger.info("Connected to Jira: %s", base_url)

    jql = _build_jql(cfg, start, end)

    # ── Paginate through all matching issues ─────────────────────────────────
    page_size = 50
    start_at = 0
    all_issues: list[dict] = []

    while True:
        batch = jira.search_issues(
            jql,
            startAt=start_at,
            maxResults=page_size,
            fields=_FIELDS,
            expand="renderedFields",
        )
        if not batch:
            break

        for issue in batch:
            fields = issue.fields

            # ── Comments ────────────────────────────────────────────────────
            comments = []
            try:
                for c in fields.comment.comments:
                    comments.append({
                        "id": c.id,
                        "author": getattr(c.author, "displayName", str(c.author)),
                        "author_email": getattr(c.author, "emailAddress", ""),
                        "body": c.body,
                        "created": c.created,
                        "updated": c.updated,
                    })
            except Exception as exc:
                logger.warning("  Could not parse comments for %s: %s", issue.key, exc)

            # ── Linked issues (parent / subtasks) ───────────────────────────
            parent = None
            if hasattr(fields, "parent") and fields.parent:
                parent = {
                    "key": fields.parent.key,
                    "summary": fields.parent.fields.summary,
                }

            subtasks = []
            if hasattr(fields, "subtasks") and fields.subtasks:
                subtasks = [
                    {"key": s.key, "summary": s.fields.summary}
                    for s in fields.subtasks
                ]

            all_issues.append({
                "key": issue.key,
                "summary": fields.summary,
                "description": fields.description or "",
                "status": fields.status.name,
                "priority": fields.priority.name if fields.priority else None,
                "issue_type": fields.issuetype.name,
                "assignee": getattr(fields.assignee, "displayName", None),
                "reporter": getattr(fields.reporter, "displayName", None),
                "created": fields.created,
                "updated": fields.updated,
                "resolved": fields.resolutiondate,
                "labels": fields.labels,
                "components": [c.name for c in fields.components],
                "fix_versions": [v.name for v in fields.fixVersions],
                "parent": parent,
                "subtasks": subtasks,
                "comments": comments,
                "url": f"{base_url}/browse/{issue.key}",
            })
            logger.debug("  %s: %s", issue.key, fields.summary)

        logger.info("  Fetched %d/%d issues…", start_at + len(batch), batch.total)

        start_at += page_size
        if start_at >= batch.total:
            break

    return {"issues": all_issues}
