"""Agent A: Mobilerun (Accessibility-service agent) with GPT-5.6 Luna (PLAN 3.1).

Wraps `mobilerun agent run` (mobilerun 1.0 + mobilerun-agents add-on) so every session is
timed and written to runs/runs.csv. Model and effort come from config/agents.yaml.

    uv run agents/mobilerun_runner.py smoke
    uv run agents/mobilerun_runner.py T1
    uv run agents/mobilerun_runner.py T1 --debug          # verbose: shows model calls and selector choices
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ALLOWED_MODEL, ROOT, Adb, append_run, load_config, new_run_id,  # noqa: E402
                    require_api_key, resolve_goal, runs_dir, utc_now)

AGENT_NAME = "mobilerun"
OTHER_MODELS = re.compile(r"gemini[\w.-]*|gpt-4o[\w.-]*|gpt-5-mini|gpt-6[\w.-]*|claude-[\w.-]+|grok[\w.-]*", re.I)


def mobilerun_exe() -> str:
    exe = shutil.which("mobilerun")
    if not exe:
        sys.exit("mobilerun not found. Run: uv tool install --python 3.12 mobilerun --with mobilerun-agents")
    return exe


def check_agent_config(path: Path, want_effort: str) -> str:
    """Refuse to run unless every profile in agents.yaml is Luna. Returns the profile's effort."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profiles = data.get("profiles") or {}
    bad = {n: p.get("model") for n, p in profiles.items() if p.get("model") != ALLOWED_MODEL}
    if not profiles or bad or not data.get("default_setup"):
        sys.exit(f"{path}: every profile must use {ALLOWED_MODEL} and default_setup must be set. Found {bad or profiles}")
    efforts = {p.get("reasoning") for p in profiles.values()}
    effort = efforts.pop() if len(efforts) == 1 else ""
    if effort != want_effort:
        print(f"WARNING: agents.yaml reasoning={effort!r} but agent.toml reasoning_effort={want_effort!r}. "
              "PLAN: keep them the same for both agents.")
    return effort or "mixed"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("task", help="Task id from config/tasks.yaml (T1, T2, T3, smoke) or free text")
    ap.add_argument("--config", help="Path to agent.toml (default config/agent.toml)")
    ap.add_argument("--device", help="ADB serial (overrides config)")
    ap.add_argument("--condition", help="emulator | phone (overrides config)")
    ap.add_argument("--steps", type=int, help="Step limit (cannot exceed config max_steps)")
    ap.add_argument("--debug", action="store_true", help="Run `mobilerun --debug` (verbose log)")
    ap.add_argument("--notes", default="")
    args = ap.parse_args()

    cfg = load_config(args.config)
    oa, dev, ag, mr = cfg["openai"], cfg.get("device", {}), cfg.get("agent", {}), cfg.get("mobilerun", {})
    key = require_api_key(cfg)
    max_steps = min(args.steps or ag.get("max_steps", 30), ag.get("max_steps", 30))
    task_id, goal = resolve_goal(args.task)
    agent_cfg = (ROOT / mr.get("agent_config", "config/agents.yaml")).resolve()
    effort = check_agent_config(agent_cfg, oa.get("reasoning_effort", "medium"))
    adb = Adb(args.device or dev.get("serial", ""), dev.get("avd_name", ""))
    pkg = dev.get("flipkart_package", "com.flipkart.android")

    exe = mobilerun_exe()
    version = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout.strip()

    run_id = new_run_id(AGENT_NAME, task_id)
    out_dir = runs_dir(cfg) / "trajectories" / "mobilerun" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [exe] + (["--debug"] if args.debug else []) + [
        "agent", "run", goal, "--device", adb.serial, "--agent-config", str(agent_cfg),
        "--steps", str(max_steps), "--vision", str(mr.get("vision", "on"))]
    if mr.get("full_evidence"):
        cmd.append("--full-evidence")

    env = dict(os.environ, OPENAI_API_KEY=key, PYTHONIOENCODING="utf-8",
               DO_NOT_TRACK="1",                     # no product telemetry (it would send the raw goal)
               MOBILERUN_RUNS_DIR=str(out_dir))      # Mobilerun's run.json / steps.jsonl / agent.json land here
    if oa.get("base_url"):
        env["OPENAI_BASE_URL"] = oa["base_url"]

    row = {"run_id": run_id, "condition": args.condition or cfg.get("runs", {}).get("condition", ""),
           "task_id": task_id, "start_utc": utc_now(), **adb.device_info(pkg), "agent": AGENT_NAME,
           "agent_version": version, "llm_model": oa["model"], "reasoning_effort": effort,
           "human_interventions": 0, "notes": args.notes}
    print(f"run_id={run_id}  device={adb.serial}  model={oa['model']}  effort={effort}  mobilerun {version}\n"
          f"goal: {goal}\n")

    outcome, lines = "error", []
    with open(out_dir / "mobilerun.log", "w", encoding="utf-8") as logf:
        p = subprocess.Popen(cmd, cwd=out_dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace")
        try:
            for line in p.stdout:
                print(line, end="")
                logf.write(line)
                lines.append(line)
            rc = p.wait()
            outcome = "completed" if rc == 0 else f"exit_{rc}"
        except KeyboardInterrupt:
            p.terminate()
            outcome = "aborted"

    text = "".join(lines)
    steps = len([l for l in (out_dir.rglob("steps.jsonl")) for _ in open(l, encoding="utf-8")])
    leaked = sorted({m.group(0).lower() for m in OTHER_MODELS.finditer(text)})
    notes = [row["notes"]] if row["notes"] else []
    if leaked:
        notes.append(f"WARNING other model names in log: {leaked}")
        print(f"\nWARNING: the log mentions other models {leaked}. Check {agent_cfg}.")
    row.update(end_utc=utc_now(), steps=steps or "", outcome=outcome, notes=" | ".join(notes))
    path = append_run(cfg, row)
    print(f"\noutcome={outcome}  steps={steps}\nlog: {out_dir}\nrun log: {path}\n"
          "Tokens are not reported by the Mobilerun CLI: take them from the OpenAI usage page for the run window.")


if __name__ == "__main__":
    main()
