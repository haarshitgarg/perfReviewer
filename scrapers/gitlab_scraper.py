"""
GitLab scraper — collects MRs authored by the user, their commits, and
branch activity across configured projects/groups within a date window.
"""

import logging
from datetime import datetime, timezone
from typing import Any

import gitlab
from gitlab.v4.cli import GitlabCLI  # noqa — ensures version compat

logger = logging.getLogger(__name__)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    # GitLab returns ISO-8601 strings like "2025-06-01T12:34:56.000Z"
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _in_window(dt: datetime | None, start: datetime, end: datetime) -> bool:
    if dt is None:
        return False
    return start <= dt <= end


def _resolve_projects(gl: gitlab.Gitlab, cfg: dict) -> list:
    """Return a flat list of gitlab Project objects based on config."""
    found: dict[int, Any] = {}

    explicit = [p for p in cfg.get("projects", []) if p]
    for path in explicit:
        try:
            proj = gl.projects.get(path)
            found[proj.id] = proj
            logger.info("  + project (explicit): %s", proj.path_with_namespace)
        except Exception as exc:
            logger.warning("Could not fetch project '%s': %s", path, exc)

    groups = [g for g in cfg.get("groups", []) if g]
    for group_path in groups:
        try:
            grp = gl.groups.get(group_path)
            for proj in grp.projects.list(include_subgroups=True, all=True):
                if proj.id not in found:
                    # Re-fetch as a full Project object
                    full = gl.projects.get(proj.id)
                    found[proj.id] = full
                    logger.info("  + project (group): %s", full.path_with_namespace)
        except Exception as exc:
            logger.warning("Could not fetch group '%s': %s", group_path, exc)

    # If neither explicit projects nor groups provided, fall back to all accessible
    if not found:
        logger.info("No projects/groups configured — fetching all accessible projects")
        for proj in gl.projects.list(membership=True, all=True):
            found[proj.id] = proj

    return list(found.values())


def scrape(cfg: dict, start: datetime, end: datetime) -> dict:
    """
    Scrape GitLab for a given date window.

    Returns a dict with keys:
      - merge_requests: list of MR dicts (authored by user)
      - commits: list of commit dicts (authored by user)
      - branches: list of branch dicts (created/updated by user in window)
    """
    gl_cfg = cfg["gitlab"]
    username: str = cfg["user"]["gitlab_username"]
    author_email: str = cfg["user"]["email"]

    gl = gitlab.Gitlab(
        url=gl_cfg["base_url"],
        private_token=gl_cfg["access_token"],
    )
    gl.auth()
    logger.info("Authenticated to GitLab as: %s", gl.users.get_by_username(username)[0].name
                if username else "unknown")

    # Ensure datetimes are tz-aware UTC for comparison
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)

    projects = _resolve_projects(gl, gl_cfg)
    logger.info("Scanning %d project(s)…", len(projects))

    all_mrs: list[dict] = []
    all_commits: list[dict] = []
    all_branches: list[dict] = []

    for proj in projects:
        proj_name = proj.path_with_namespace
        logger.info("Processing: %s", proj_name)

        # ── Merge Requests ──────────────────────────────────────────────────
        try:
            mrs = proj.mergerequests.list(
                author_username=username,
                created_after=start.isoformat(),
                created_before=end.isoformat(),
                all=True,
            )
            for mr in mrs:
                # Fetch full MR to get description, notes, etc.
                full_mr = proj.mergerequests.get(mr.iid)

                # Comments / notes on this MR
                notes = []
                try:
                    for note in full_mr.notes.list(all=True):
                        if not note.system:  # skip system events
                            notes.append({
                                "author": note.author.get("username"),
                                "body": note.body,
                                "created_at": note.created_at,
                            })
                except Exception as exc:
                    logger.warning("  Could not fetch notes for MR !%s: %s", mr.iid, exc)

                all_mrs.append({
                    "project": proj_name,
                    "iid": mr.iid,
                    "title": mr.title,
                    "description": getattr(full_mr, "description", ""),
                    "state": mr.state,
                    "source_branch": mr.source_branch,
                    "target_branch": mr.target_branch,
                    "created_at": mr.created_at,
                    "merged_at": getattr(mr, "merged_at", None),
                    "web_url": mr.web_url,
                    "labels": mr.labels,
                    "notes": notes,
                })
                logger.debug("  MR !%s: %s", mr.iid, mr.title)
        except Exception as exc:
            logger.warning("  Could not fetch MRs for %s: %s", proj_name, exc)

        # ── Commits ─────────────────────────────────────────────────────────
        try:
            commits = proj.commits.list(
                author=author_email or username,
                since=start.isoformat(),
                until=end.isoformat(),
                all=True,
            )
            for c in commits:
                all_commits.append({
                    "project": proj_name,
                    "sha": c.id,
                    "short_sha": c.short_id,
                    "title": c.title,
                    "message": c.message,
                    "authored_date": c.authored_date,
                    "author_name": c.author_name,
                    "author_email": c.author_email,
                    "web_url": c.web_url,
                })
            logger.debug("  %d commit(s)", len(commits))
        except Exception as exc:
            logger.warning("  Could not fetch commits for %s: %s", proj_name, exc)

        # ── Branches authored/touched by the user ───────────────────────────
        # GitLab doesn't let us filter branches by author directly, so we
        # check each branch's latest commit author within the window.
        try:
            branches = proj.branches.list(all=True)
            for branch in branches:
                last_commit = branch.commit or {}
                authored_date = _parse_dt(last_commit.get("authored_date"))
                author_name = last_commit.get("author_name", "")
                author_email_bc = last_commit.get("author_email", "")

                name_match = cfg["user"]["name"].lower() in author_name.lower() if cfg["user"]["name"] else False
                email_match = author_email and author_email.lower() == author_email_bc.lower()

                if (name_match or email_match) and authored_date and _in_window(authored_date, start, end):
                    all_branches.append({
                        "project": proj_name,
                        "name": branch.name,
                        "last_commit_sha": last_commit.get("id"),
                        "last_commit_title": last_commit.get("title"),
                        "last_commit_date": last_commit.get("authored_date"),
                        "web_url": f"{gl_cfg['base_url']}/{proj_name}/-/tree/{branch.name}",
                    })
            logger.debug("  %d user branch(es) in window", sum(
                1 for b in all_branches if b["project"] == proj_name))
        except Exception as exc:
            logger.warning("  Could not fetch branches for %s: %s", proj_name, exc)

    return {
        "merge_requests": all_mrs,
        "commits": all_commits,
        "branches": all_branches,
    }
