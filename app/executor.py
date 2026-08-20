"""Action layer.

Where a modern API exists we would call it. Here the agent drives the admin
console's own interface with Playwright - which is what covers the bespoke
internal tooling an API-only integration cannot reach.

Run with HEADLESS=false so the room watches the browser do it.
"""
import asyncio
import base64

from playwright.async_api import async_playwright

from . import config, store


async def _frame(page, emit, caption):
    """Stream what the browser is looking at into the console UI.

    Headed Chromium needs an interactive desktop and a working side-by-side
    assembly, neither of which is guaranteed on a venue machine. Streaming
    frames from a headless browser is strictly more robust, and on a projector
    it reads better - the browser appears inside the app instead of as a
    separate window somebody has to find and position.
    """
    try:
        shot = await page.screenshot(type="jpeg", quality=58)
        await emit("frame",
                   image=base64.b64encode(shot).decode("ascii"),
                   caption=caption)
    except Exception:
        pass  # a missing frame must never break a resolution


async def _highlight(page, selector):
    """Ring the element we are about to click so the room can follow along."""
    try:
        await page.eval_on_selector(selector, """el => {
            el.style.outline = '3px solid #C0392B';
            el.style.outlineOffset = '2px';
            el.scrollIntoView({block:'center'});
        }""")
    except Exception:
        pass

_pw = None
_browser = None
_page = None
_lock = asyncio.Lock()

SELECTOR_FOR = {
    "unlock":         'button[data-action="unlock"][data-email="{email}"]',
    "reset_password": 'button[data-action="reset_password"][data-email="{email}"]',
    "reissue_cert":   'button[data-action="reissue_cert"][data-email="{email}"]',
    "add_group":      'button[data-action="add_group"][data-email="{email}"]',
    "lock":           'button[data-action="lock"][data-email="{email}"]',
    "clear_password": 'button[data-action="clear_password"][data-email="{email}"]',
    "revoke_cert":    'button[data-action="revoke_cert"][data-email="{email}"]',
    "remove_group":   'button[data-action="remove_group"][data-email="{email}"]',
}

# The compensating transaction for each action. An action with no entry here is
# not reversible and must never reach Lane A - agent.ACTIONS enforces that, and
# tests/test_policy.py asserts the two tables agree.
COMPENSATOR = {
    "unlock":         "lock",
    "reset_password": "clear_password",
    "reissue_cert":   "revoke_cert",
    "add_group":      "remove_group",
}


async def _get_page():
    global _pw, _browser, _page
    if _page is not None and not _page.is_closed():
        return _page
    _pw = await async_playwright().start()
    _browser = await _pw.chromium.launch(
        headless=config.HEADLESS,
        args=["--window-size=1180,780", "--window-position=80,60"],
    )
    ctx = await _browser.new_context(viewport={"width": 1180, "height": 720})
    _page = await ctx.new_page()
    return _page


async def shutdown():
    global _pw, _browser, _page
    try:
        if _browser is not None:
            await _browser.close()
        if _pw is not None:
            await _pw.stop()
    except Exception:
        pass
    _pw = _browser = _page = None


async def execute(action, email, emit, lane, sop_name="", group=None):
    """Drive the console UI, then verify the state actually changed."""
    async with _lock:
        # Snapshot the values we verify against. dict() is shallow, so the group
        # list would otherwise be the same object we are watching for a change.
        before = dict(store.USERS.get(email, {}))
        before_group_count = len(store.USERS.get(email, {}).get("groups", []))
        await emit("action", text="Opening IdentityHub as the service agent identity")
        page = await _get_page()
        await page.goto(config.BASE_URL + "/console", wait_until="domcontentloaded")
        await page.wait_for_selector('[data-row="%s"]' % email, timeout=10000)
        await _frame(page, emit, "IdentityHub open, signed in as agent@svc")

        await emit("action", text="Located %s in the directory" % email)
        sel = SELECTOR_FOR[action].format(email=email)
        await page.wait_for_selector(sel, timeout=10000)
        await _highlight(page, sel)
        await _frame(page, emit, "Found %s — about to %s" % (email, action.replace("_", " ")))

        await page.hover(sel)
        await asyncio.sleep(0.35)   # human-visible pause, purely so the room can follow
        await emit("action", text="Performing: %s" % action.replace("_", " "))
        await page.click(sel)
        await asyncio.sleep(0.45)
        await _frame(page, emit, "Action performed")

        # Verify against directory state rather than trusting that the click worked.
        ok = False
        for _ in range(25):
            await asyncio.sleep(0.15)
            after = store.USERS.get(email, {})
            if action == "unlock":
                ok = after.get("status") == "Active"
            elif action == "reissue_cert":
                ok = after.get("cert_valid") is True
            elif action == "reset_password":
                ok = after.get("temp_password_set") is True
            elif action == "add_group":
                ok = len(after.get("groups", [])) > before_group_count
            if ok:
                break

        outcome = "success" if ok else "failed-verification"
        entry = store.audit(
            action=action,
            target=email,
            actor="agent@svc (least privilege)",
            outcome=outcome,
            sop=sop_name,
            lane=lane,
            reversible=action in COMPENSATOR,
            undo=COMPENSATOR.get(action),
            detail="before status=%s, after status=%s" % (
                before.get("status"), store.USERS.get(email, {}).get("status")),
        )
        try:
            await page.reload(wait_until="domcontentloaded")
            await page.wait_for_selector('[data-row="%s"]' % email, timeout=5000)
            await _frame(page, emit, "Directory re-read: %s" % outcome)
        except Exception:
            pass

        await emit("action", text="Verified against directory state: %s" % outcome)
        return {"ok": ok, "outcome": outcome, "audit_id": entry["id"]}


async def rollback(entry_id, emit, actor="human operator"):
    """Run the compensating transaction recorded against an audit entry.

    Rollback goes through the same interface as the original action - it is not
    a privileged back door that edits state directly. And it appends rather than
    rewrites: the original entry keeps its outcome and gains an `undone` flag.
    """
    entry = store.find_audit(entry_id)
    if entry is None:
        return {"ok": False, "error": "no such audit entry"}
    if entry.get("undone"):
        return {"ok": False, "error": "already rolled back"}

    compensator = entry.get("undo")
    if not compensator or compensator not in SELECTOR_FOR:
        return {"ok": False, "error": "this action has no compensating transaction"}

    email = entry["target"]
    async with _lock:
        await emit("action", text="Rolling back: %s" % compensator.replace("_", " "))
        page = await _get_page()
        await page.goto(config.BASE_URL + "/console", wait_until="domcontentloaded")
        await page.wait_for_selector('[data-row="%s"]' % email, timeout=10000)

        selector = SELECTOR_FOR[compensator].format(email=email)
        await page.wait_for_selector(selector, timeout=10000)
        await _highlight(page, selector)
        await _frame(page, emit, "Undoing: %s on %s" % (compensator.replace("_", " "), email))
        await page.click(selector)
        await asyncio.sleep(0.5)

        try:
            await page.reload(wait_until="domcontentloaded")
            await page.wait_for_selector('[data-row="%s"]' % email, timeout=5000)
            await _frame(page, emit, "Rolled back — directory re-read")
        except Exception:
            pass

    store.mark_undone(entry_id, actor)
    store.audit(action=compensator, target=email, actor=actor, outcome="rolled-back",
                lane=entry.get("lane", ""), sop=entry.get("sop", ""), reversible=False,
                detail="compensating transaction for audit entry %s" % entry_id)
    await emit("action", text="Rollback recorded against entry %s" % entry_id)
    return {"ok": True, "compensator": compensator}
