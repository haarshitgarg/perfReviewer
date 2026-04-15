#!/usr/bin/env python3
"""
scrape.py — main entry point

Usage:
    python scrape.py                  # scrape all quarters
    python scrape.py --quarter Q1     # scrape a specific quarter
    python scrape.py --quarter Q1 Q3  # scrape multiple quarters

Output:
    data/<quarter>_raw.json  for each quarter scraped
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from scrapers import gitlab_scraper, jira_scraper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def load_config(path: str = "config.yaml") -> dict:
    with open(path) as f:
        cfg = yaml.safe_load(f)
    _validate_config(cfg)
    return cfg


def _validate_config(cfg: dict) -> None:
    errors = []

    if not cfg.get("user", {}).get("gitlab_username"):
        errors.append("user.gitlab_username is required")
    if not cfg.get("user", {}).get("jira_username"):
        errors.append("user.jira_username is required")

    gl = cfg.get("gitlab", {})
    if not gl.get("base_url"):
        errors.append("gitlab.base_url is required")
    if not gl.get("access_token"):
        errors.append("gitlab.access_token is required")

    jr = cfg.get("jira", {})
    if not jr.get("base_url"):
        errors.append("jira.base_url is required")
    if not jr.get("api_token"):
        errors.append("jira.api_token is required")

    if errors:
        for e in errors:
            logger.error("Config error: %s", e)
        sys.exit(1)


def _parse_window(quarter_cfg: dict) -> tuple[datetime, datetime]:
    start = datetime.fromisoformat(quarter_cfg["start"]).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(quarter_cfg["end"]).replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc
    )
    return start, end


def scrape_quarter(cfg: dict, quarter: str) -> dict:
    q_cfg = cfg["quarters"][quarter]
    start, end = _parse_window(q_cfg)

    logger.info("=" * 60)
    logger.info("Quarter %s: %s → %s", quarter, q_cfg["start"], q_cfg["end"])
    logger.info("=" * 60)

    logger.info("[GitLab] Scraping…")
    gitlab_data = gitlab_scraper.scrape(cfg, start, end)
    logger.info(
        "[GitLab] Done — %d MR(s), %d commit(s), %d branch(es)",
        len(gitlab_data["merge_requests"]),
        len(gitlab_data["commits"]),
        len(gitlab_data["branches"]),
    )

    logger.info("[Jira] Scraping…")
    jira_data = jira_scraper.scrape(cfg, start, end)
    logger.info("[Jira] Done — %d issue(s)", len(jira_data["issues"]))

    return {
        "quarter": quarter,
        "period": {"start": q_cfg["start"], "end": q_cfg["end"]},
        "gitlab": gitlab_data,
        "jira": jira_data,
    }


def save(data: dict, cfg: dict, quarter: str) -> Path:
    out_dir = Path(cfg["output"]["data_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{quarter}_raw.json"
    with open(out_path, "w") as f:
        json.dump(data, f, indent=2, default=str)
    logger.info("Saved → %s", out_path)
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Scrape GitLab + Jira for perf review data")
    parser.add_argument(
        "--quarter",
        nargs="+",
        help="Quarter(s) to scrape (e.g. Q1 Q2). Defaults to all.",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config file (default: config.yaml)",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    quarters = cfg["quarters"].keys()

    if args.quarter:
        unknown = set(args.quarter) - set(quarters)
        if unknown:
            logger.error("Unknown quarter(s): %s. Available: %s", unknown, list(quarters))
            sys.exit(1)
        quarters = args.quarter

    saved_files = []
    for q in quarters:
        try:
            data = scrape_quarter(cfg, q)
            path = save(data, cfg, q)
            saved_files.append(str(path))
        except Exception as exc:
            logger.error("Failed to scrape %s: %s", q, exc, exc_info=True)

    logger.info("")
    logger.info("Done. Files written:")
    for f in saved_files:
        logger.info("  %s", f)
    logger.info("")
    logger.info("Copy the data/ folder back to your personal PC and share the JSON files.")


if __name__ == "__main__":
    main()
