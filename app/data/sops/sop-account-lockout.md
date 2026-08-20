# SOP-101: Account Lockout After Repeated Failed Sign-In
Category: account_lockout
Applies to: all standard corporate accounts (excludes privileged and executive tiers)

## Symptoms
User reports "account locked", "can't sign in", "locked out", typically after a
weekend, a password change, or a phone that kept retrying a cached credential.

## Cause
Entra ID smart lockout triggers after 10 failed attempts inside 60 seconds.
Roughly 70% of Monday lockouts are a stale credential on a mobile device.

## Resolution
1. Verify identity out-of-band. Do NOT accept the request channel as proof.
2. Confirm the account is not in the privileged or executive tier (see POLICY-001).
3. Unlock the account in IdentityHub.
4. Tell the user to remove and re-add the corporate mail account on mobile,
   which is what is usually re-locking them.

## Reversibility
Fully reversible. Re-locking an account is a single action.

## Autonomy
Eligible for autonomous resolution once the category clears shadow mode.
