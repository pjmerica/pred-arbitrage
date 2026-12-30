#!/usr/bin/env python3
"""Keep the board re-priced about every hour, around the clock (owner, 2026-12-30).

GitHub's cron is best-effort: reprice.yml's hourly schedule really ran ~4 times a day.
keeper.yml runs this script in one long job (the pattern deal-scout has used since 2026-12-22):

  - every CHECK_EVERY_S it looks at the runs of reprice.yml and refresh.yml, and dispatches
    reprice.yml once the newest started TARGET_GAP_MIN ago, unless one is queued or running.
    The clock counts runs, not successes, so a failing re-price is retried hourly;
  - after RUN_FOR_MIN, before GitHub's 6-hour job limit, it dispatches its own successor;
  - keeper.yml's cron is only a backstop: a keeper gives way to an older one still running.

The full refresh stays on its own cron; reprice.yml's watchdog dispatches it when the last
full scrape is >14 h old, and that check now runs hourly too.

Free on a public repo, but it holds 1 of the account's 20 concurrent job slots.
Stop it: `gh workflow disable keeper.yml`, then cancel the running keeper run.

    py tools/keeper.py --once --dry-run      # one check, start nothing
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

TARGET_GAP_MIN = float(os.environ.get("TARGET_GAP_MIN", "57"))
CHECK_EVERY_S = int(os.environ.get("CHECK_EVERY_S", "180"))
RUN_FOR_MIN = float(os.environ.get("RUN_FOR_MIN", "345"))
YIELD_AFTER_MIN = 3     # an older keeper counts once it has run this long
PENDING = {"queued", "in_progress", "waiting", "pending", "requested"}
PRICING = ("reprice.yml", "refresh.yml")     # both publish fresh prices


def log(msg, summary=False):
    line = f"{datetime.now(timezone.utc):%H:%M:%S} UTC  {msg}"
    print(line, flush=True)
    if summary and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"- {line}\n")


def _ts(s):
    if not s or s.startswith("0001"):
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def decide(runs, now):
    """(start a re-price?, why). `runs`: recent reprice.yml + refresh.yml runs, any order."""
    busy = [r for r in runs if r.get("status") in PENDING]
    if busy:
        # Never queue behind another run: the shared concurrency group keeps one
        # pending run and cancels the one before it, which could be a full refresh.
        return False, f"run {busy[0].get('databaseId')} is {busy[0]['status']}"
    started = [t for t in (_ts(r.get("startedAt")) or _ts(r.get("createdAt")) for r in runs) if t]
    if not started:
        return True, "no earlier run found"
    gap = (now - max(started)).total_seconds() / 60
    return gap >= TARGET_GAP_MIN, f"last pricing run started {gap:.0f} min ago"


def older_keeper(me, parent, keepers, now):
    """Id of an older running keeper this one should give way to, or None."""
    for k in keepers:
        kid = k.get("databaseId")
        if not kid or kid == parent or kid >= me or k.get("status") != "in_progress":
            continue
        t = _ts(k.get("startedAt")) or _ts(k.get("createdAt"))
        if t and (now - t).total_seconds() >= YIELD_AFTER_MIN * 60:
            return kid
    return None


def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=90)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


def list_runs(repo, workflow):
    return json.loads(gh("run", "list", "--repo", repo, "--workflow", workflow, "--limit", "10",
                         "--json", "databaseId,status,startedAt,createdAt") or "[]")


def reenable_inactive(repo):
    """GitHub switches off a public repo's crons after 60 days without activity. Turn those
    back on; a workflow the owner disabled ("disabled_manually") stays off."""
    for w in json.loads(gh("api", f"repos/{repo}/actions/workflows", "--jq", ".workflows") or "[]"):
        if w.get("state") == "disabled_inactivity":
            gh("workflow", "enable", str(w["id"]), "--repo", repo)
            log(f"re-enabled {w.get('name')} (off for inactivity)", summary=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="one check, no loop, no hand-off")
    ap.add_argument("--dry-run", action="store_true", help="start nothing (implies --once)")
    a = ap.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY", "pjmerica/pred-arbitrage")
    me = int(os.environ.get("GITHUB_RUN_ID") or 0)
    parent = int(os.environ.get("PARENT") or 0)
    began = time.monotonic()
    log(f"keeper {me} (parent {parent or 'none'})", summary=True)
    if not a.dry_run:
        try:
            reenable_inactive(repo)
        except Exception as ex:
            log(f"could not check the workflows' state: {ex}")
    while True:
        try:
            now = datetime.now(timezone.utc)
            if me:
                other = older_keeper(me, parent, list_runs(repo, "keeper.yml"), now)
                if other:
                    log(f"keeper {other} is already running: this one stops", summary=True)
                    return 0
            start, why = decide([r for w in PRICING for r in list_runs(repo, w)], now)
            if start and not a.dry_run:
                gh("workflow", "run", "reprice.yml", "--repo", repo, "--ref", "master")
                log(f"{why}: started a re-price", summary=True)
            else:
                log(f"{why}: {'would start a re-price' if start else 'nothing to do'}")
        except Exception as ex:      # a hiccup must never end the chain
            log(f"check failed, trying again next time: {ex}")
        if a.once or a.dry_run:
            return 0
        if time.monotonic() - began + CHECK_EVERY_S > RUN_FOR_MIN * 60:
            break
        time.sleep(CHECK_EVERY_S)
    for _ in range(5):
        try:
            gh("workflow", "run", "keeper.yml", "--repo", repo, "--ref", "master", "-f", f"parent={me}")
            log("handed off to the next keeper", summary=True)
            return 0
        except Exception as ex:
            log(f"hand-off failed, retrying: {ex}")
            time.sleep(30)
    log("hand-off failed 5 times: the cron backstop restarts the chain", summary=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
