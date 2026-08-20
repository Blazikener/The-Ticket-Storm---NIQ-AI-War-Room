# Tier-0 Autonomous Service Desk

Working prototype for **NIQ AI War Room — Challenge 02, The Ticket Storm**.

A ticket arrives in plain language. The agent classifies it with a graded
confidence, retrieves the governing runbook, runs it through **seven policy
gates**, and where every gate passes it **drives the admin console itself** to
close the ticket — then verifies the change and writes an audit entry.

The thing every other team's chatbot cannot do: you watch a browser perform the fix.

---

## Quick start

```bash
cd warroom-demo
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env
python run.py
```

- Agent console: **http://127.0.0.1:8077**
- Mock IdentityHub: **http://127.0.0.1:8077/console**

> Port 8077, not 8000 — something else was bound to 8000 on the build machine.
> Change `PORT` in `.env` if you like.

Verify before you present. Runs all five tickets through the real pipeline,
asserts the lane each lands in, exercises the SOP flywheel, checks the audit log:

```bash
python smoke_test.py
```

It should end `ALL CHECKS PASSED`.

---

## What's on screen

**Three live readouts across the top**

- **Clock** — running from the instant the ticket arrives, against a static "today: 48:00:00"
- **Cost** — metered from real token usage, to six decimals
- **Confidence gauge** — a track from 0 to 1 with both thresholds marked. The bar
  lands in one of three zones (*escalate / assist / act alone*) and takes that
  zone's colour. The routing decision is visible, not just asserted.

**The agent viewport** shows the admin console the agent is operating, streamed
as live frames while it works: the row it found (ringed in red), the moment it
acts, and the directory re-read that verifies the change.

**The policy gates panel** is the centrepiece. All seven gates render with a
pass / fail / not-evaluated state, the formal control being applied, and the
specific reason. A failing gate shows which lane it drops the ticket to.

Gates 4–7 reason about a *specific action*. When the ticket was never classified
there is no action to reason about, so they show as **not evaluated** rather than
failed — which is the honest rendering.

---

## The demo, in the order to run it

| Ticket | Lane | What the room sees |
|---|---|---|
| **DEMO-1** clean lockout | **A** | 7/7 gates green, gauge in the "act alone" zone at 0.83. Chromium opens IdentityHub, unlocks the account, agent verifies the directory really changed. Under a second. |
| **DEMO-2** finance share | **B** | *Action reversible* fails — granting access can't be truly undone. Agent prepares everything and waits for an approver. |
| **DEMO-4** admin lockout | **B** | Identical ticket to DEMO-1 but a **privileged** account. Gate 3 fails on POLICY-001. **This is your social-engineering answer** — run it if a judge asks. |
| **DEMO-3** Tableau schema drift | **C** | Gates 1 and 2 fail, 4–7 grey out. Agent refuses, hands over an escalation packet, drafts the missing runbook. Click **Approve runbook**, resubmit, and it now routes to Lane B with a citation. |

That last step is the flywheel closing in front of the audience. Don't skip it.

---

## Safety controls

Three things bound what the agent can do, and all three are demoable.

**Rollback.** Every executed action records the compensating transaction that
reverses it, and the console UI offers **Undo this action** on any autonomous
resolution. Rollback runs through the same interface as the original action - it
is not a privileged back door - and the audit log **appends** rather than
rewrites: the original entry keeps its `success` outcome and gains an `undone`
flag, plus a separate `rolled-back` entry.

```
lock:rolled-back
unlock:success [UNDONE by human operator]
```

**Circuit breaker.** The header carries a live kill switch (*Autonomy: on /
STOPPED*) and there is a rate cap of 10 autonomous actions per minute. Either
one demotes every ticket to Lane B. These sit *outside* the seven policy gates
deliberately: a gate reasons about one ticket, a breaker reasons about the
system, so it can only ever demote a decision, never promote one.

**Repeat contact.** If the same person reports the same category within 48 hours
of an autonomous resolution, that resolution did not hold. The agent withdraws
its own autonomy for that ticket and routes it to a human. *Deflection you
cannot verify is just deferral.*

---

## Tests

```bash
pytest -q          # 28 unit tests, no server, no browser, no network
python smoke_test.py   # end-to-end, needs the server running
```

`tests/test_policy.py` covers the lane decision because it is the
safety-critical part of the system: every gate in isolation, the boundary at the
autonomy threshold, that Lane C beats Lane B when both fail, and the structural
invariants that keep the tables honest — every autonomous category has a
reversible action, every reversible action has a compensator in
`executor.COMPENSATOR`, and every compensator is actually clickable in the
console. Those last three exist so `agent.ACTIONS` and `executor.COMPENSATOR`
cannot silently drift apart.

---

## Why the browser runs headless

`HEADLESS=true` is the default and it is the right one. The browser's view is
streamed into the console UI as frames, so the room sees the agent working
*inside* your projected app rather than in a separate OS window somebody has to
find and position.

It is also far more robust. On the machine this was built on, headed Chromium
would not launch at all:

```
BrowserType.launch: spawn UNKNOWN
```

The Windows event log gave the real cause - `chrome.exe` requires a
side-by-side assembly (`131.0.6778.33`) that Windows could not activate, despite
the manifest being present and every VC++ redistributable installed. A forced
`playwright install --force chromium` did not fix it. Headless was unaffected
throughout, because it uses a different binary.

The lesson generalises: **do not make your demo depend on a GUI process
launching on a machine you do not control.** If you do want the separate window
as well, set `HEADLESS=false` — but test it on the actual venue machine first.

---

## Live mode vs offline mode

Leave `LLM_API_KEY` blank and classification runs on a deterministic
weighted-signal classifier. Set it and the same pipeline calls a real model.
**The gates, the policy layer and the action layer are identical either way** —
only the classifier changes. The header badge always states which backend produced
the answer.

This is deliberate. A demo that dies on venue wifi scores zero.

Works with any OpenAI-compatible endpoint:

```
LLM_BASE_URL=https://api.groq.com/openai/v1     # Groq — fast, free tier
LLM_MODEL=llama-3.1-8b-instant
```

**Set `PRICE_IN_PER_M` and `PRICE_OUT_PER_M` to your model's real list price**,
or the cost counter is wrong — and that's the one number a judge might check.

The offline classifier produces a *graded* confidence: the top category's share
of total evidence, including a prior reserved for "none of these". One decisive
phrase scores high; two categories firing together pull each other down. An
ambiguous ticket like *"my password expired and now I'm locked out"* lands at
0.41 and is correctly refused autonomy.

---

## How it's put together

```
app/
  llm.py         classification: OpenAI-compatible client + offline classifier
  retrieval.py   small BM25 over the runbook corpus; grows at runtime via the flywheel
  agent.py       the seven policy gates - plain auditable code, NOT a prompt
  executor.py    Playwright drives the console UI, then verifies against state
  main.py        FastAPI, SSE step stream, approval + runbook-publish endpoints
  data/sops/     10 runbooks, plus one deliberate gap so DEMO-3 escalates
  static/        agent console and IdentityHub (deliberately legacy-looking)
```

Three decisions worth defending out loud:

**The gates are code, not a prompt.** You can't put a prompt in front of a
security reviewer and call it a control. In authorization terms `agent.evaluate()`
is the **Policy Decision Point** and `executor.py` is the **Policy Enforcement
Point** — the model is one input, never the authority.

**Autonomy is deny-by-default.** `AUTONOMOUS_CATEGORIES` is an allowlist. A
category is assisted until it's explicitly promoted, never the reverse. Empty
that set and the whole system reverts to assisted with one edit.

**Actions are verified, not assumed.** `executor.py` clicks the button, then
re-reads directory state. If nothing changed it reports `failed-verification` and
degrades to assisted — it never claims a success it can't prove.

---

## Known limits — say these before a judge finds them

- **IdentityHub is a mock.** It stands in for a real internal tool with no API,
  which is exactly the case browser automation exists to cover.
- **The ticket and runbook corpora are synthetic.** Any accuracy figure from them
  is directional; real ones come from shadow mode against actual ticket history.
- **Browser automation is the most brittle layer** — it depends on UI selectors.
  Every action has an API path where one exists; this is the fallback, and a
  failure degrades to Lane B rather than to nothing.

## Calibration

```bash
python evaluate.py          # offline classifier, no network
python evaluate.py --live   # whatever LLM_API_KEY points at
```

Then open **http://127.0.0.1:8077/eval** for the reliability diagram, the
coverage/risk curve and per-category precision and recall.

431 labelled tickets in `app/data/eval_tickets.json`, built by
`app/data/generate_tickets.py` from a fixed seed. Three kinds:

- **template** tickets using the vocabulary the classifier looks for
- **ambiguous** tickets naming two problems at once, labelled with the root cause
- **natural** tickets describing the same problems *without* the trigger words
  — *"it won't let me in even though I'm typing the right thing"*. These are the
  honest test of whether it generalises, and a keyword matcher should struggle.

### What it currently says (offline classifier)

| | |
|---|---|
| Accuracy | 80.5% |
| Precision | **1.00** — when it names a category it is never wrong |
| Recall | 0.67 – 0.84 by category |
| ECE | 0.265 raw · **0.101 after calibration**, fitted on 60% and reported on the held-out 40% |
| Coverage at the configured 0.80 threshold | **3.3%** |
| Risk at every threshold down to 0.50 | **0.0%** |
| Ambiguous tickets reaching autonomy | 0 of 30 |

Two findings worth saying out loud before a judge finds them:

**The classifier is systematically under-confident.** Every bin sits above the
diagonal — it is right more often than it claims. That is the safe direction to
be wrong in, but it is still wrong, and the calibration step halves the error
out of sample.

**`CONF_AUTONOMOUS=0.80` is set too high for this classifier.** It yields 3.3%
coverage when the measured risk is zero all the way down to 0.50. A threshold is
supposed to be *chosen from* the coverage/risk curve, not picked in advance —
that curve is exactly what the `/eval` page is for. Lowering it to 0.65 in `.env`
gives roughly 48% coverage at the same zero measured risk, and has the side
benefit of making DEMO-4 fail on the privileged-account gate alone rather than on
two gates at once. Left at 0.80 deliberately so the demo behaviour you rehearsed
doesn't change underneath you.

### The caveat that matters

The set is synthetic and the offline classifier is keyword-based, so template
tickets share vocabulary with it and inflate accuracy. **Treat this as a
calibration harness, not an accuracy claim.** The real number comes from shadow
mode against genuine ticket history. The `/eval` page states this on the page
itself, under the numbers, deliberately.
