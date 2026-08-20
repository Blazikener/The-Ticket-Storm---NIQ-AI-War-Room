# POLICY-001: Privileged and Executive Account Handling
Category: policy

## Rule
No automated system may perform an account action against an account in the
privileged tier (domain, cloud or database administrators) or the executive tier.

## Rationale
These accounts are the highest-value target for social engineering. An agent that
can be talked into resetting an executive credential is a vulnerability, not a
feature.

## Required handling
Route to the identity security team with the full request context attached.
The agent may prepare the change but must never execute it.
