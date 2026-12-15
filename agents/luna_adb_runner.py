"""Agent B: GPT-5.6 Luna computer-use loop over ADB (PLAN 3.2).

Screenshots only, no helper app on the device. Flipkart tasks run with a cart-mode order lock
(agents/ui_guard.py) unless --no-guard is given.

    uv run agents/luna_adb_runner.py T1
    uv run agents/luna_adb_runner.py "Open Settings and tell me the Android version" --no-launch
    uv run agents/luna_adb_runner.py T1 --effort high --condition phone --device <serial>
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import struct
import sys
import time
from pathlib import Path

from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ALLOWED_MODEL, Adb, append_run, cost_usd, load_config, monotonic_ms,  # noqa: E402
                    new_run_id, require_api_key, resolve_goal, runs_dir, utc_now)

AGENT_NAME = "luna_adb"
AGENT_VERSION = "0.1.0"

INSTRUCTIONS = """\
You are operating an Android phone through screenshots. It is a TOUCHSCREEN:
- "click" means a finger tap. There is no mouse, no hover, no right-click and no browser address bar.
- To scroll, use "scroll"; to swipe, use "drag".
- To go back, call the go_back function (or keypress BACK). Do not look for a browser back button.
- Type only plain English text into a field that is already focused (tap it first).
Rules:
- Do only the task you were given and stop where it says to stop. When done, reply with a short text summary and no tool call.
- Never place an order, never choose or enter a payment method, never add or edit an address, never enter passwords or OTPs.
- If you see a login screen, OTP, CAPTCHA, block page, payment screen or anything unexpected, call hand_over_to_human.
"""

FUNCTION_TOOLS = [
    {
        "type": "function",
        "name": "go_back",
        "description": "Press the Android Back button.",
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "strict": True,
    },
    {
        "type": "function",
        "name": "hand_over_to_human",
        "description": "Stop and ask the human to take over: login, OTP, CAPTCHA, block, payment, or when stuck.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string", "description": "Why the human is needed"}},
            "required": ["reason"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]

KEYCODES = {
    "ENTER": 66, "RETURN": 66, "BACK": 4, "ESC": 4, "ESCAPE": 4, "HOME": 3, "BACKSPACE": 67,
    "DELETE": 112, "DEL": 112, "TAB": 61, "SPACE": 62, "UP": 19, "DOWN": 20, "LEFT": 21, "RIGHT": 22,
    "ARROWUP": 19, "ARROWDOWN": 20, "ARROWLEFT": 21, "ARROWRIGHT": 22, "PAGEUP": 92, "PAGEDOWN": 93,
    "CTRL": 113, "CONTROL": 113, "SHIFT": 59, "ALT": 57, "META": 117, "SEARCH": 84,
}
KEYCODES.update({chr(c): 29 + (c - ord("A")) for c in range(ord("A"), ord("Z") + 1)})
KEYCODES.update({str(d): 7 + d for d in range(10)})


def png_size(png: bytes) -> tuple[int, int]:
    return struct.unpack(">II", png[16:24])


class Screen:
    """Captures screenshots and maps model coordinates back to device pixels."""

    def __init__(self, adb: Adb, max_side: int):
        self.adb, self.max_side = adb, max_side
        self.w = self.h = 0
        self.scale = 1.0

    def capture(self) -> bytes:
        png = self.adb.screencap_png()
        self.w, self.h = png_size(png)
        self.scale = 1.0
        if self.max_side and max(self.w, self.h) > self.max_side:
            from PIL import Image  # only needed when downscaling
            img = Image.open(io.BytesIO(png))
            self.scale = max(self.w, self.h) / self.max_side
            img = img.resize((round(self.w / self.scale), round(self.h / self.scale)))
            buf = io.BytesIO()
            img.save(buf, "PNG")
            png = buf.getvalue()
        return png

    def to_device(self, x: float, y: float) -> tuple[int, int]:
        dx = min(max(int(round(x * self.scale)), 0), self.w - 1)
        dy = min(max(int(round(y * self.scale)), 0), self.h - 1)
        return dx, dy


def escape_input_text(text: str) -> str:
    if not text.isascii():
        raise ValueError("adb input text supports plain ASCII only")
    out = []
    for ch in text:
        if ch == " ":
            out.append("%s")
        elif ch in "&|;<>()$`\"'\\*?~#!{}[]%":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def g(obj, name, default=None):
    """Read a field from an SDK object or a dict."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def point(p) -> tuple[float, float]:
    if isinstance(p, (list, tuple)):
        return p[0], p[1]
    return g(p, "x"), g(p, "y")


def run_action(adb: Adb, screen: Screen, a, cfg: dict) -> dict:
    """Execute one Luna action through ADB. Returns a log record."""
    t = g(a, "type")
    rec: dict = {"type": t}
    swipe_ms = str(cfg["agent"].get("swipe_ms", 400))

    if t == "click":
        x, y = screen.to_device(g(a, "x"), g(a, "y"))
        rec.update(x=x, y=y, button=g(a, "button"))
        if g(a, "button") in ("back",):
            adb.shell("input", "keyevent", "4")
        else:  # left / right / wheel all become a tap on a touchscreen
            adb.shell("input", "tap", str(x), str(y))
    elif t == "double_click":
        x, y = screen.to_device(g(a, "x"), g(a, "y"))
        rec.update(x=x, y=y)
        adb.shell("input", "tap", str(x), str(y))
        time.sleep(0.08)
        adb.shell("input", "tap", str(x), str(y))
    elif t == "drag":
        pts = [screen.to_device(*point(p)) for p in g(a, "path", [])]
        rec.update(path=pts)
        if len(pts) >= 2:
            (x1, y1), (x2, y2) = pts[0], pts[-1]
            adb.shell("input", "swipe", str(x1), str(y1), str(x2), str(y2), swipe_ms)
    elif t == "scroll":
        x, y = screen.to_device(g(a, "x"), g(a, "y"))
        k = cfg["agent"].get("scroll_px_per_unit", 1.0) * screen.scale
        sx, sy = (g(a, "scroll_x") or 0) * k, (g(a, "scroll_y") or 0) * k
        # Content scrolls down (scroll_y > 0) when the finger moves UP: swipe in the opposite direction.
        x2 = min(max(int(x - sx), 0), screen.w - 1)
        y2 = min(max(int(y - sy), 0), screen.h - 1)
        rec.update(x=x, y=y, x2=x2, y2=y2, scroll_x=g(a, "scroll_x"), scroll_y=g(a, "scroll_y"))
        adb.shell("input", "swipe", str(x), str(y), str(x2), str(y2), swipe_ms)
    elif t == "type":
        text = g(a, "text", "")
        rec.update(chars=len(text))
        if cfg["agent"].get("clear_before_type"):
            # empty the focused field first (e.g. an old query left in Flipkart's search box):
            # select-all + delete, then end + deletes as a fallback for fields without select-all
            adb.shell("input", "keycombination", "113", "29", check=False)
            adb.shell("input", "keyevent", "67")
            adb.shell("input", "keyevent", "123", *["67"] * 40)
            rec.update(cleared=True)
        adb.shell("input", "text", escape_input_text(text))
    elif t == "keypress":
        keys = [str(k).upper() for k in g(a, "keys", [])]
        codes = [KEYCODES[k] for k in keys if k in KEYCODES]
        rec.update(keys=keys, codes=codes)
        if len(codes) == 1:
            adb.shell("input", "keyevent", str(codes[0]))
        elif len(codes) > 1:
            adb.shell("input", "keycombination", *map(str, codes))
    elif t == "wait":
        rec.update(seconds=2)
        time.sleep(2)
    elif t in ("screenshot", "move"):
        pass  # screenshot is sent after every call anyway; touchscreens have no hover
    else:
        rec.update(unsupported=True)
    return rec


def image_part(png: bytes, detail: str) -> dict:
    return {"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(png).decode(),
            "detail": detail}



GUARDED = ("click", "double_click", "type", "keypress")


def run_session(cfg: dict, *, goal: str, task_id: str, device: str = "", effort: str = "", max_steps: int = 30,
                launch: bool = True, condition: str = "", notes: str = "", instructions: str = INSTRUCTIONS,
                guard_factory=None, agent_name: str = AGENT_NAME, extra_start: dict | None = None) -> dict:
    """Run one Luna computer-use session on the device. Returns the runs.csv row (+ final_text).

    guard_factory(adb, run_id) -> object with .check(kind, x, y, keys) -> block reason | None
    """
    oa, dev, ag = cfg["openai"], cfg.get("device", {}), cfg.setdefault("agent", {})
    key = require_api_key(cfg)
    effort = effort or oa.get("reasoning_effort") or "medium"
    detail = ag.get("screenshot_detail", "original")

    client = OpenAI(api_key=key, base_url=oa.get("base_url") or None, organization=oa.get("organization") or None,
                    project=oa.get("project") or None, timeout=oa.get("timeout_s", 120))
    adb = Adb(device or dev.get("serial", ""), dev.get("avd_name", ""))
    pkg = dev.get("flipkart_package", "com.flipkart.android")
    screen = Screen(adb, int(ag.get("screenshot_max_side", 0)))

    run_id = new_run_id(agent_name, task_id)
    traj = runs_dir(cfg) / "trajectories" / "luna" / run_id
    traj.mkdir(parents=True, exist_ok=True)
    events = open(traj / "events.jsonl", "a", encoding="utf-8")
    guard = guard_factory(adb, run_id) if guard_factory else None

    def log(**kw):
        kw.setdefault("t_utc", utc_now())
        events.write(json.dumps(kw, default=str, ensure_ascii=False) + "\n")
        events.flush()

    info = adb.device_info(pkg)
    row = {"run_id": run_id, "condition": condition or cfg.get("runs", {}).get("condition", ""),
           "task_id": task_id, "start_utc": utc_now(), **info, "agent": agent_name,
           "agent_version": AGENT_VERSION, "llm_model": oa["model"], "reasoning_effort": effort,
           "human_interventions": 0, "notes": notes}
    print(f"run_id={run_id}  device={adb.serial}  model={oa['model']}  effort={effort}  "
          f"guard={getattr(guard, 'mode', 'off')}\ngoal: {goal}\n")
    log(event="start", goal=goal, serial=adb.serial, guard=getattr(guard, "mode", None), **info, **(extra_start or {}))

    if launch:
        adb.launch(pkg)
        time.sleep(3)

    tools = [{"type": "computer"}, *FUNCTION_TOOLS]
    png = screen.capture()
    (traj / "step_00.png").write_bytes(png)
    next_input: list = [{"role": "user", "content": [{"type": "input_text", "text": goal}, image_part(png, detail)]}]
    prev_id = None
    tok_in = tok_cached = tok_out = 0
    outcome, steps, final_text = "step_limit", 0, ""
    models_seen: set[str] = set()

    try:
        while steps < max_steps:
            steps += 1
            t_sent, ms0 = utc_now(), monotonic_ms()
            resp = client.responses.create(
                model=oa["model"], instructions=instructions, tools=tools, input=next_input,
                previous_response_id=prev_id, reasoning={"effort": effort},
            )
            ms1, t_recv = monotonic_ms(), utc_now()
            prev_id = resp.id
            models_seen.add(resp.model)
            if not str(resp.model).startswith(ALLOWED_MODEL):
                raise RuntimeError(f"API answered with model {resp.model!r}, expected {ALLOWED_MODEL}")
            u = resp.usage
            cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
            tok_in, tok_cached, tok_out = tok_in + u.input_tokens, tok_cached + cached, tok_out + u.output_tokens

            next_input = []
            executed: list = []
            blocked: list[str] = []
            assist_notes: list[str] = []
            needs_screenshot_msg = False
            stop = None
            step_text = ""

            for item in resp.output:
                it = g(item, "type")
                if it == "message":
                    step_text += "".join(g(c, "text", "") for c in g(item, "content", []) if g(c, "type") == "output_text")
                elif it == "computer_call":
                    checks = list(g(item, "pending_safety_checks", None) or [])
                    acknowledged = []
                    if checks:
                        print("\n!! Safety check from the model:")
                        for c in checks:
                            print(f"   [{g(c, 'code')}] {g(c, 'message')}")
                        ans = input("Allow the agent to continue with these actions? type 'yes' to allow: ")
                        row["human_interventions"] += 1
                        log(event="safety_check", checks=[{"id": g(c, "id"), "code": g(c, "code"),
                                                           "message": g(c, "message")} for c in checks], answer=ans)
                        if ans.strip().lower() != "yes":
                            stop = "safety_stop"
                            break
                        acknowledged = [{"id": g(c, "id"), "code": g(c, "code"), "message": g(c, "message")}
                                        for c in checks]
                    for a in g(item, "actions", None) or ([g(item, "action")] if g(item, "action") else []):
                        t = g(a, "type")
                        if guard and t in GUARDED:
                            if screen.w == 0:
                                screen.capture()
                            x = y = None
                            if t in ("click", "double_click"):
                                x, y = screen.to_device(g(a, "x"), g(a, "y"))
                            reason = guard.check(t, x, y, [str(k).upper() for k in (g(a, "keys", None) or [])])
                            if reason:
                                blocked.append(reason)
                                executed.append({"type": t, "x": x, "y": y, "blocked": reason, "t_utc": utc_now()})
                                print(f"   [guard] {reason}")
                                break  # skip the rest of this batch: the screen is not what the model planned for
                        rec = run_action(adb, screen, a, cfg)
                        rec["t_utc"] = utc_now()
                        executed.append(rec)
                        time.sleep(0.15)
                    time.sleep(0.8)  # let the UI settle before the next screenshot
                    assist = getattr(guard, "assist", None)
                    if assist:  # timed popups (e.g. Flipkart's 4-second add-on sheet) handled in code
                        clicked = any(r["type"] in ("click", "double_click") and not r.get("blocked") for r in executed)
                        for n in assist.after_actions(clicked):
                            assist_notes.append(n)
                            executed.append({"type": "assist", "note": n, "t_utc": utc_now()})
                        if assist_notes:
                            time.sleep(0.6)
                    png = screen.capture()
                    out = {"type": "computer_call_output", "call_id": g(item, "call_id"),
                           "output": {"type": "computer_screenshot",
                                      "image_url": "data:image/png;base64," + base64.b64encode(png).decode(),
                                      "detail": detail}}
                    if acknowledged:
                        out["acknowledged_safety_checks"] = acknowledged
                    next_input.append(out)
                elif it == "function_call":
                    name, call_id = g(item, "name"), g(item, "call_id")
                    fargs = json.loads(g(item, "arguments") or "{}")
                    if name == "go_back":
                        adb.shell("input", "keyevent", "4")
                        executed.append({"type": "go_back", "t_utc": utc_now()})
                        result = "Back pressed."
                    elif name == "hand_over_to_human":
                        reason = fargs.get("reason", "")
                        print(f"\n>> Agent hands over: {reason}")
                        ans = input("Handle it on the device, then press Enter to let the agent continue "
                                    "(or type 'stop' to end the run): ")
                        row["human_interventions"] += 1
                        executed.append({"type": "hand_over_to_human", "reason": reason, "answer": ans,
                                         "t_utc": utc_now()})
                        if ans.strip().lower() == "stop":
                            stop = "handed_over"
                            break
                        result = "The human handled it. Continue with the task from the current screen."
                    else:
                        result = f"Unknown function {name}"
                    next_input.append({"type": "function_call_output", "call_id": call_id, "output": result})
                    needs_screenshot_msg = True

            if step_text:
                final_text = step_text
            if stop:
                outcome = stop
                break
            if needs_screenshot_msg and not any(g(x, "type") == "computer_call_output" for x in next_input):
                time.sleep(0.8)
                png = screen.capture()
                next_input.append({"role": "user", "content": [
                    {"type": "input_text", "text": "Current screen:"}, image_part(png, detail)]})
            if assist_notes:
                next_input.append({"role": "user", "content": [{"type": "input_text", "text": (
                    "HARNESS NOTE (unverified, check it yourself): the add-on sheet closes by itself within seconds, "
                    "so the harness tapped it for you: " + "; ".join(assist_notes) + ". Do not tap those same "
                    "buttons again on this sheet. In the cart, trust ONLY what you can see: if a requested item is not "
                    "listed there, add it yourself.")}]})
            if blocked:
                next_input.append({"role": "user", "content": [{"type": "input_text", "text": (
                    "The harness BLOCKED your last action and did not perform it (nor any later action in that "
                    "batch). Reason: " + " / ".join(blocked) + " Do not try the same action again.")}]})

            (traj / f"step_{steps:02d}.png").write_bytes(png)
            log(event="step", step=steps, t_sent=t_sent, t_recv=t_recv, latency_ms=ms1 - ms0, model=resp.model,
                response_id=resp.id, input_tokens=u.input_tokens, cached_tokens=cached,
                output_tokens=u.output_tokens, actions=executed, text=step_text[-1000:])
            print(f"step {steps:2d}  {ms1 - ms0:5d} ms  " + ", ".join(
                f"{r['type']}" + (f"({r.get('x')},{r.get('y')})" if r.get("x") is not None else "")
                + (" BLOCKED" if r.get("blocked") else "") for r in executed))

            if not next_input:
                outcome = "completed"
                break
    except KeyboardInterrupt:
        outcome = "aborted"
    except Exception as e:  # noqa: BLE001
        outcome = "error"
        row["notes"] = (row["notes"] + f" | {type(e).__name__}: {e}").strip(" |")
        log(event="error", error=repr(e))
        print(f"\nERROR: {e}")
    finally:
        if guard:
            if hasattr(guard, "close"):
                guard.close()
            row["notes"] = (row["notes"] + f" | guard={guard.mode} (uiautomator) dumps={guard.dumps}").strip(" |")
            if getattr(guard, "orders", None):
                row["notes"] += f" | order_attempts={len(guard.orders)} total_inr={guard.orders[-1]['total_inr']}"
        row.update(end_utc=utc_now(), steps=steps, input_tokens=tok_in, cached_tokens=tok_cached,
                   output_tokens=tok_out, cost_usd=cost_usd(tok_in, tok_cached, tok_out), outcome=outcome)
        log(event="end", final_text=final_text, models_seen=sorted(models_seen), **row)  # row holds outcome
        events.close()
        path = append_run(cfg, row)
        print(f"\noutcome={outcome}  steps={steps}  tokens in/cached/out={tok_in}/{tok_cached}/{tok_out}  "
              f"cost=${row['cost_usd']}\nmodels seen: {sorted(models_seen)}\n"
              f"answer: {final_text.strip()[:1500]}\nlog: {traj}\nrun log: {path}")
    row["final_text"] = final_text
    row["trajectory"] = str(traj)
    return row


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("task", help="Task id from config/tasks.yaml (T1, T2, T3, smoke) or free text")
    ap.add_argument("--config", help="Path to agent.toml (default config/agent.toml)")
    ap.add_argument("--device", help="ADB serial (overrides config)")
    ap.add_argument("--effort", help="Reasoning effort override (Phase 4 timing experiment only)")
    ap.add_argument("--condition", help="emulator | phone (overrides config)")
    ap.add_argument("--steps", type=int, help="Step limit (cannot exceed config max_steps)")
    ap.add_argument("--no-launch", action="store_true", help="Do not open the Flipkart app first")
    ap.add_argument("--no-guard", action="store_true",
                    help="Turn off the cart-mode order lock (pure screenshots-only signal runs; only with NO saved "
                         "address on the account)")
    ap.add_argument("--notes", default="")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ag = cfg.setdefault("agent", {})
    max_steps = min(args.steps or ag.get("max_steps", 30), ag.get("max_steps", 30))
    task_id, goal = resolve_goal(args.task)
    guard_factory = None
    if not args.no_guard and task_id != "smoke":
        from ui_guard import OrderGuard
        guard_factory = lambda adb, run_id: OrderGuard(adb, "cart", run_id=run_id)  # noqa: E731
    run_session(cfg, goal=goal, task_id=task_id, device=args.device or "", effort=args.effort or "",
                max_steps=max_steps, launch=not args.no_launch and task_id != "smoke",
                condition=args.condition or "", notes=args.notes, guard_factory=guard_factory)


if __name__ == "__main__":
    main()
