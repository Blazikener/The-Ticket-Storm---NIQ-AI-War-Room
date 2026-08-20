import asyncio
import json
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import agent, config, executor, llm, retrieval, store

STATIC = Path(__file__).parent / "static"
DATA = Path(__file__).parent / "data"

app = FastAPI(title="Tier-0 Autonomous Service Desk")
RUNS = {}


class Run:
    def __init__(self, rid, text, requester=""):
        self.id = rid
        self.text = text
        self.requester = requester
        self.q = asyncio.Queue()
        self.approval = asyncio.Event()
        self.approved = False
        self.approver = ""
        self.cost = 0.0
        self.tok_in = 0
        self.tok_out = 0
        self.t0 = time.time()
        self.sop_draft = None
        self.sop_name = None

    async def emit(self, kind, **data):
        # "kind" and "t" are set here; a caller passing either as a keyword is a
        # bug that would otherwise only surface on the code path that hits it.
        assert "kind" not in data and "t" not in data,             "emit() reserves 'kind' and 't'; got %s" % sorted(data)
        data["kind"] = kind
        data["t"] = round(time.time() - self.t0, 2)
        await self.q.put(data)

    def bill(self, tin, tout):
        self.tok_in += tin
        self.tok_out += tout
        self.cost = config.cost_of(self.tok_in, self.tok_out)


# ---------------------------------------------------------------- pipeline

async def handle(run: Run):
    try:
        await run.emit("step", stage="intake", text="Ticket received")

        cls, tin, tout, mode = await llm.classify(run.text)
        run.bill(tin, tout)
        await run.emit("classify", category=cls["category"], confidence=round(float(cls["confidence"]), 2),
                       summary=cls.get("summary", ""), missing=cls.get("missing_fields", []), mode=mode)
        await run.emit("cost", usd=round(run.cost, 6), tokens_in=run.tok_in, tokens_out=run.tok_out)

        sop, score = agent.retrieve(run.text + " " + cls["category"].replace("_", " "))
        await run.emit("retrieve",
                       sop=(sop["title"] if sop else None),
                       sop_name=(sop["name"] if sop else None),
                       score=score)

        # In a real desk the requester is authenticated in Teams or the portal, so
        # identity is known before the model reads a word of the ticket.
        user = agent.resolve_user(cls.get("user_email", "") or run.requester, run.text)
        await run.emit("identity",
                       email=(user["email"] if user else None),
                       name=(user["name"] if user else None),
                       tier=(user["tier"] if user else None))

        evaluation = agent.evaluate(cls, sop, score, user)
        lane, spec = evaluation["lane"], evaluation["spec"]
        decision = evaluation
        await run.emit("gates", gates=evaluation["gates"])

        # ---- operational controls, applied after the policy gates -----------
        # These are not gates. A gate reasons about one ticket; these reason
        # about the system, so they can only ever demote a decision.
        if lane == agent.LANE_A:
            repeat = store.find_repeat(user["email"] if user else None, cls["category"])
            if repeat:
                lane = agent.LANE_B
                evaluation["reason"] = (
                    "repeat contact: we already resolved this category for this "
                    "person autonomously and they are back, so that fix did not hold")
                await run.emit("control", control="repeat_contact", blocked=True,
                               detail=evaluation["reason"])

        if lane == agent.LANE_A:
            allowed, why = store.check_breaker()
            if not allowed:
                lane = agent.LANE_B
                evaluation["reason"] = why
                await run.emit("control", control="circuit_breaker", blocked=True, detail=why)

        store.record_contact(user["email"] if user else None, cls["category"], lane, run.id)

        await run.emit("lane", lane=lane, reason=evaluation["reason"],
                       label=(spec["label"] if spec else None))

        # ---- Lane C: refuse, escalate with everything we know, draft the missing runbook
        if lane == agent.LANE_C:
            draft, tin2, tout2 = await llm.draft_sop(run.text, cls["category"])
            run.bill(tin2, tout2)
            run.sop_draft = draft
            run.sop_name = "sop-draft-" + run.id[:8]
            store.audit(action="escalate", target=(user["email"] if user else "unidentified"),
                        actor="agent@svc (least privilege)", outcome="escalated",
                        lane="C", sop=(sop["name"] if sop else ""),
                        detail=decision["reason"])
            await run.emit("escalated",
                           reason=decision["reason"],
                           packet={
                               "summary": cls.get("summary", ""),
                               "category_guess": cls["category"],
                               "confidence": round(float(cls["confidence"]), 2),
                               "closest_runbook": (sop["title"] if sop else "none"),
                               "retrieval_score": score,
                               "already_ruled_out": "No matching runbook; agent took no action.",
                           },
                           sop_draft=draft)
            await run.emit("cost", usd=round(run.cost, 6), tokens_in=run.tok_in, tokens_out=run.tok_out)
            await run.emit("done", elapsed=round(time.time() - run.t0, 2), cost=round(run.cost, 6), lane="C")
            return

        # ---- Lane B: draft everything, then wait for a human
        if lane == agent.LANE_B:
            await run.emit("await_approval",
                           label=(spec["label"] if spec else "Manual handling"),
                           reason=decision["reason"],
                           sop=(sop["title"] if sop else None),
                           executable=bool(spec and spec["action"] and user))
            try:
                await asyncio.wait_for(run.approval.wait(), timeout=600)
            except asyncio.TimeoutError:
                await run.emit("done", elapsed=round(time.time() - run.t0, 2),
                               cost=round(run.cost, 6), lane="B")
                return
            if not run.approved:
                store.audit(action=(spec["action"] if spec else "none"),
                            target=(user["email"] if user else "unidentified"),
                            actor=run.approver or "human", outcome="declined", lane="B",
                            sop=(sop["name"] if sop else ""), detail="approver declined")
                await run.emit("declined")
                await run.emit("done", elapsed=round(time.time() - run.t0, 2),
                               cost=round(run.cost, 6), lane="B")
                return

        # ---- execute (Lane A directly, or Lane B once approved)
        if spec and spec["action"] and user:
            group = "FIN-Reporting-RW" if "financ" in run.text.lower() else "Requested-Access-RO"
            result = await executor.execute(
                action=spec["action"], email=user["email"], emit=run.emit, lane=lane,
                sop_name=(sop["name"] if sop else ""), group=group)
            await run.emit("resolved" if result["ok"] else "failed",
                           action=spec["label"], target=user["email"],
                           approver=run.approver or None,
                           audit_id=result.get("audit_id"),
                           undo=agent.ACTIONS.get(cls["category"], {}).get("undo"))
        else:
            await run.emit("handoff", text="Prepared for a technician - no automated action exists yet.")

        await run.emit("cost", usd=round(run.cost, 6), tokens_in=run.tok_in, tokens_out=run.tok_out)
        await run.emit("done", elapsed=round(time.time() - run.t0, 2),
                       cost=round(run.cost, 6), lane=lane)
    except Exception as exc:  # never leave the UI hanging on stage
        await run.emit("error", text="%s: %s" % (type(exc).__name__, exc))
        await run.emit("done", elapsed=round(time.time() - run.t0, 2), cost=round(run.cost, 6), lane="?")


# ---------------------------------------------------------------- routes

@app.get("/", response_class=HTMLResponse)
async def index():
    return (STATIC / "index.html").read_text(encoding="utf-8")


@app.get("/console", response_class=HTMLResponse)
async def console():
    return (STATIC / "console.html").read_text(encoding="utf-8")


@app.get("/api/config")
async def api_config():
    return {
        "mode": "live" if config.LIVE_LLM else "offline",
        "model": config.LLM_MODEL if config.LIVE_LLM else "deterministic rules",
        "conf_autonomous": config.CONF_AUTONOMOUS,
        "conf_minimum": config.CONF_MINIMUM,
        "price_in": config.PRICE_IN_PER_M,
        "price_out": config.PRICE_OUT_PER_M,
        "sops": len(retrieval._docs),
    }


@app.get("/api/tickets")
async def api_tickets():
    return json.loads((DATA / "tickets.json").read_text(encoding="utf-8"))


@app.post("/api/ticket")
async def api_ticket(req: Request):
    body = await req.json()
    text = (body.get("text") or "").strip()
    requester = (body.get("requester") or "").strip()
    if not text:
        return JSONResponse({"error": "empty ticket"}, status_code=400)
    rid = uuid.uuid4().hex
    run = Run(rid, text, requester)
    RUNS[rid] = run
    asyncio.create_task(handle(run))
    return {"run_id": rid}


@app.get("/api/stream/{rid}")
async def api_stream(rid: str):
    run = RUNS.get(rid)
    if run is None:
        return JSONResponse({"error": "unknown run"}, status_code=404)

    async def gen():
        while True:
            item = await run.q.get()
            yield "data: %s\n\n" % json.dumps(item)
            if item.get("kind") == "done":
                break

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/approve/{rid}")
async def api_approve(rid: str, req: Request):
    run = RUNS.get(rid)
    if run is None:
        return JSONResponse({"error": "unknown run"}, status_code=404)
    body = await req.json()
    run.approved = bool(body.get("approved", True))
    run.approver = body.get("approver", "anita.rao@niq.example (line manager)")
    run.approval.set()
    return {"ok": True}


@app.post("/api/approve_sop/{rid}")
async def api_approve_sop(rid: str):
    """The flywheel. An escalation wrote a runbook; a human approves it and the
    corpus is better for every ticket after this one."""
    run = RUNS.get(rid)
    if run is None or not run.sop_draft:
        return JSONResponse({"error": "no draft"}, status_code=404)
    retrieval.add_doc(run.sop_name, run.sop_draft)
    store.audit(action="sop_published", target=run.sop_name, actor="human approver",
                outcome="success", lane="C", detail="drafted by agent from an escalation")
    return {"ok": True, "sops": len(retrieval._docs)}


@app.get("/eval", response_class=HTMLResponse)
async def eval_page():
    return (STATIC / "eval.html").read_text(encoding="utf-8")


@app.get("/api/eval")
async def api_eval():
    """Results from evaluate.py. Regenerate with: python evaluate.py"""
    path = DATA / "eval_results.json"
    if not path.exists():
        return JSONResponse(
            {"error": "no results yet - run: python evaluate.py"}, status_code=404)
    return json.loads(path.read_text(encoding="utf-8"))


@app.post("/api/rollback/{entry_id}")
async def api_rollback(entry_id: str):
    """Undo a completed action by running its compensating transaction."""
    events = []

    async def collect(kind, **data):
        data["kind"] = kind
        events.append(data)

    result = await executor.rollback(entry_id, collect)
    if not result.get("ok"):
        return JSONResponse({"error": result.get("error", "rollback failed")}, status_code=400)
    return {"ok": True, "compensator": result["compensator"], "events": events}


@app.get("/api/breaker")
async def api_breaker_get():
    return store.breaker_status()


@app.post("/api/breaker")
async def api_breaker_set(req: Request):
    body = await req.json()
    return store.set_breaker(
        bool(body.get("enabled", True)),
        body.get("reason", "" if body.get("enabled", True) else "stopped by operator"))


@app.get("/api/audit")
async def api_audit():
    return store.AUDIT[:40]


@app.post("/api/reset")
async def api_reset():
    store.reset(clear_disk=True)
    retrieval.load()
    RUNS.clear()
    return {"ok": True}


# ---------------------------------------------------------------- mock console API
# These are the endpoints the IdentityHub page itself calls. Playwright clicks the
# page's buttons; the page calls these. The agent never calls them directly.

@app.get("/console/api/users")
async def console_users():
    return list(store.USERS.values())


@app.post("/console/api/{action}")
async def console_action(action: str, req: Request):
    body = await req.json()
    email = body.get("email")
    user = store.USERS.get(email)
    if not user:
        return JSONResponse({"error": "no such user"}, status_code=404)
    if action == "unlock":
        user["status"] = "Active"
    elif action == "lock":
        user["status"] = "Locked"
    elif action == "reset_password":
        user["temp_password_set"] = True
    elif action == "reissue_cert":
        user["cert_valid"] = True
    elif action == "add_group":
        g = body.get("group", "Requested-Access-RO")
        if g not in user["groups"]:
            user["groups"].append(g)
    elif action == "clear_password":
        user["temp_password_set"] = False
    elif action == "revoke_cert":
        user["cert_valid"] = False
    elif action == "remove_group":
        if user["groups"]:
            user["groups"].pop()
    else:
        return JSONResponse({"error": "unknown action"}, status_code=400)
    return {"ok": True, "user": user}


@app.on_event("shutdown")
async def _shutdown():
    await executor.shutdown()
