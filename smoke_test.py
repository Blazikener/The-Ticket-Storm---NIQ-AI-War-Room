"""End-to-end smoke test. Runs every demo ticket through the real pipeline and
asserts the lane it lands in. Run this before you present - it is the thirty
seconds that tells you the demo still works on this machine."""
import asyncio
import json
import os
import sys

import httpx
from dotenv import load_dotenv

load_dotenv()
BASE = "http://127.0.0.1:%s" % os.getenv("PORT", "8000")


async def run_ticket(client, text, requester="", auto_approve=True):
    r = await client.post(BASE + "/api/ticket", json={"text": text, "requester": requester})
    rid = r.json()["run_id"]
    events = []
    approved = False
    async with client.stream("GET", BASE + "/api/stream/" + rid, timeout=90) as resp:
        async for line in resp.aiter_lines():
            if not line.startswith("data: "):
                continue
            d = json.loads(line[6:])
            events.append(d)
            if d["kind"] == "await_approval" and auto_approve and not approved:
                approved = True
                await client.post(BASE + "/api/approve/" + rid,
                                  json={"approved": True, "approver": "test-approver"})
            if d["kind"] == "done":
                break
    return rid, events


def kinds(events):
    return [e["kind"] for e in events]


def lane_of(events):
    for e in events:
        if e["kind"] == "lane":
            return e["lane"]
    return "?"


async def main():
    failures = []
    async with httpx.AsyncClient(timeout=90) as client:
        await client.post(BASE + "/api/reset")
        tickets = (await client.get(BASE + "/api/tickets")).json()

        for t in tickets:
            rid, ev = await run_ticket(client, t["text"], t["user"])
            lane = lane_of(ev)
            done = next((e for e in ev if e["kind"] == "done"), {})
            ok = lane == t["lane_expected"]
            terminal = [k for k in kinds(ev) if k in
                        ("resolved", "escalated", "handoff", "failed", "declined", "error")]
            print("%-8s expected Lane %s -> got Lane %s  %-9s  %5.2fs  $%.5f  %s" % (
                t["id"], t["lane_expected"], lane,
                terminal[0] if terminal else "-",
                done.get("elapsed", 0), done.get("cost", 0),
                "OK" if ok else "MISMATCH"))
            if not ok:
                failures.append("%s expected %s got %s" % (t["id"], t["lane_expected"], lane))
            if "error" in kinds(ev):
                err = next(e for e in ev if e["kind"] == "error")
                failures.append("%s raised %s" % (t["id"], err.get("text")))

        # --- the flywheel: escalate, publish the drafted runbook, resubmit ---
        print("\n-- SOP flywheel --")
        t3 = next(t for t in tickets if t["lane_expected"] == "C")
        rid, ev = await run_ticket(client, t3["text"], t3["user"])
        before = lane_of(ev)
        pub = await client.post(BASE + "/api/approve_sop/" + rid)
        corpus = pub.json().get("sops")
        rid2, ev2 = await run_ticket(client, t3["text"], t3["user"], auto_approve=True)
        after = lane_of(ev2)
        print("before publish: Lane %s   after publish: Lane %s   corpus now %s runbooks" % (before, after, corpus))
        if not (before == "C" and after == "B"):
            failures.append("flywheel did not move the ticket from Lane C to Lane B")

        # --- audit trail ---
        audit = (await client.get(BASE + "/api/audit")).json()
        print("\naudit entries: %d" % len(audit))
        if not audit:
            failures.append("audit log is empty")

    print()
    if failures:
        print("FAILED:")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("ALL CHECKS PASSED")


asyncio.run(main())
