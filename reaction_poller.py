#!/usr/bin/env python3
"""Reaction poller — sends queued job-outreach emails when you react ✅ in Slack.
  python3 reaction_poller.py [--daemon] [--tag hiring]
"""
import logging
import sys
import time
from pathlib import Path

import yaml

import slack_approve

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
logger = logging.getLogger(__name__)
SCRIPT_DIR = Path(__file__).parent


def main():
    cfg = yaml.safe_load(open(SCRIPT_DIR / "profile.yaml"))
    scfg = cfg.get("slack_bot", {})
    ecfg = cfg.get("email", {})
    resume = cfg.get("resume_path", "")
    if not scfg.get("enabled"):
        print("slack_bot.enabled is false — enable it after Slack setup."); return
    daemon = "--daemon" in sys.argv
    while True:
        try:
            sent = slack_approve.poll_once(scfg, ecfg, resume)
            if sent:
                logger.info("Sent via ✅: %s", sent)
        except Exception as e:
            logger.error("poll error: %s", e)
        if not daemon:
            break
        time.sleep(int(scfg.get("poll_interval", 60)))


if __name__ == "__main__":
    main()
