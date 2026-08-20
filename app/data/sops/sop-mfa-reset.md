# SOP-103: MFA Device Reset
Category: mfa_reset
Applies to: standard corporate accounts

## Symptoms
Lost phone, new phone, "authenticator not generating codes", "no MFA prompt".

## Resolution
1. Verify identity through the manager, not through the requester's own channel.
   A lost-device request is the single most common social engineering vector.
2. Revoke existing MFA registrations in IdentityHub.
3. Send an enrolment link to the user's manager to forward in person.

## Reversibility
Reversible, but re-enrolment is user-visible friction.

## Autonomy
Assisted only. Requires a human approval step.
