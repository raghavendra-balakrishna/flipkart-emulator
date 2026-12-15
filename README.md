# Android shopping-agent lab

The setup for [PLAN.md](PLAN.md). Both agents use **`gpt-5.6-luna` only**, at the same reasoning effort (`medium`).

| | What | Code |
|---|---|---|
| Agent A | Mobilerun 1.0 + `mobilerun-agents` add-on (Accessibility / Portal) | `agents/mobilerun_runner.py`, `config/agents.yaml` |
| Agent B | Luna computer-use loop over ADB (screenshots only) | `agents/luna_adb_runner.py` |
| Human | Timed baseline sessions | `agents/human_run.py` |

Every session adds one row to `runs/runs.csv` (PLAN Phase 6 columns). Per-run logs go to `runs/trajectories/<agent>/<run_id>/`.

## Files

```
config/agent.toml     main config: API key (blank), model gpt-5.6-luna, effort, device, limits   ← SECRET, gitignored
config/agents.yaml    Mobilerun profile: one straight agent, gpt-5.6-luna, reasoning medium
config/tasks.yaml     smoke, T1, T2, T3 (T4 is always done by you)
scripts/setup.ps1     one-time: PATH, AgentLab AVD, Python env, Mobilerun (safe to re-run)
scripts/start_emulator.ps1
```

## Status on this laptop (15 Dec 2026)

- [x] SSD, SVM on, WHPX "installed and usable"
- [x] `AgentLab` AVD: Android 17 (API 37) Google Play image, 4 GB RAM, host GPU. It boots, and `adb devices` shows it.
- [x] Python env (`uv sync`), Mobilerun 1.0.0 + mobilerun-agents 0.1.0
- [x] Portal installed on the emulator, Accessibility service enabled, `mobilerun device ping` OK
- [ ] OpenAI key in `config/agent.toml`
- [ ] Phase 0 approvals, Phase 2 (Flipkart from the Play Store, manual login)

## Run

Open a **new** terminal first, so it picks up the updated PATH.

```powershell
cd F:\flipkart-emulator
powershell -ExecutionPolicy Bypass -File scripts\start_emulator.ps1

# 1. Smoke tests (do not touch Flipkart)
uv run agents/luna_adb_runner.py smoke --no-launch
uv run agents/mobilerun_runner.py smoke

# 2. After Phase 0 and Phase 2 only
uv run agents/luna_adb_runner.py T1
uv run agents/mobilerun_runner.py T1
uv run agents/human_run.py T1

# Options: --device <serial>  --condition phone  --steps 20  --notes "..."
# Phase 4 timing experiment, Agent B only:  --effort none | medium | high
```

## Shopping: `agents/shop.py`

```powershell
uv run agents/shop.py "Redmi 13 5G 8GB 128GB" --mode cart
uv run agents/shop.py "Samsung Galaxy M35 5G with 1 year protection and a tempered glass screen guard" --mode cart
uv run agents/shop.py "boAt Airdopes 141" --mode auto_cod          # asks 'yes' once; --yes skips that
```

| Mode | Does | Locked in code by `agents/ui_guard.py` |
|---|---|---|
| `cart` | Add to cart, stop at the cart | Any tap on Place order / Buy now / Pay / Confirm order is blocked |
| `auto_cod` | Add to cart, then place one COD order with the saved address | Buy now blocked; on the payment page only Cash on Delivery; final tap allowed **once**, only if COD is visible and no other method is selected, and only if the total on screen is ≤ `[order].cod_limit_inr` (default ₹1,000). Each final tap is logged to `runs/orders.jsonl`. |

**Add-ons.** Your request is first parsed by Luna into a product, a VAS list (protection plan or warranty) and an accessory list (screen guard, case…). A VAS or accessory is kept only if your own words mention one; a regex check drops anything the parser guessed. Whatever you asked for is added, from the add-to-cart popup if offered, otherwise searched. Everything else is declined without asking you. If you don't name a plan or brand, the agent picks the lowest-priced one (`[shop].default_*_choice`).

**Timed add-on sheet.** After "Add to cart", Flipkart shows "Hooray! 1 item added to the cart… Take me to cart in 4 secs", with "Add plan" (protection) and "Add" (screen guard and other accessories). It closes faster than one Luna turn takes (3–5 s). When you asked for add-ons, `agents/popup_assist.py` taps the matching offers in code within about a second, and sends Luna a "HARNESS NOTE" saying what it added. When you didn't ask, it does nothing. If the sheet is missed, Luna uses the cart's "Damage Protection Plan – Add" card and searches for the accessory.

**Before `auto_cod`:**
- Raise `cod_limit_inr` to cover the item, since phones cost more than ₹1,000.
- Open the payment page by hand and run `uv run agents/guard_check.py --mode auto_cod` to see what the guard reads there.
- A CAPTCHA at COD checkout is handed over to you, never solved.

**Screen reader.** `uiautomator dump` fails on Flipkart's animated pages ("could not get idle state", about 11 s per try). The guard therefore uses `tools/fastdump`, a small UiAutomation shell process (nothing installed, about 0.7 s per check). Rebuild it with `scripts/build_fastdump.ps1`. **Signal note:** while the guard runs, a UiAutomation session is connected, so guarded runs are not "screenshots only". `runs.csv` notes record `guard=...`. For clean Agent B signal runs, remove the saved address and use `luna_adb_runner.py --no-guard`.

## Devices

`emulator-5554` = old `Medium_Phone`, `emulator-5556` = `AgentLab` (Flipkart is here). With several devices online, the scripts pick the emulator named `[device].avd_name`. `start_emulator.ps1` now waits for that emulator specifically. Portal (Agent A) is installed on `Medium_Phone` only. For Agent A on AgentLab run `mobilerun device setup emulator-5556`, and turn it off again for human and Agent B runs.

## Changes from PLAN.md (Mobilerun 1.0 broke the documented commands)

| PLAN.md says | This version |
|---|---|
| `mobilerun setup` / `ping` | `mobilerun device setup` / `mobilerun device ping` |
| `mobilerun run ... --provider OpenAI --model ...` | `mobilerun agent run GOAL --agent-config config/agents.yaml` (needs the `mobilerun-agents` add-on) |
| `llm_profiles` with 5 roles in `config.yaml` | `agents.yaml`: `profiles` + `setups`. A "straight" setup uses one model only, so there are no other roles to pin. |
| Unknown reasoning effort sent | Set explicitly: `reasoning: medium` in the profile (Mobilerun accepts low, medium or high) |
| `temperature` error risk | The profile sends no temperature (`temperature=None`, checked with Mobilerun's own loader) |
| `telemetry: enabled: false` | `DO_NOT_TRACK=1`, set by the runner. Without it, the add-on sends the raw goal text. |
| `--save-trajectory step` | On by default: `run.json`, `steps.jsonl`, `agent.json` in the run folder. `full_evidence = true` in agent.toml adds screenshots. |

If no setup is pinned, Mobilerun falls back to `gpt-5-mini`. `mobilerun_runner.py` refuses to run unless every profile in `agents.yaml` is `gpt-5.6-luna`. `luna_adb_runner.py` stops if the API ever answers with a different model.

## Safety built in

- Both runners refuse any model except `gpt-5.6-luna`. The step limit is 30 and cannot be raised from the command line.
- Agent B: `pending_safety_checks` → asks you in the terminal and never acknowledges by itself. `hand_over_to_human` → waits for you. Its instructions forbid orders, payment, addresses, passwords and OTPs.
- Still required, because a prompt is not a lock (PLAN Phase 0): remove saved addresses, cards, UPI and wallet balance from the account.

## Known gaps

- Mobilerun's CLI does not report tokens: take them from the OpenAI usage page for the run window.
- `acknowledged_safety_checks` uses the shape from the computer-use preview API. The GA docs don't show how to acknowledge, so check it if a safety check ever appears.
- Phase 4 probe app (`probe-app/`) has not been built yet.
