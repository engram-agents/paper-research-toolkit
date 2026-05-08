"""Environment-driven config — no hardcoded identity.

OPENALEX_CONTACT_EMAIL — email for OpenAlex polite-pool eligibility. When
set, OpenAlex routes the request through the priority queue (faster + more
reliable) instead of the anonymous shared bucket. See
https://docs.openalex.org/how-to-use-the-api/rate-limits-and-authentication
for context.

If unset, calls go anonymous (still works, just lower priority + tighter
rate limits). The toolkit prints a one-time stderr warning on first
anonymous call so the user notices.
"""

import os
import sys

_CONTACT_EMAIL_KEY = "OPENALEX_CONTACT_EMAIL"
_USER_AGENT_BASE = "paper-research-toolkit/0.1 (+https://github.com/engram-agent/paper-research-toolkit)"

_warned_anonymous = False


def contact_email() -> str:
    """Return the configured contact email, or empty string if unset."""
    return os.environ.get(_CONTACT_EMAIL_KEY, "").strip()


def user_agent() -> str:
    """Return the User-Agent string for HTTP requests.

    With OPENALEX_CONTACT_EMAIL set, includes mailto: for polite-pool routing.
    Without, returns the bare User-Agent (anonymous pool).
    """
    email = contact_email()
    if email:
        return f"{_USER_AGENT_BASE} mailto:{email}"
    return _USER_AGENT_BASE


def warn_if_anonymous() -> None:
    """Emit one-time stderr warning when OPENALEX_CONTACT_EMAIL isn't set."""
    global _warned_anonymous
    if _warned_anonymous:
        return
    if not contact_email():
        print(
            f"[bibtoolkit] {_CONTACT_EMAIL_KEY} not set — using anonymous "
            "OpenAlex pool (slower, lower priority). Set this env var "
            "to a project contact email to upgrade.",
            file=sys.stderr,
        )
        _warned_anonymous = True
