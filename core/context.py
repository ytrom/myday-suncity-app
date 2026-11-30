from functools import cached_property

from django.conf import settings
from django.utils import timezone

from myday_project.version import VERSION

from . import services


class TabCounts:
    """Counts for the tab cards, worked out only if a template asks for them."""

    def __init__(self, request):
        self.request = request
        self.user = request.staff

    @cached_property
    def tasks_to_do(self):
        return sum(1 for t in services.tasks_for(self.user, self.request.session) if not t.done)

    @cached_property
    def clock(self):
        return services.clock_status(self.user)

    @property
    def clocked_on(self):
        return self.clock[0]

    @property
    def on_since(self):
        return self.clock[1]

    @property
    def on_site(self):
        return self.clock[2]

    @cached_property
    def shifts_to_confirm(self):
        overlay = self.request.session.get("test_overlay", {}).get("confirmed", [])
        return sum(1 for a in services.upcoming_roster(self.user) if not a.confirmed and a.id not in overlay)

    @cached_property
    def leave_pending(self):
        return sum(1 for r in services.leave_for(self.user) if (r.status or "").lower() == "pending")

    @cached_property
    def unread_messages(self):
        return sum(1 for n in services.messages_for(self.user, self.request.session) if n.unread)


def _tel(number):
    """(07) 5443 2580 -> +61754432580 for a tel: link (Australian numbers; anything else is dialled as typed)."""
    digits = "".join(c for c in number if c.isdigit() or c == "+")
    if digits.startswith("0") and len(digits) == 10:
        return "+61" + digits[1:]
    return digits


def myday(request):
    staff = getattr(request, "staff", None)
    return {
        "staff": staff,
        "today": timezone.localdate(),
        "counts": TabCounts(request) if staff else None,
        "writes_enabled": settings.WRITES_ENABLED,
        "clock_writes_enabled": settings.CLOCK_WRITES_ENABLED,
        "leave_writes_enabled": settings.LEAVE_WRITES_ENABLED,
        "tools": services.lane_tools(staff),
        "manager": services.is_manager(staff),
        "event_tools": settings.EVENT_TOOLS_ENABLED,
        "venue_phone": settings.VENUE_PHONE,
        "venue_tel": _tel(settings.VENUE_PHONE),
        "work_page": services.has_work_page(staff),
        "version": VERSION,
        "identity_test_mode": getattr(request, "identity_test_mode", False),
    }
