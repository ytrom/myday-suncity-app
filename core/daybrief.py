"""Day Brief (Morty, 29 Dec 2026): Venue Today shows the morning brief for the person's job.

The brief is written on Mission Control's server each morning (and refreshed through the day) by the Day Brief
agent, from Vensoft bookings, leagues and the roster. MyDay asks Mission Control's /api/day-brief on the venue
network for it (the phone never reaches Mission Control directly). Read only.
Three staff versions: control, tech, cafe. Morty's own version (his tasks and takings) is never served here.
"""
import json
import urllib.error
import urllib.request

from django.conf import settings

from . import services

TIMEOUT = 8
KINDS = ("control", "tech", "cafe")
LABELS = {"control": "Control", "tech": "Tech", "cafe": "Cafe"}


class BriefError(Exception):
    """Mission Control couldn't be reached, or has no brief yet. The message is safe to show staff."""


def kind_for(user):
    """Which brief this person sees first, by their Vensoft role: techs get Tech, kitchen/cafe roles get Cafe,
    everyone else Control. They can switch to the others on the page."""
    roles = services.vensoft_roles(user) if user else set()
    if roles & set(settings.TECH_ROLES):
        return "tech"
    if roles & set(settings.CAFE_ROLES):
        return "cafe"
    return "control"


def fetch(kind):
    if kind not in KINDS:
        raise BriefError("There's no brief by that name.")
    url = f"{settings.MC_URL.rstrip('/')}/api/day-brief?who={kind}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise BriefError("Today's brief isn't ready yet. It comes out at 7:15am.") from exc
        raise BriefError(f"Mission Control said no ({exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise BriefError("Can't reach Mission Control right now. Try again in a moment.") from exc
    return {"text": data.get("text") or "", "updated": data.get("updated") or "", "stale": bool(data.get("stale"))}
