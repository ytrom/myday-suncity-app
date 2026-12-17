"""MyDay's own error pages, instead of Django's bare "Server Error (500)".

The usual cause is the Sun City database (VM 102) refusing new connections when it's full
("remaining connection slots are reserved"): then MyDay says it's busy and tries again by
itself. These pages are drawn without the request, so they never touch a database."""
import sys

from django.db import DatabaseError, InterfaceError, OperationalError
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.http import url_has_allowed_host_and_scheme

from myday_project.version import VERSION

RETRY_SECONDS = 10


def _database_down(exc):
    while exc is not None:
        if isinstance(exc, (OperationalError, InterfaceError)):
            return True
        if isinstance(exc, DatabaseError) and "connection" in str(exc).lower():
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def server_error(request):
    exc = sys.exc_info()[1]
    busy = _database_down(exc)
    path = request.get_full_path() if request.method == "GET" else "/myday"
    if not url_has_allowed_host_and_scheme(path, allowed_hosts=None) or not path.startswith("/"):
        path = "/myday"
    status = 503 if busy else 500
    if request.headers.get("HX-Request"):
        # A poll or a button: HTMX leaves the screen as it is on an error and tries again.
        return HttpResponse(status=status)
    html = render_to_string("core/busy.html", {"busy": busy, "retry": RETRY_SECONDS, "path": path,
                                               "version": VERSION})
    resp = HttpResponse(html, status=status)
    if busy:
        resp["Retry-After"] = str(RETRY_SECONDS)
    return resp
