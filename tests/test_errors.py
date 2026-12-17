from unittest import mock

from django.db import OperationalError
from django.test import Client

from tests.test_myday import Base

FULL = OperationalError('connection to server at "192.168.0.252" failed: FATAL:  remaining connection '
                        "slots are reserved for non-replication superuser connections")


class ErrorPageTests(Base):
    def setUp(self):
        super().setUp()
        self.client = Client(raise_request_exception=False)

    def test_database_full_shows_busy_page_that_retries(self):
        with self.signed_in(), mock.patch("core.services.staff_for_email", side_effect=FULL):
            resp = self.client.get("/mechanic")
        self.assertEqual(resp.status_code, 503)
        self.assertContains(resp, "Vensoft is busy", status_code=503)
        self.assertContains(resp, 'href="/mechanic"', status_code=503)
        self.assertContains(resp, "location.reload()", status_code=503)
        self.assertEqual(resp["Retry-After"], "10")

    def test_htmx_poll_gets_bare_status(self):
        with self.signed_in(), mock.patch("core.services.staff_for_email", side_effect=FULL):
            resp = self.client.get("/mechanic/calls", HTTP_HX_REQUEST="true")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.content, b"")

    def test_other_errors_get_styled_page(self):
        with self.signed_in(), mock.patch("core.services.staff_for_email", side_effect=ValueError("boom")):
            resp = self.client.get("/myday")
        self.assertEqual(resp.status_code, 500)
        self.assertContains(resp, "Something went wrong", status_code=500)
        self.assertNotContains(resp, "location.reload()", status_code=500)
