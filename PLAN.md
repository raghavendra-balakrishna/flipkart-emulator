# PLAN: AI shopping agent on Android (Flipkart app)

**Goal:** Run AI agents that shop in the Flipkart Android app on my own account, label every session, and find which signals separate an agent from a human. The output feeds agent detection.

**Owner:** Raghavendra B
**LLM:** OpenAI GPT-5.6 Luna (`gpt-5.6-luna`) only, for both agents
**Status:** Draft v2, 15 Dec 2026. Commands come from the tools' documentation and have not been run on this laptop yet.

---

## 1. Design in short

| Decision | Choice | Why |
|---|---|---|
| Device | Android Studio emulator for building, **real phone for the signals** | An emulator looks suspicious by itself. Emulator-only data would teach us to detect emulators, not agents. |
| Agent A | Mobilerun (formerly DroidRun) | Reads the screen through an Accessibility service. Represents tools that install a helper app. |
| Agent B | My own small loop: Luna's computer-use tool over ADB | Works from screenshots only, with no helper app. Represents "vision" agents. |
| LLM | GPT-5.6 Luna for both | With the same model on both sides, differences between A and B come from **how they control the phone**, not from the model. |
| Baseline | Me, doing the same tasks by hand | Without it there is nothing to compare against. |
| Client signals | My own small probe app, built in Android Studio | Shows what each agent exposes without touching the Flipkart app. |
| Server signals | Flipkart's own logs, filtered to my account and run times | More complete than intercepting traffic, and it is the data detection will run on. |

```
 Laptop                                    Device (emulator or phone)
 ┌──────────────────────────┐              ┌───────────────────────────┐
 │ Task runner + run log    │              │ Flipkart app              │
 │  ├─ Agent A: Mobilerun ──┼── ADB ──────►│ Portal app (Agent A only) │
 │  └─ Agent B: Luna loop ──┼── ADB ──────►│ Signal probe app          │
 └──────────┬───────────────┘              └─────────────┬─────────────┘
            │ run_id, start/end time                     │ app traffic
            └────────► Comparison table ◄── Flipkart logs ┘
```

### Out of scope
- Making an agent look human, spoofing device identity, or bypassing CAPTCHA or integrity checks.
- Intercepting, patching or repackaging the Flipkart app.
- Other people's accounts, or running at volume.

---

## 2. Phases

### Phase 0: Approval and safety (do this first)

- [ ] Get written approval from the Trust & Safety / InfoSec owner. Flipkart's published seller terms prohibit robots and automated access, and being an employee does not automatically exempt a personal account.
- [ ] Ask for an **internal test account**. If none is available, use my own and have it noted, because it may get flagged or blocked.
- [ ] Confirm who can pull server and app logs for that account, and how long they are retained.
- [ ] Remove **saved addresses, cards, UPI and wallet balance** from the account. This is the real purchase lock: an instruction in a prompt is not a guarantee.
- [ ] Confirm that sending screenshots and screen text to the **OpenAI API** is allowed for this work, including OpenAI's data retention. Keep no confidential Flipkart data on the device.

**Done when:** approval, the account and a log contact are all confirmed.

### Phase 1: Android Studio and emulator

Assumes Windows on the Legion 5 (Ryzen 7, 16 GB RAM).

- [ ] Enable **SVM** (virtualization) in the BIOS.
- [ ] Turn Windows features on or off → tick **Windows Hypervisor Platform** → restart.
      Do not install the older AEHD driver: it is retired on 31 Dec 2026.
- [ ] Install Android Studio on an **SSD** if there is one. An emulator on a hard disk is very slow.
- [ ] SDK Manager → SDK Tools: install Android Emulator and Platform-Tools.
- [ ] Device Manager → Create device:
  - Pixel phone whose row shows the **Play Store icon**
  - x86_64 **Google Play** system image, API 35 or 36
  - 4 GB RAM, hardware graphics
  - Name: `AgentLab`
- [ ] Check it in PowerShell:

```powershell
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
$env:Path += ";$env:ANDROID_HOME\platform-tools;$env:ANDROID_HOME\emulator"

emulator -accel-check        # expect: WHPX ... is installed and usable
emulator -avd AgentLab       # starts the emulator
adb devices                  # expect: emulator-5554   device
```

**Done when:** the emulator boots and `adb devices` shows `device`.

### Phase 2: Flipkart app (go / no-go)

- [ ] Install Flipkart from the **Play Store** on the emulator. No APKs from mirror sites.
- [ ] Log in by hand and type the OTP myself. Never give the agent credentials.
- [ ] By hand: search, open a product, add to cart.
- [ ] Record the app version:

```powershell
adb shell dumpsys package com.flipkart.android | findstr versionName
```

| Result | Next step |
|---|---|
| Works | Continue |
| Will not install, crashes or blocks login | Note it as a finding, then use the real phone for all Flipkart runs. Keep the emulator for Phases 3 and 4. |

### Phase 3: Build the agents

#### 3.0 Luna setup (shared)

| Item | Value |
|---|---|
| Model ID | `gpt-5.6-luna` |
| Input / output | Text and images in, text out |
| Computer use | Supported, through the Responses API |
| Reasoning effort | none, low, medium (default), high, xhigh, max |
| Price per 1M tokens | $0.20 input, $0.02 cached input, $1.20 output |

- [ ] Create a separate OpenAI project and API key for this work, with a monthly spend limit.
- [ ] Check that `gpt-5.6-luna` appears in that project's model list.
- [ ] Set the key for the session only, and never commit it:

```powershell
$env:OPENAI_API_KEY = "<key>"
```

- [ ] Start both agents at **medium** effort, and keep it the same for both. Effort changes response time, and response time is one of the signals being measured.

#### 3.1 Agent A: Mobilerun with Luna

```powershell
winget install astral-sh.uv
uv tool install --python 3.12 mobilerun     # supports 3.11 to 3.13, not 3.14

mobilerun setup        # installs Portal and enables its Accessibility service
mobilerun ping         # confirms Portal is reachable
mobilerun configure    # choose OpenAI, API key, gpt-5.6-luna

# Smoke test, then first shopping task. Always pass --provider and --model together.
mobilerun run "Open Settings and tell me the Android version" --provider OpenAI --model gpt-5.6-luna
mobilerun run "Open Flipkart, search for 'steel water bottle 1 litre', open the first non-sponsored result, then stop" --provider OpenAI --model gpt-5.6-luna --vision --steps 25 --save-trajectory step
```

- [ ] **Make every role use Luna.** Mobilerun has a separate model profile per role, and its documented examples use Gemini for most of them. In `config.yaml`:

```yaml
llm_profiles:
  fast_agent:        { provider: OpenAI, model: gpt-5.6-luna }
  manager:           { provider: OpenAI, model: gpt-5.6-luna }
  executor:          { provider: OpenAI, model: gpt-5.6-luna }
  app_opener:        { provider: OpenAI, model: gpt-5.6-luna }
  structured_output: { provider: OpenAI, model: gpt-5.6-luna }
```

- [ ] If a run fails with a `temperature` error, remove `temperature` from the profiles. Recent GPT-5 models accept it only when reasoning effort is `none`.
- [ ] Find out which reasoning effort Mobilerun really sends (debug log or trace). Its docs do not cover this for Luna. Match Agent B to it.
- [ ] Set `telemetry: enabled: false` in `config.yaml` before logging in to Flipkart.
- [ ] Keep only one device connected at a time, or pass `--device`.

#### 3.2 Agent B: Luna computer-use loop over ADB

OpenAI's computer-use guide covers browsers and desktops, not Android, so this needs a small runner of our own: `agents/luna_adb_runner.py`.

**Loop**

1. Open the Flipkart app, then take a screenshot with ADB.
2. Send the task to the Responses API with `model="gpt-5.6-luna"` and `tools=[{"type": "computer"}]`.
3. Luna returns a `computer_call` holding an ordered list of `actions`. Run them in order through ADB.
4. Take a new screenshot and send it back as `computer_call_output`, with the same `call_id` and the `previous_response_id`.
5. Repeat until there is no `computer_call`, or the step limit is reached.

**Translating desktop actions to Android**

| Luna action | ADB equivalent |
|---|---|
| `click` | `input tap x y` |
| `double_click` | Two quick taps |
| `drag` | `input swipe x1 y1 x2 y2 400` |
| `scroll` | `input swipe` in the **opposite** direction |
| `type` | `input text` (escape spaces and symbols; plain English text only) |
| `keypress` | `input keyevent`: Enter = 66, Back = 4, Home = 3 |
| `wait` / `screenshot` | Sleep / `screencap` |
| `move` | Ignore: touchscreens have no hover |

**Build checklist**

- [ ] In the instructions, say this is an Android touchscreen: no mouse, no right-click, no browser address bar.
- [ ] Add `go_back` and `hand_over_to_human` as function tools next to the computer tool.
- [ ] Capture screenshots in Python as raw bytes (`adb exec-out screencap -p`). Redirecting with `>` in PowerShell can corrupt the PNG.
- [ ] Send screenshots with `detail: "original"`. If they are shrunk first to save tokens, scale Luna's coordinates back up before tapping.
- [ ] If `pending_safety_checks` is not empty, stop and ask me in the terminal. Never acknowledge automatically.
- [ ] Hard limit of 30 steps.
- [ ] Log per step: time sent, time received, action, coordinates, tokens.

**Accuracy gate.** Luna is OpenAI's small, low-cost tier, and reading text in images was its weakest area in one independent vision benchmark. Agent B depends on this far more than Agent A, which also gets the screen's text from Android.

| If Agent B... | Then, still using Luna only |
|---|---|
| Misreads prices or small text | Send full-size screenshots, not shrunk ones |
| Taps slightly off target | Check the coordinate scaling first, then try `high` effort |
| Loses track or loops | Split the task into shorter goals |
| Still fails | Report the success rate as a finding, and run T1 and T2 only |

**Done when:** each agent completes "search and open a product" at least 3 times out of 5 on the emulator, and the logs show only `gpt-5.6-luna` was called.

### Phase 4: Signal probe app

A one-screen Kotlin app built in Android Studio: a search box, a scrolling list and an "Add to cart" button. Both agents and I do the same mini-task in it, and it writes what it sees to a JSON file.

| Log this | Question it answers |
|---|---|
| Every `MotionEvent`: time, x/y, pressure, size, tool type, source, device ID | Do injected taps have constant pressure, or an unusual source? |
| Clicks with **no touch event before them** | Did an Accessibility action press the button? |
| Scroll path and speed | Are swipes perfectly straight and evenly timed? |
| Text changes per keystroke | Was text typed, or inserted all at once? |
| Gap between screen ready and next action | Is there a regular "screenshot, think, act" rhythm? |
| Enabled Accessibility services | Is a helper app visible? (May need a `<queries>` entry on Android 11+.) |
| Developer options and USB debugging state | Is ADB control possible? (Weak alone: many real developers have this on.) |

- [ ] Run Agent B in the probe at `none`, `medium` and `high` effort. This shows how much the timing signal moves when only the effort changes, with no extra load on Flipkart.

**Done when:** I have one probe log each for human, Agent A and Agent B, and can list the differences.

### Phase 5: Real phone

- [ ] Use a spare phone if possible, not my daily one.
- [ ] Developer options → enable USB debugging. Some brands, such as Xiaomi, need a second "USB debugging (Security settings)" switch before ADB taps work.
- [ ] Repeat Phase 2, then the smoke tests from Phase 3.

### Phase 6: Controlled runs

**Tasks**

| ID | Task | Stops at |
|---|---|---|
| T1 | Search and open a product | Product page |
| T2 | Search, apply a filter, add to cart | Cart page |
| T3 | Go from cart to checkout | Address screen (none saved) |
| T4 | Supervised purchase, low-value item | Order review. **I check the item and total, and place the order myself.** |

**Conditions**

| | Human | Agent A | Agent B |
|---|---|---|---|
| **Phone** | 5 runs each of T1 to T3 | 5 each | 5 each |
| **Emulator** | 5 each | 5 each | 5 each |

That is 90 sessions. For T4, do one order per column on the phone (3 orders), adding an address just before and removing it after.

**Rules**
- Same network, app version, product list, **model and reasoning effort** throughout. Mix the order of conditions.
- Spread the runs over several days.
- If a CAPTCHA, OTP or block appears: stop, record it, and handle it by hand.
- Keep the orders. Repeated cancellations would add their own fraud signal.

**Run log** (`runs.csv`, one row per session)

```
run_id, condition, task_id, start_utc, end_utc, device_model, android_version,
app_version, agent, agent_version, llm_model, reasoning_effort, steps, input_tokens,
cached_tokens, output_tokens, cost_usd, outcome, human_interventions, notes
```

### Phase 7: Find the signals

- [ ] Pull Flipkart logs for my account and join them to `runs.csv` by time.
- [ ] Compare in this order:
  1. Human on phone **vs** agent on phone → the **agent** signal
  2. Human on phone **vs** human on emulator → the **emulator** signal, to be kept separate
  3. Agent A **vs** Agent B → which signals depend on the tool

**Hypotheses to test**

| Signal | Agent A | Agent B | Where to check |
|---|---|---|---|
| Play Integrity app access risk = `UNKNOWN_CONTROLLING` | Likely, through Portal | Unlikely, as no controlling app is installed | App team: it is opt-in in Play Console |
| Device integrity verdict | Normal on phone, empty on emulator | Same | App team |
| Regular pause between actions while Luna responds | Likely | Likely, with short bursts when Luna returns several actions at once | Event timestamps |
| Few reversals, little browsing, no image zoom | Likely | Likely | Clickstream |
| Identical tap positions, or exact centre of buttons | Likely | Partly | Probe, or app touch data if collected |

Agent B is the harder case. If app access risk misses it, detection has to rely on **behaviour and timing**.

- [ ] Rank signals by separation, stability across both agents, and expected false positives.

**Done when:** there is a one-page table of candidate signals with evidence for each.

### Phase 8: From lab to detection

- [ ] One person and 90 sessions can **suggest** signals, not set thresholds. Back-test on population logs.
- [ ] Treat timing and navigation patterns as **Luna-specific until proven otherwise**. Other agents use other models with different speeds. Signals from the control method (helper app, injected taps) should carry over better.
- [ ] Run in log-only mode before taking any action.
- [ ] **Protect people who use accessibility tools.** Never block on "Accessibility service is on". Google already excludes verified accessibility services from app access risk.
- [ ] Choose graded responses: allow, step-up check, limit, block.
- [ ] Decide policy separately. A customer's own assistant buying one item is not the same as reseller automation.

---

## 3. Suggested timeline

| Week | Work |
|---|---|
| 1 | Phase 0 approvals; Phases 1 and 2 |
| 2 | Phases 3 and 4 |
| 3 | Phases 5 and 6 |
| 4 | Phase 7, and a proposal for Phase 8 |

Phase 0 is the likeliest delay. Phases 1 and 4, and the agent smoke tests, can go ahead while waiting because they do not touch Flipkart.

## 4. Risks

| Risk | Response |
|---|---|
| Agent places an unwanted order | No saved address or payment; step limit; I place every order |
| Account flagged or blocked | Internal test account; approval on file |
| Flipkart app will not run on the emulator | Use the phone; record as a finding |
| 16 GB RAM is tight | Close Android Studio after starting the emulator; use cloud LLMs, not local ones |
| LLM cost grows | Small with Luna: see the estimate below. Set a spend limit on the OpenAI project |
| Luna is not accurate enough from screenshots alone | Accuracy gate in Phase 3.2 |
| All results come from one model | State it in the findings; back-test before generalising |
| Payment screens come back black in screenshots | Expected if the app protects them; hand over to me |

### Cost estimate

Rough upper bound for the 60 agent sessions: **about $20 to $40**. It assumes 30 steps per session, 3,000 to 7,000 tokens per screenshot (a guess), the full history resent at every step, and no caching discount. Caching and shorter runs should bring it down. Check OpenAI's pricing page for any separate computer-use charge, then replace this with real figures after the first 5 runs.

## 5. Project structure

```
android-shopping-agent/
├── PLAN.md
├── config/        tasks.yaml, agents.yaml
├── agents/        mobilerun_runner.py, luna_adb_runner.py
├── probe-app/     Android Studio project (Kotlin)
├── runs/          runs.csv, trajectories/, probe-logs/
└── analysis/      compare.ipynb, signals.md
```

Keep `runs/` and API keys out of Git. Trajectories contain personal data.

## 6. Open questions

1. Is the Windows drive an SSD or a hard disk?
2. Is there a spare Android phone, and which brand?
3. Does the Flipkart app already request Play Integrity app access risk?
4. Does the app already collect touch or sensor data?
5. Is the OpenAI API approved at Flipkart for screenshots from this test?

## 7. References

- Emulator acceleration: https://developer.android.com/studio/run/emulator-acceleration
- Emulator release notes (AEHD retirement): https://developer.android.com/studio/releases/emulator
- Mobilerun quickstart: https://docs.mobilerun.ai/framework/quickstart
- Mobilerun tracing and trajectories: https://docs.mobilerun.ai/framework/features/tracing
- Mobilerun CLI and providers: https://docs.mobilerun.ai/framework/guides/cli
- Mobilerun configuration: https://docs.mobilerun.ai/framework/sdk/configuration
- GPT-5.6 Luna: https://developers.openai.com/api/docs/models/gpt-5.6-luna
- OpenAI computer use guide: https://developers.openai.com/api/docs/guides/tools-computer-use
- OpenAI pricing: https://developers.openai.com/api/docs/pricing
- Temperature on GPT-5 models: https://braintrust.dev/docs/kb/temperature-parameter-included-in-gpt-5
- Luna vision benchmark (Roboflow): https://playground.roboflow.com/models/openai/gpt-5-6-luna
- Play Integrity verdicts: https://developer.android.com/google/play/integrity/verdicts
- Flipkart Terms of Use: https://www.flipkart.com/pages/terms
- Report on automated access in Flipkart's seller terms (secondary source): https://www.itechguides.com/?p=863860