"""Shared helpers: config, ADB, run log (runs.csv)."""
from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

for _s in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252, which cannot print ₹
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent.parent
ALLOWED_MODEL = "gpt-5.6-luna"  # PLAN: Luna only, for both agents

RUN_FIELDS = [
    "run_id", "condition", "task_id", "start_utc", "end_utc", "device_model", "android_version",
    "app_version", "agent", "agent_version", "llm_model", "reasoning_effort", "steps",
    "input_tokens", "cached_tokens", "output_tokens", "cost_usd", "outcome",
    "human_interventions", "notes",
]

# USD per 1M tokens (PLAN 3.0). Check OpenAI's pricing page and update if it changes.
PRICE = {"input": 0.20, "cached": 0.02, "output": 1.20}


# ── config ────────────────────────────────────────────────────────────
def load_config(path: str | None = None) -> dict:
    p = Path(path) if path else ROOT / "config" / "agent.toml"
    if not p.exists():
        sys.exit(f"Config not found: {p}")
    with open(p, "rb") as f:
        cfg = tomllib.load(f)
    oa = cfg.setdefault("openai", {})
    if oa.get("model") != ALLOWED_MODEL:
        sys.exit(f"config [openai].model must be '{ALLOWED_MODEL}' (PLAN.md), got {oa.get('model')!r}")
    oa["api_key"] = oa.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
    return cfg


def require_api_key(cfg: dict) -> str:
    key = cfg["openai"]["api_key"]
    if not key or not key.startswith("sk-"):
        sys.exit("No OpenAI API key. Put it in config/agent.toml [openai].api_key or set $env:OPENAI_API_KEY.")
    return key


def load_tasks() -> dict:
    with open(ROOT / "config" / "tasks.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def resolve_goal(task: str) -> tuple[str, str]:
    """Return (task_id, goal). `task` is a task id from tasks.yaml or free text."""
    tasks = load_tasks()
    if task in tasks:
        return task, tasks[task]["goal"].strip()
    return "adhoc", task


# ── ADB ───────────────────────────────────────────────────────────────
def adb_path() -> str:
    found = shutil.which("adb")
    if found:
        return found
    sdk = os.environ.get("ANDROID_HOME") or os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk")
    cand = Path(sdk) / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
    if cand.exists():
        return str(cand)
    sys.exit("adb not found. Run scripts/setup.ps1 or add platform-tools to PATH.")


class Adb:
    def __init__(self, serial: str = "", avd_name: str = ""):
        self.exe = adb_path()
        self.serial = serial or self._pick_device(avd_name)

    def _pick_device(self, avd_name: str) -> str:
        """The emulator whose AVD is `avd_name`; else a single real phone; never another emulator."""
        out = subprocess.run([self.exe, "devices"], capture_output=True, text=True).stdout
        devs = [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]
        emus = {}
        for d in devs:
            if d.startswith("emulator-"):
                r = subprocess.run([self.exe, "-s", d, "emu", "avd", "name"], capture_output=True, text=True)
                emus[d] = (r.stdout.splitlines() or [""])[0].strip()
        if avd_name:
            for d, name in emus.items():
                if name == avd_name:
                    return d
        phones = [d for d in devs if d not in emus]
        if len(phones) == 1 and (avd_name or len(devs) == 1):
            return phones[0]
        if not avd_name and len(devs) == 1:
            return devs[0]
        running = ", ".join(f"{d} ({emus.get(d) or 'phone'})" for d in devs) or "none"
        sys.exit(f"The '{avd_name}' emulator is not running (online: {running}).\n"
                 f"Start it:  powershell -ExecutionPolicy Bypass -File scripts\\start_emulator.ps1\n"
                 f"or pick a device with --device / [device].serial.")

    def exec_out(self, *args: str) -> bytes:
        return subprocess.run(self._base() + ["exec-out", *args], capture_output=True).stdout

    def _base(self) -> list[str]:
        return [self.exe, "-s", self.serial]

    def shell(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(self._base() + ["shell", *args], capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"adb shell {' '.join(args)} failed: {r.stderr.strip()}")
        return r.stdout.strip()

    def screencap_png(self) -> bytes:
        # Raw bytes via exec-out: PowerShell `>` redirection corrupts PNGs (PLAN 3.2).
        r = subprocess.run(self._base() + ["exec-out", "screencap", "-p"], capture_output=True)
        if r.returncode != 0 or not r.stdout.startswith(b"\x89PNG"):
            raise RuntimeError(f"screencap failed: {r.stderr.decode(errors='ignore')}")
        return r.stdout

    def prop(self, name: str) -> str:
        return self.shell("getprop", name, check=False)

    def app_version(self, package: str) -> str:
        out = self.shell("dumpsys", "package", package, check=False)
        for line in out.splitlines():
            if "versionName=" in line:
                return line.split("versionName=")[1].strip()
        return ""

    def launch(self, package: str) -> None:
        if f"package:{package}" not in self.shell("pm", "list", "packages", package, check=False).split():
            raise RuntimeError(f"{package} is not installed on {self.serial}. Wrong device? Install it from the "
                               "Play Store and log in by hand first.")
        self.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")

    def device_info(self, package: str) -> dict:
        return {
            "device_model": self.prop("ro.product.model"),
            "android_version": self.prop("ro.build.version.release"),
            "app_version": self.app_version(package),
        }


# ── run log ───────────────────────────────────────────────────────────
def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_run_id(agent: str, task_id: str) -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{agent}_{task_id}_{uuid.uuid4().hex[:6]}"


def runs_dir(cfg: dict) -> Path:
    d = ROOT / cfg.get("runs", {}).get("dir", "runs")
    d.mkdir(parents=True, exist_ok=True)
    return d


def cost_usd(inp: int, cached: int, out: int) -> float:
    return round(((inp - cached) * PRICE["input"] + cached * PRICE["cached"] + out * PRICE["output"]) / 1e6, 6)


def append_run(cfg: dict, row: dict) -> Path:
    path = runs_dir(cfg) / "runs.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=RUN_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in RUN_FIELDS})
    return path


def monotonic_ms() -> int:
    return int(time.monotonic() * 1000)
