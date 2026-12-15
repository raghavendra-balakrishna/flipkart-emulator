"""Human baseline: time a session you do by hand and log it to runs/runs.csv (PLAN 6).

    uv run agents/human_run.py T1
Press Enter to start, do the task on the device, press Enter again when you reach the stop point.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Adb, append_run, load_config, load_tasks, new_run_id, utc_now  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("task", help="T1, T2, T3 or T4")
    ap.add_argument("--device")
    ap.add_argument("--condition")
    ap.add_argument("--config")
    args = ap.parse_args()

    cfg = load_config(args.config)
    dev = cfg.get("device", {})
    adb = Adb(args.device or dev.get("serial", ""), dev.get("avd_name", ""))
    task = load_tasks().get(args.task, {})
    print(f"Task {args.task}: {task.get('goal', '(free)').strip()}\nStops at: {task.get('stops_at', '?')}")
    input("Press Enter to START...")
    row = {"run_id": new_run_id("human", args.task), "condition": args.condition or cfg.get("runs", {}).get("condition", ""),
           "task_id": args.task, "start_utc": utc_now(), **adb.device_info(dev.get("flipkart_package", "com.flipkart.android")),
           "agent": "human", "llm_model": "", "reasoning_effort": ""}
    input("Press Enter when you reach the stop point...")
    row["end_utc"] = utc_now()
    row["outcome"] = input("Outcome [completed]: ").strip() or "completed"
    row["notes"] = input("Notes (optional): ").strip()
    print(f"Logged to {append_run(cfg, row)}")


if __name__ == "__main__":
    main()
