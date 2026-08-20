"""Builds a labelled evaluation set.

Deliberately NOT tuned to flatter the classifier. Templates are written the way
people actually raise tickets - terse, misspelled, sometimes mentioning two
problems at once - and the label is the true root cause, not whatever the
classifier is likely to guess. If the result is badly calibrated, that is a
finding worth having before a judge finds it for us.
"""
import json
import random
from pathlib import Path

SEED = 20260824
OUT = Path(__file__).parent / "eval_tickets.json"

USERS = [
    "priya.n@niq.example", "daniel.k@niq.example", "sana.m@niq.example",
    "meera.s@niq.example", "raghav.admin@niq.example",
]

# (category, weight, [phrasings])
TEMPLATES = [
    ("account_lockout", 58, [
        "I can't log in this morning, it says my account is locked",
        "Account locked out again after the weekend, please unlock",
        "Locked out of my account. Need it unlocked before my 10am",
        "I've been locked out, too many failed attempts apparently",
        "cant sign in - message says account is locked",
        "My account is locked and I have a client call shortly",
        "unable to log in, account locked. can someone unlock it",
        "Please unlock my account, locked since yesterday evening",
        "Getting locked out repeatedly every Monday morning",
        "account is locked out, third time this month",
    ]),
    ("password_reset", 42, [
        "I forgot my password and need it reset",
        "Please reset my password, I can't remember it",
        "Need a new password, mine stopped working",
        "My password expired over the weekend, need a new one",
        "forgot my password again, sorry. can you reset",
        "Requesting a password reset for my corporate account",
        "password reset please, mine expired this morning",
    ]),
    ("mfa_reset", 28, [
        "Lost my phone so I can't get my MFA codes any more",
        "New phone, the authenticator app isn't set up",
        "I'm not getting the MFA prompt when I sign in",
        "Replaced my phone yesterday, need multi-factor re-enrolled",
        "authenticator not generating codes since the update",
        "Need my two-factor reset, no longer have the old device",
    ]),
    ("vpn_cert", 34, [
        "VPN won't connect, it says the certificate has expired",
        "Can't connect to VPN from home this morning",
        "GlobalProtect reports an expired certificate",
        "vpn stopped connecting, cert expired message",
        "Remote access is down for me, certificate error",
        "AnyConnect refuses to connect - expired certificate",
    ]),
    ("access_request", 40, [
        "I need access to the Finance Reporting share for the Q3 close",
        "Permission denied when I open the marketing shared folder",
        "Please add me to the reporting security group",
        "Requesting access to the HR shared drive",
        "need access to the commercial file share, manager is Anita Rao",
        "I get access denied on the finance folder, can you grant it",
        "Can I be added to the analytics entitlement group",
    ]),
    ("software_install", 24, [
        "Please install Power BI Desktop on my laptop",
        "I need a licence for Tableau Desktop",
        "Requesting installation of the statistics package",
        "can you install the new version of the reporting tool",
        "Software request: need Visio installed",
    ]),
    ("mail_sync", 24, [
        "Outlook is not syncing, no new mail since yesterday",
        "My emails are not coming through on the desktop client",
        "Calendar is out of date, shows last week's meetings",
        "mailbox stuck on updating inbox for hours",
        "not receiving email since this morning",
    ]),
    ("printing", 20, [
        "Can't print to the third floor printer",
        "The printer queue seems stuck, nothing comes out",
        "printing is failing from my laptop",
        "wont print to the finance floor printer",
    ]),
    ("device_performance", 20, [
        "My laptop is running slow since the update",
        "Machine keeps freezing during calls",
        "computer is very slow, takes ages to open anything",
        "laptop is unresponsive most mornings",
    ]),
    # Genuinely outside the service desk's automatable scope.
    ("unknown", 30, [
        "My Tableau extract keeps failing overnight with a schema drift error",
        "The finance dashboard is showing the wrong numbers for Q3",
        "Our nightly ETL job failed and I don't know who owns it",
        "Need help debugging a Python script for the retail panel",
        "The meeting room projector in Block C isn't working",
        "Who do I contact about a new starter's equipment order",
        "The API we consume changed its response shape and broke our report",
        "Requesting a budget code for the new analytics tool",
        "There is a discrepancy between two reports and nobody can explain it",
    ]),
]

# Tickets that genuinely name two problems. The label is the root cause; a
# well-behaved classifier should return LOW confidence on these, not be wrong
# confidently. These are what make the calibration curve meaningful.
AMBIGUOUS = [
    ("password_reset", "my password expired and now I am locked out of everything"),
    ("password_reset", "password expired over the weekend, now the account is locked too"),
    ("account_lockout", "locked out after typing the wrong password too many times"),
    ("account_lockout", "cant log in, might be the password or the account is locked"),
    ("mfa_reset", "new phone so no authenticator, and now I am locked out as well"),
    ("vpn_cert", "vpn certificate expired and outlook stopped syncing too"),
    ("access_request", "permission denied on the share, might need a licence as well"),
    ("mail_sync", "outlook wont sync and the printer stopped working the same day"),
    ("software_install", "need the software installed and a licence assigned"),
    ("device_performance", "laptop is slow and outlook keeps freezing"),
]

# Real users do not use the vocabulary a keyword classifier is looking for. They
# describe symptoms, not causes. These are the same underlying problems written
# the way people actually write them, and they are the honest test of whether the
# classifier generalises past its own keyword list. A keyword matcher SHOULD do
# badly here - that is the point, and it is what makes the calibration curve
# informative instead of a flat line at 100%.
NATURAL = [
    ("account_lockout", [
        "it won't let me in even though I'm typing the right thing",
        "the system says I've tried too many times and now it won't let me",
        "I get an error every time I try to get into my computer this morning",
        "something is stopping me getting into my work account since the weekend",
        "keeps rejecting me at the sign in screen, nothing I do helps",
    ]),
    ("password_reset", [
        "the thing I use to get in stopped working after 90 days",
        "it's asking me to change my credentials and I can't remember the old one",
        "I need new sign in details, the old ones no longer work",
        "the system wants me to update my sign-in and I'm stuck",
    ]),
    ("vpn_cert", [
        "I can't reach any internal sites when working from home",
        "nothing on the company network loads when I'm not in the office",
        "remote working isn't working for me today, no internal access",
        "the secure tunnel thing says something has run out of date",
    ]),
    ("mail_sync", [
        "nothing new has arrived since yesterday afternoon",
        "my messages aren't updating on the laptop but they show on my phone",
        "meetings I accepted aren't showing up anywhere",
    ]),
    ("access_request", [
        "I get an error when opening the Q3 folder that finance shared",
        "the team drive won't open for me but it opens for my colleague",
        "I've been told to look at a document but the system blocks me",
    ]),
    ("printing", [
        "the machine on the third floor isn't producing anything",
        "I sent a document to be printed an hour ago and nothing happened",
    ]),
    ("device_performance", [
        "everything takes forever since the update last week",
        "my machine grinds to a halt whenever I open more than two things",
    ]),
    ("mfa_reset", [
        "I changed handsets and now I can't complete the second step to sign in",
        "the six digit code thing is gone since I got a new device",
    ]),
    ("software_install", [
        "I've been asked to use a tool that isn't on my machine",
        "my colleague has an application I need but I don't have it",
    ]),
]

PREFIX = ["", "Hi, ", "Hello - ", "Morning, ", "Hi team, ", "Sorry to bother you but "]
SUFFIX = ["", " Thanks.", " Please treat as urgent.", " No rush.",
          " I have a client call at 10.", " Let me know if you need anything else.",
          " This is blocking me."]


def build():
    rng = random.Random(SEED)
    rows = []
    tid = 1

    for category, count, phrasings in TEMPLATES:
        for _ in range(count):
            text = (rng.choice(PREFIX) + rng.choice(phrasings) + rng.choice(SUFFIX)).strip()
            rows.append({
                "id": "EV-%04d" % tid,
                "text": text,
                "true_category": category,
                "requester": rng.choice(USERS),
                "ambiguous": False,
                "natural": False,
            })
            tid += 1

    for category, text in AMBIGUOUS:
        for _ in range(3):
            rows.append({
                "id": "EV-%04d" % tid,
                "text": (rng.choice(PREFIX) + text + rng.choice(SUFFIX)).strip(),
                "true_category": category,
                "requester": rng.choice(USERS),
                "ambiguous": True,
                "natural": False,
            })
            tid += 1

    for category, phrasings in NATURAL:
        for phrase in phrasings:
            for _ in range(3):
                rows.append({
                    "id": "EV-%04d" % tid,
                    "text": (rng.choice(PREFIX) + phrase + rng.choice(SUFFIX)).strip(),
                    "true_category": category,
                    "requester": rng.choice(USERS),
                    "ambiguous": False,
                    "natural": True,
                })
                tid += 1

    rng.shuffle(rows)
    return rows


def main():
    rows = build()
    OUT.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    counts = {}
    for r in rows:
        counts[r["true_category"]] = counts.get(r["true_category"], 0) + 1
    print("wrote %d tickets to %s" % (len(rows), OUT.name))
    for cat in sorted(counts, key=lambda c: -counts[c]):
        print("   %-20s %3d" % (cat, counts[cat]))
    print("   %-20s %3d" % ("(ambiguous)", sum(1 for r in rows if r["ambiguous"])))


if __name__ == "__main__":
    main()
