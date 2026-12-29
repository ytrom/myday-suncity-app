from datetime import time, timedelta
from unittest import mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth.hashers import make_password
from django.test import TestCase, override_settings
from django.utils import timezone

from bc.models import (
    BowlNote,
    BowlNoteAck,
    LeaveRequest,
    Membership,
    Shift,
    ShiftAssignment,
    TechTask,
    TechTaskAssignee,
    TimeEntry,
    User,
)
from core.models import SiteCheck

VENUE = {"lat": "-26.6721", "lng": "153.1061"}
FAR_AWAY = {"lat": "-27.4698", "lng": "153.0251"}  # Brisbane CBD


class Base(TestCase):
    databases = {"default", "bowlcontrol"}

    def setUp(self):
        self.sam = User.objects.create(
            email="sam@suncitytenpin.com.au", first_name="Sam", last_name="Mason",
            is_active=True, is_staff=True,
        )
        Membership.objects.create(user=self.sam, role="staff", pin_hash=make_password("1234"), bowl_id=1)

    def signed_in(self, email="sam@suncitytenpin.com.au"):
        return override_settings(DEV_USER_EMAIL=email)

    def unlock(self, pin="1234"):
        return self.client.post("/unlock", {"pin": pin})


class IdentityTests(Base):
    def test_no_identity_is_refused(self):
        self.assertEqual(self.client.get("/myday").status_code, 403)

    def test_unknown_email_is_refused(self):
        with self.signed_in("stranger@example.com"):
            resp = self.client.get("/myday")
        self.assertEqual(resp.status_code, 403)
        self.assertContains(resp, "not on the staff list", status_code=403)

    def test_refused_page_offers_sign_out(self):
        with self.signed_in("morty@other.example"):
            resp = self.client.get("/myday")
        self.assertContains(resp, "morty@other.example", status_code=403)
        self.assertContains(resp, 'href="/signout"', status_code=403)

    def test_signout_is_open_even_when_refused(self):
        with self.signed_in("morty@other.example"), override_settings(CF_ACCESS_TEAM_DOMAIN="team.cloudflareaccess.com"):
            resp = self.client.get("/signout")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "https://team.cloudflareaccess.com/cdn-cgi/access/logout")
        self.assertEqual(resp.cookies["CF_Authorization"]["max-age"], 0)

    def test_other_email_alias_opens_myday_as_the_person(self):
        from django.core.management import call_command
        call_command("email_alias", "Sam@Other.example", "sam@suncitytenpin.com.au")
        with self.signed_in("sam@other.example"):
            resp = self.client.get("/myday")
        self.assertEqual(resp.status_code, 302)  # to the PIN pad as Sam
        self.assertTrue(resp["Location"].startswith("/unlock"))

    def test_inactive_staff_is_refused(self):
        User.objects.filter(id=self.sam.id).update(is_active=False)
        with self.signed_in():
            self.assertEqual(self.client.get("/myday").status_code, 403)

    def test_test_user_is_ignored_for_requests_through_cloudflare(self):
        with self.signed_in():
            resp = self.client.get("/myday", HTTP_CF_RAY="abc123-SYD")
        self.assertEqual(resp.status_code, 403)

    def test_health_needs_no_sign_in(self):
        from myday_project.version import VERSION
        self.assertEqual(self.client.get("/healthz").json(), {"ok": True, "version": VERSION})

    def test_version_in_header(self):
        from myday_project.version import VERSION
        with self.signed_in():
            self.unlock()
            self.assertContains(self.client.get("/myday"), f"v{VERSION}")


@override_settings(CF_ACCESS_TEAM_DOMAIN="suncity.cloudflareaccess.com", CF_ACCESS_AUD="aud-123")
class CloudflareTokenTests(Base):
    def setUp(self):
        super().setUp()
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        signing_key = mock.Mock(key=self.key.public_key())
        client = mock.Mock(get_signing_key_from_jwt=mock.Mock(return_value=signing_key))
        patcher = mock.patch("core.middleware._jwks_client", return_value=client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def token(self, **overrides):
        claims = {
            "email": "sam@suncitytenpin.com.au",
            "aud": ["aud-123"],
            "iss": "https://suncity.cloudflareaccess.com",
            "exp": timezone.now() + timedelta(minutes=5),
        }
        claims.update(overrides)
        return jwt.encode(claims, self.key, algorithm="RS256")

    def test_valid_token_reaches_pin_lock(self):
        resp = self.client.get("/myday", HTTP_CF_ACCESS_JWT_ASSERTION=self.token())
        self.assertRedirects(resp, "/unlock", fetch_redirect_response=False)

    def test_wrong_audience_is_refused(self):
        resp = self.client.get("/myday", HTTP_CF_ACCESS_JWT_ASSERTION=self.token(aud=["other-app"]))
        self.assertEqual(resp.status_code, 403)

    def test_expired_token_is_refused(self):
        token = self.token(exp=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get("/myday", HTTP_CF_ACCESS_JWT_ASSERTION=token).status_code, 403)

    def test_test_user_setting_is_ignored_once_cloudflare_is_configured(self):
        with self.signed_in():
            self.assertEqual(self.client.get("/myday").status_code, 403)


class PinLockTests(Base):
    def test_app_opens_on_pin_pad(self):
        with self.signed_in():
            resp = self.client.get("/myday")
            self.assertRedirects(resp, "/unlock", fetch_redirect_response=False)
            self.assertContains(self.client.get("/unlock"), "Welcome back, Sam")

    def test_right_pin_opens_app(self):
        with self.signed_in():
            self.assertRedirects(self.unlock(), "/myday", fetch_redirect_response=False)
            resp = self.client.get("/myday")
        self.assertContains(resp, "Sam")
        self.assertContains(resp, "Log on")

    def test_wrong_pin_is_refused(self):
        with self.signed_in():
            resp = self.unlock("9999")
            self.assertContains(resp, "PIN didn", status_code=400)
            self.assertRedirects(self.client.get("/myday"), "/unlock", fetch_redirect_response=False)

    def test_lockout_after_too_many_tries(self):
        with self.signed_in():
            for _ in range(5):
                self.unlock("0000")
            resp = self.unlock("1234")
        self.assertContains(resp, "Too many tries", status_code=400)

    def test_locks_again_after_idle(self):
        with self.signed_in():
            self.unlock()
            session = self.client.session
            session["unlocked_until"] = timezone.now().timestamp() - 1
            session.save()
            self.assertRedirects(self.client.get("/myday"), "/unlock", fetch_redirect_response=False)

    def test_back_to_the_page_asked_for_after_the_pin(self):
        with self.signed_in():
            self.assertRedirects(self.client.get("/roster"), "/unlock", fetch_redirect_response=False)
            self.assertRedirects(self.unlock(), "/roster", fetch_redirect_response=False)
            session = self.client.session
            session["unlocked_until"] = timezone.now().timestamp() - 1
            session.save()
            # a form sent after the lock goes back to the page it was on
            self.client.post("/mechanic/7/fixed", {"issue": "7"}, HTTP_REFERER="http://testserver/mechanic/7/fixed?issue=10")
            self.assertRedirects(self.unlock(), "/mechanic/7/fixed?issue=10", fetch_redirect_response=False)
            self.client.post("/lock")
            session = self.client.session
            session["after_unlock"] = "//evil.example/"
            session.save()
            self.assertRedirects(self.unlock(), "/myday", fetch_redirect_response=False)

    @override_settings(PIN_IDLE_MINUTES=10, TOOL_PIN_IDLE_MINUTES=720, MECHANIC_ENABLED=True)
    def test_mechanics_stay_unlocked_for_a_shift(self):
        from core import services
        with self.signed_in():
            self.unlock()
            left = self.client.session["unlocked_until"] - timezone.now().timestamp()
            self.assertLess(left, 11 * 60)
            services.set_mechanic(self.sam, True)
            self.client.get("/myday")
            left = self.client.session["unlocked_until"] - timezone.now().timestamp()
            self.assertGreater(left, 700 * 60)

    def test_htmx_requests_are_sent_to_pin_pad_too(self):
        with self.signed_in():
            resp = self.client.get("/roster", HTTP_HX_REQUEST="true")
        self.assertEqual(resp["HX-Redirect"], "/unlock")


@override_settings(LOCATION_CHECK_DEFAULT=True)
class ClockTests(Base):
    def setUp(self):
        super().setUp()
        self.ctx = self.signed_in()
        self.ctx.enable()
        self.addCleanup(self.ctx.disable)
        self.unlock()

    def test_log_on_needs_the_pin(self):
        resp = self.client.post("/clock/on", {"pin": "1111", **VENUE})
        self.assertContains(resp, "PIN didn")
        self.assertEqual(resp["HX-Retarget"], "#shift-actions")
        self.assertFalse(SiteCheck.objects.exists())

    def test_on_site_log_on_in_test_mode_saves_nothing_to_vensoft(self):
        resp = self.client.post("/clock/on", {"pin": "1234", **VENUE})
        self.assertEqual(resp["HX-Redirect"], "/myday")
        page = self.client.get("/myday")
        self.assertContains(page, "Finish shift")
        self.assertContains(page, "On since")
        self.assertNotContains(page, ">\n        Log on")
        self.assertEqual(TimeEntry.objects.count(), 0)
        check = SiteCheck.objects.get()
        self.assertTrue(check.on_site)
        self.assertEqual(check.reason, "")

    def test_venue_wifi_counts_as_on_site_without_location(self):
        self.client.post("/clock/on", {"pin": "1234"}, HTTP_CF_CONNECTING_IP="203.0.113.10")
        self.assertTrue(SiteCheck.objects.get().on_site)

    def test_blocked_location_counts_as_off_site(self):
        resp = self.client.post("/clock/on", {"pin": "1234"})
        self.assertContains(resp, "working off-site today")

    def test_off_site_log_on_asks_why_and_keeps_only_the_reason(self):
        resp = self.client.post("/clock/on", {"pin": "1234", **FAR_AWAY})
        self.assertContains(resp, "You're not at Sun City right now")
        self.assertFalse(SiteCheck.objects.exists())

        resp = self.client.post("/clock/on/offsite", {"reason": "Picking up stock"})
        self.assertEqual(resp["HX-Redirect"], "/myday")
        self.assertContains(self.client.get("/myday"), "off site")
        check = SiteCheck.objects.get()
        self.assertFalse(check.on_site)
        self.assertEqual(check.reason, "Picking up stock")
        stored = {f.name for f in SiteCheck._meta.get_fields()}
        self.assertFalse(stored & {"lat", "lng", "latitude", "longitude", "distance"})

    def test_off_site_answer_needs_a_recent_pin(self):
        resp = self.client.post("/clock/on/offsite", {"reason": "Sneaky"})
        self.assertContains(resp, "took too long")
        self.assertFalse(SiteCheck.objects.exists())

    @override_settings(CLOCK_WRITES_ENABLED=True)
    def test_log_on_and_off_write_the_login_clock_when_enabled(self):
        self.client.post("/clock/on", {"pin": "1234", **VENUE})
        entry = TimeEntry.objects.get()
        self.assertIsNone(entry.clock_out)
        self.assertEqual((entry.source, entry.payable_source, entry.note, entry.bowl_id), ("kiosk", "AUTO", "MyDay", 1))
        self.assertIsNone(entry.payable_minutes)
        self.assertNotContains(self.client.get("/myday"), "Practice only")

        TimeEntry.objects.filter(id=entry.id).update(clock_in=timezone.now() - timedelta(hours=4, minutes=8))
        self.client.post("/clock/off", {"pin": "1234", **FAR_AWAY})
        self.client.post("/clock/off/offsite", {"reason": "Bank run"})
        entry.refresh_from_db()
        self.assertIsNotNone(entry.clock_out)
        self.assertEqual(entry.payable_minutes, 4 * 60 + 15)
        self.assertEqual(entry.note, "MyDay; Off site: Bank run")

    @override_settings(CLOCK_WRITES_ENABLED=True)
    def test_log_off_closes_a_login_clock_entry_but_not_a_locked_one(self):
        start = timezone.now() - timedelta(hours=2, minutes=6)
        entry = TimeEntry.objects.create(user=self.sam, bowl_id=1, clock_in=start, source="kiosk", note="",
                                         payable_source="AUTO", created_at=start, is_locked=False)
        self.assertContains(self.client.get("/myday"), "Finish shift")
        self.assertContains(self.client.get("/myday?finish=1"), "Enter your PIN to log off")
        self.client.post("/clock/off", {"pin": "1234", **VENUE})
        entry.refresh_from_db()
        self.assertEqual(entry.payable_minutes, 120)
        locked = TimeEntry.objects.create(user=self.sam, bowl_id=1, clock_in=start, source="kiosk", note="",
                                          payable_source="AUTO", created_at=start, is_locked=True)
        self.client.post("/clock/off", {"pin": "1234", **VENUE})
        locked.refresh_from_db()
        self.assertIsNone(locked.clock_out)

    def test_payable_minutes_round_to_quarter_hours(self):
        from core.services import payable_minutes
        t = timezone.now()
        for mins, want in [(0, 0), (7, 0), (8, 15), (22, 15), (23, 30), (247, 240), (248, 255)]:
            self.assertEqual(payable_minutes(t, t + timedelta(minutes=mins)), want, mins)


@override_settings(WORK_EMAILS=["sam@suncitytenpin.com.au"])
class TabTests(Base):
    def setUp(self):
        super().setUp()
        self.ctx = self.signed_in()
        self.ctx.enable()
        self.addCleanup(self.ctx.disable)
        self.unlock()
        now = timezone.now()
        self.task = TechTask.objects.create(title="Print league sheets", status="OPEN", created_at=now)
        TechTaskAssignee.objects.create(techtask=self.task, user=self.sam)
        other = User.objects.create(email="x@y.z", first_name="Alex", last_name="Lee", is_active=True, is_staff=True)
        hidden = TechTask.objects.create(title="Someone else's job", status="OPEN", created_at=now)
        TechTaskAssignee.objects.create(techtask=hidden, user=other)
        shift = Shift.objects.create(
            role="Front desk", date=timezone.localdate() + timedelta(days=1),
            start_time=time(9), end_time=time(15),
        )
        self.assignment = ShiftAssignment.objects.create(shift=shift, user=self.sam, confirmed=False)
        self.note = BowlNote.objects.create(
            title="League night starts 6:30", note="Sheets out by 6.", target_all_staff=True,
            requires_ack=True, publish_at=now - timedelta(hours=1),
        )
        BowlNote.objects.create(
            title="Expired", note="Old", target_all_staff=True, requires_ack=False,
            publish_at=now - timedelta(days=9), expires_at=now - timedelta(days=1),
        )

    def test_myday_shows_unread_banner_and_tasks_button(self):
        resp = self.client.get("/myday")
        self.assertContains(resp, "1 new staff message")
        self.assertContains(resp, "1 to do")  # on the Shift Tasks button
        self.assertContains(resp, "Practice only")
        self.assertContains(resp, "Event Tools")
        self.assertNotContains(resp, "Print league sheets")

    def test_venue_today_button(self):
        resp = self.client.get("/myday")
        self.assertContains(resp, "Venue Today")
        self.assertContains(resp, 'href="/venue"')
        from unittest import mock
        from core import daybrief
        with mock.patch.object(daybrief, "fetch", return_value={"text": "Control Day Brief: Tue 29 Dec\n- 10am Glasshouse, 48 ppl", "updated": "7:15am", "stale": False}) as f:
            page = self.client.get("/venue")
        f.assert_called_once_with("control")
        self.assertContains(page, "Glasshouse, 48 ppl")
        self.assertContains(page, "/venue?brief=tech")
        self.assertNotContains(page, "Cash Handling")

    def test_venue_today_brief_by_role_and_switch(self):
        from unittest import mock
        from core import daybrief
        Membership.objects.filter(user=self.sam).update(role="KITCHEN")
        with mock.patch.object(daybrief, "fetch", return_value={"text": "Cafe brief", "updated": "", "stale": False}) as f:
            self.client.get("/venue")
            f.assert_called_with("cafe")
            self.client.get("/venue?brief=tech")
            f.assert_called_with("tech")
            self.client.get("/venue?brief=me")   # Morty's own version is never asked for
            f.assert_called_with("control")
        with mock.patch.object(daybrief, "fetch", side_effect=daybrief.BriefError("Can't reach Mission Control right now.")):
            self.assertContains(self.client.get("/venue"), "reach Mission Control")

    def test_roster_shows_hours_worked_including_unrostered_days(self):
        day = timezone.localdate() - timedelta(days=3)
        start = timezone.make_aware(timezone.datetime.combine(day, time(10)))
        TimeEntry.objects.create(user=self.sam, bowl_id=1, clock_in=start, clock_out=start + timedelta(hours=4, minutes=8),
                                 source="kiosk", note="", payable_minutes=240, payable_source="AUTO",
                                 created_at=start, is_locked=False)
        from core.services import pay_week
        offset = 0 if day >= pay_week(0)[0] else -1
        resp = self.client.get(f"/roster?week={offset}")
        self.assertContains(resp, "Hours worked")
        self.assertContains(resp, "4h 00m · not rostered")
        self.assertContains(resp, "10:00 a.m. – 2:08 p.m.")

    def _worked_this_week(self):
        from core.services import pay_week
        start = timezone.make_aware(timezone.datetime.combine(pay_week(0)[0], time(10)))
        return TimeEntry.objects.create(user=self.sam, bowl_id=1, clock_in=start, clock_out=start + timedelta(hours=4),
                                        source="kiosk", note="", payable_minutes=240, payable_source="AUTO",
                                        created_at=start, is_locked=False)

    def test_confirm_each_shift_and_reconfirm_after_a_change(self):
        entry = self._worked_this_week()
        resp = self.client.get("/roster")
        self.assertContains(resp, f'hx-post="/hours/{entry.id}/confirm"')
        self.assertContains(self.client.post(f"/hours/{entry.id}/confirm"), "Confirmed")
        self.assertNotContains(self.client.get("/roster"), f'/hours/{entry.id}/confirm')
        TimeEntry.objects.filter(id=entry.id).update(payable_minutes=255)
        resp = self.client.get("/roster")
        self.assertContains(resp, "changed since you confirmed")
        self.assertContains(resp, f'/hours/{entry.id}/confirm')

    def test_confirm_while_still_logged_on_today(self):
        done = self._worked_this_week()
        now = timezone.now()
        TimeEntry.objects.create(user=self.sam, bowl_id=1, clock_in=now - timedelta(hours=1), source="kiosk", note="",
                                 payable_source="AUTO", created_at=now, is_locked=False)
        resp = self.client.get("/roster")
        self.assertContains(resp, "On now")
        self.assertContains(resp, f'/hours/{done.id}/confirm')

    def test_cannot_confirm_someone_elses_hours(self):
        other = User.objects.create(email="o@x.au", first_name="O", last_name="X", is_active=True, is_staff=True)
        start = timezone.now() - timedelta(hours=5)
        e = TimeEntry.objects.create(user=other, bowl_id=1, clock_in=start, clock_out=start + timedelta(hours=2),
                                     source="kiosk", note="", payable_source="AUTO", created_at=start, is_locked=False)
        self.assertEqual(self.client.post(f"/hours/{e.id}/confirm").status_code, 404)

    def test_query_needs_a_note(self):
        self._worked_this_week()
        self.assertContains(self.client.post("/roster", {"hours": "query"}), "Tell us what")
        self.assertContains(self.client.post("/roster", {"hours": "query", "note": "Tue was 5 to 10"}), "Payroll will check")
        self.assertContains(self.client.get("/roster"), "Tue was 5 to 10")

    def test_payroll_for_managers_only(self):
        entry = self._worked_this_week()
        self.assertEqual(self.client.get("/payroll").status_code, 404)
        self.client.post(f"/hours/{entry.id}/confirm")
        Membership.objects.create(user=self.sam, role="MANAGER", bowl_id=1)
        self.assertContains(self.client.get("/myday"), "Hours sign-off")
        resp = self.client.get("/payroll?week=0")
        self.assertContains(resp, "Sam Mason")
        self.assertContains(resp, "1 of 1 all confirmed")

    def test_pay_week_runs_friday_to_thursday(self):
        from core.services import pay_week
        first, last = pay_week(0)
        self.assertEqual((first.weekday(), last.weekday()), (4, 3))
        self.assertTrue(first <= timezone.localdate() <= last)
        self.assertEqual(pay_week(1)[0], first + timedelta(days=7))
        self.assertContains(self.client.get("/roster?week=-1"), "Last pay week")
        self.assertContains(self.client.get("/roster?week=junk"), "This pay week")

    def test_shift_tasks_page_shows_my_tasks(self):
        resp = self.client.get("/tasks")
        self.assertContains(resp, "Print league sheets")
        self.assertNotContains(resp, "Someone else's job")

    def test_tick_task_in_test_mode(self):
        resp = self.client.post(f"/tasks/{self.task.id}/toggle")
        self.assertContains(resp, 'aria-pressed="true"')
        self.assertEqual(resp["HX-Trigger"], "counts-changed")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "OPEN")
        self.assertContains(self.client.get("/myday"), "All done")

    @override_settings(WRITES_ENABLED=True)
    def test_tick_task_saves_when_enabled(self):
        self.client.post(f"/tasks/{self.task.id}/toggle")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "DONE")
        self.assertEqual(self.task.completed_by_id, self.sam.id)

    def test_cannot_tick_someone_elses_task(self):
        hidden = TechTask.objects.get(title="Someone else's job")
        self.assertEqual(self.client.post(f"/tasks/{hidden.id}/toggle").status_code, 404)

    def test_work_page_hidden_unless_switched_on(self):
        with override_settings(WORK_EMAILS=[]):
            self.assertEqual(self.client.get("/work").status_code, 404)
            self.assertNotContains(self.client.get("/myday"), 'class="desknav"')

    def test_work_page_shows_schedule_and_my_tasks_high_first(self):
        now = timezone.now()
        urgent = TechTask.objects.create(title="Fix lane 7 pinsetter", status="OPEN", priority="HIGH", created_at=now)
        TechTaskAssignee.objects.create(techtask=urgent, user=self.sam)
        TechTask.objects.create(title="Wipe bar fridges", status="OPEN", created_at=now)
        alex = User.objects.get(email="x@y.z")
        today_shift = Shift.objects.create(role="Bar", date=timezone.localdate(), start_time=time(0), end_time=time(23, 59))
        ShiftAssignment.objects.create(shift=today_shift, user=alex, confirmed=True)
        resp = self.client.get("/work")
        self.assertContains(resp, "Today's schedule")
        self.assertContains(resp, "Alex Lee")
        self.assertContains(resp, 'class="desknav"')
        body = resp.content.decode()
        self.assertLess(body.index("Fix lane 7 pinsetter"), body.index("Print league sheets"))
        self.assertLess(body.index("Print league sheets"), body.index("Everyone today"))
        self.assertLess(body.index("Everyone today"), body.index("Wipe bar fridges"))
        self.assertNotContains(resp, "Someone else's job")
        self.assertContains(resp, "chip-urgent")

    def test_tick_from_work_page(self):
        self.assertContains(self.client.get("/work"), f"/tasks/{self.task.id}/toggle")
        resp = self.client.post(f"/tasks/{self.task.id}/toggle")
        self.assertContains(resp, 'aria-pressed="true"')
        self.assertContains(self.client.get("/work"), "All done")

    def test_roster_and_confirm(self):
        resp = self.client.get("/roster")
        self.assertContains(resp, "9:00 a.m.")
        self.assertContains(resp, "1 to confirm")
        resp = self.client.post(f"/roster/{self.assignment.id}/confirm")
        self.assertContains(resp, "Confirmed")

    @override_settings(WRITES_ENABLED=True)
    def test_confirm_saves_when_enabled(self):
        self.client.post(f"/roster/{self.assignment.id}/confirm")
        self.assignment.refresh_from_db()
        self.assertTrue(self.assignment.confirmed)

    def test_messages_hide_expired_and_ack(self):
        resp = self.client.get("/messages")
        self.assertContains(resp, "League night starts 6:30")
        self.assertNotContains(resp, "Expired")
        resp = self.client.post(f"/messages/{self.note.id}/ack")
        self.assertContains(resp, "Read")
        self.assertFalse(BowlNoteAck.objects.exists())

    @override_settings(WRITES_ENABLED=True)
    def test_ack_saves_read_receipt_when_enabled(self):
        self.client.post(f"/messages/{self.note.id}/ack")
        self.client.post(f"/messages/{self.note.id}/ack")
        self.assertEqual(BowlNoteAck.objects.filter(note=self.note, user=self.sam).count(), 1)

    def test_rdo_request_in_test_mode(self):
        start = (timezone.localdate() + timedelta(days=20)).isoformat()
        resp = self.client.post("/rdo", {"type": "UNPAID", "start": start, "end": start})
        self.assertContains(resp, "Test mode")
        self.assertFalse(LeaveRequest.objects.exists())

    @override_settings(WRITES_ENABLED=True, LEAVE_WRITES_ENABLED=True)
    def test_rdo_request_saves_when_enabled(self):
        start = timezone.localdate() + timedelta(days=20)
        resp = self.client.post("/rdo", {"type": "UNPAID", "start": start.isoformat(), "reason": "Wedding"})
        self.assertContains(resp, "Request sent")
        req = LeaveRequest.objects.get()
        self.assertEqual((req.type, req.status, req.start, req.end), ("UNPAID", "PENDING", start, start))
        self.assertEqual((req.bowl_id, req.reason), (1, "Wedding"))
        resp = self.client.get("/rdo")
        self.assertContains(resp, "1 pending")
        self.assertContains(resp, "RDO / day off")

    @override_settings(LEAVE_WRITES_ENABLED=True)
    def test_leave_can_be_switched_on_by_itself(self):
        start = timezone.localdate() + timedelta(days=30)
        self.client.post("/rdo", {"type": "ANNUAL", "start": start.isoformat()})
        self.assertEqual(LeaveRequest.objects.get().reason, "")
        self.client.post(f"/tasks/{self.task.id}/toggle")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "OPEN")

    def test_rdo_rejects_bad_dates(self):
        start = timezone.localdate() + timedelta(days=5)
        resp = self.client.post("/rdo", {"type": "UNPAID", "start": start.isoformat(), "end": (start - timedelta(days=1)).isoformat()})
        self.assertContains(resp, "Check the dates")

    def test_pwa_files(self):
        self.assertEqual(self.client.get("/manifest.webmanifest").json()["short_name"], "MyDay")
        self.assertEqual(self.client.get("/sw.js")["Service-Worker-Allowed"], "/")


class DetailsTests(Base):
    def setUp(self):
        super().setUp()
        User.objects.filter(id=self.sam.id).update(phone_number="0400 111 222")
        self.ctx = self.signed_in()
        self.ctx.enable()
        self.addCleanup(self.ctx.disable)
        self.unlock()

    def form(self, **overrides):
        data = {"phone": "0400 111 222", "address": "1 Lane St, Buderim", "emergency_name": "Alex Mason",
                "emergency_phone": "0400 333 444", "emergency_relationship": "Partner"}
        data.update(overrides)
        return data

    def test_avatar_opens_my_details_with_vensoft_phone(self):
        self.assertContains(self.client.get("/myday"), 'href="/me"')
        resp = self.client.get("/me")
        self.assertContains(resp, "sam@suncitytenpin.com.au")
        self.assertContains(resp, 'value="0400 111 222"')
        self.assertContains(resp, "Lock MyDay")

    def test_saving_sends_to_the_office_without_touching_vensoft(self):
        resp = self.client.post("/me", self.form())
        self.assertContains(resp, "sent to the office")
        from core.models import DetailsUpdate
        update = DetailsUpdate.objects.get()
        self.assertEqual((update.address, update.emergency_relationship), ("1 Lane St, Buderim", "Partner"))
        self.assertEqual(User.objects.get(id=self.sam.id).phone_number, "0400 111 222")
        self.assertContains(self.client.get("/me"), 'value="Alex Mason"')

    def test_saving_the_same_again_does_nothing(self):
        self.client.post("/me", self.form())
        self.assertContains(self.client.post("/me", self.form()), "Nothing changed")
        from core.models import DetailsUpdate
        self.assertEqual(DetailsUpdate.objects.count(), 1)

    def test_bad_phone_and_missing_contact_name(self):
        self.assertContains(self.client.post("/me", self.form(phone="call me")), "Check the phone numbers")
        self.assertContains(self.client.post("/me", self.form(emergency_name="")), "emergency contact&#x27;s name")

    def test_office_command_lists_and_marks_done(self):
        from io import StringIO
        from django.core.management import call_command
        from core.models import DetailsUpdate
        self.client.post("/me", self.form())
        out = StringIO()
        call_command("staff_details", stdout=out)
        self.assertIn("Sam Mason", out.getvalue())
        call_command("staff_details", done=DetailsUpdate.objects.get().id, stdout=StringIO())
        out = StringIO()
        call_command("staff_details", stdout=out)
        self.assertIn("Nothing waiting", out.getvalue())


class LongPinTests(Base):
    def test_six_digit_pin_opens_app(self):
        Membership.objects.filter(user=self.sam).update(pin_hash=make_password("246810"))
        with self.signed_in():
            self.assertContains(self.client.get("/unlock"), 'data-pin-max="6"')
            self.assertRedirects(self.unlock("246810"), "/myday", fetch_redirect_response=False)


class FastPinTests(Base):
    def fast(self, pin, salt="aB3dE5"):
        import hashlib
        return "fast$" + salt + "$" + hashlib.sha256((salt + pin).encode()).hexdigest()

    def test_fast_sha256_pin_opens_app(self):
        Membership.objects.filter(user=self.sam).update(pin_hash=self.fast("135790"))
        with self.signed_in():
            self.assertRedirects(self.unlock("135790"), "/myday", fetch_redirect_response=False)

    def test_wrong_fast_pin_is_refused(self):
        Membership.objects.filter(user=self.sam).update(pin_hash=self.fast("135790"))
        with self.signed_in():
            self.assertEqual(self.unlock("135791").status_code, 400)

    def test_scheme_is_reported_and_can_be_pinned(self):
        import base64, hashlib, hmac
        from core.pins import describe, match_fast
        h = "fast$salt$" + base64.b64encode(hmac.new(b"salt", b"2468", hashlib.sha256).digest()).decode()
        self.assertEqual(match_fast("2468", h), "hmac(salt,pin)/b64")
        self.assertTrue(describe(h).startswith("fast [4 hex]") or describe(h).startswith("fast [4 b64]"))
        with mock.patch.dict("os.environ", {"MYDAY_FAST_PIN_SCHEME": "sha256(salt+pin)/hex"}):
            self.assertIsNone(match_fast("2468", h))


class LocationCheckOffTests(Base):
    """The default: no location asked, no on/off-site question."""

    def setUp(self):
        super().setUp()
        self.ctx = self.signed_in()
        self.ctx.enable()
        self.addCleanup(self.ctx.disable)
        self.unlock()

    def test_log_on_without_location(self):
        sheet = self.client.get("/clock/on/start")
        self.assertNotContains(sheet, "data-locate")
        resp = self.client.post("/clock/on", {"pin": "1234", **FAR_AWAY})
        self.assertEqual(resp["HX-Redirect"], "/myday")
        self.assertNotContains(resp, "not at Sun City")
        self.assertNotContains(resp, "Off site")
        self.assertIsNone(SiteCheck.objects.get().on_site)

    def test_switch_on_for_one_person(self):
        from io import StringIO
        from django.core.management import call_command
        call_command("location_check", "sam@suncitytenpin.com.au", "on", stdout=StringIO())
        self.assertContains(self.client.get("/clock/on/start"), "data-locate")
        self.assertContains(self.client.post("/clock/on", {"pin": "1234", **FAR_AWAY}), "not at Sun City")


@override_settings(MECHANIC_ENABLED=True)
class MechanicTests(Base):
    """The Mechanic screen: lane calls from Lane Marshal's table (mocked here; it's a raw-SQL Postgres table)."""

    def setUp(self):
        super().setUp()
        self.ctx = self.signed_in()
        self.ctx.enable()
        self.addCleanup(self.ctx.disable)
        self.unlock()
        from core.lanes import Call
        self.calls = [
            Call(7, "12", "Ball return", "", "", 200, None),
            Call(8, "3", "Pins down", "Pinsetter", "front row", 30, 10),
        ]
        patcher = mock.patch("core.lanes.open_calls", side_effect=lambda: sorted(self.calls, key=lambda c: c.lane_sort))
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_mechanic(self):
        from core import services
        services.set_mechanic(self.sam, True)

    def test_hidden_unless_switched_on(self):
        self.assertNotContains(self.client.get("/myday"), "/mechanic\"")
        self.assertEqual(self.client.get("/mechanic").status_code, 404)
        self.assertEqual(self.client.post("/mechanic/7/fix").status_code, 404)

    def test_techs_get_it_from_their_vensoft_role(self):
        Membership.objects.filter(user=self.sam).update(role="tech")
        self.assertEqual(self.client.get("/mechanic").status_code, 200)
        self.assertEqual(self.client.get("/marshal").status_code, 200)

    @override_settings(MECHANIC_ENABLED=False)
    def test_hidden_when_feature_off(self):
        self.make_mechanic()
        self.assertEqual(self.client.get("/mechanic").status_code, 404)

    def test_button_and_calls_in_lane_order(self):
        self.make_mechanic()
        self.assertContains(self.client.get("/myday"), "/mechanic\"")
        page = self.client.get("/mechanic").content.decode()
        self.assertLess(page.index("Lane 3"), page.index("Lane 12"))
        self.assertIn("Pins down · Pinsetter", page)
        self.assertIn("On the way · 10s", page)
        self.assertIn("Waiting", page)  # lane 12: over 2 minutes, nobody on the way
        self.assertIn('data-open-ids="8,7"', page)

    def test_on_my_way_and_fixed(self):
        self.make_mechanic()
        with mock.patch("core.lanes.attend") as attend:
            self.assertEqual(self.client.post("/mechanic/7/attend").status_code, 200)
        attend.assert_called_once_with(7)
        self.assertEqual(self.client.post("/mechanic/7/fix").status_code, 400)  # Fixed asks what was fixed
        self.assertEqual(self.client.post("/mechanic/7/delete").status_code, 400)

    def test_breakdown_flags_the_call(self):
        self.make_mechanic()
        self.assertContains(self.client.get("/mechanic"), "/mechanic/7/breakdown")
        with mock.patch("core.lanes.breakdown") as breakdown:
            self.assertEqual(self.client.post("/mechanic/7/breakdown").status_code, 200)
            breakdown.assert_called_once_with(7, True)
            self.client.post("/mechanic/7/unbreakdown")
            breakdown.assert_called_with(7, False)
        self.calls[0].breakdown = True
        page = self.client.get("/mechanic").content.decode()
        self.assertIn('class="call breakdown"', page)
        self.assertIn("/mechanic/7/unbreakdown", page)

    MENU = [{"id": 7, "name": "Pin in Table", "options": []},
            {"id": 10, "name": "Respot", "options": ["Wire Off Cell", "Turret"]}]

    def test_log_call_caught_before_the_marshal(self):
        self.make_mechanic()
        self.assertContains(self.client.get("/mechanic"), "/mechanic/log\"")
        self.calls = []
        self.assertContains(self.client.get("/mechanic"), "Log call")  # also when all lanes are clear
        self.assertContains(self.client.get("/mechanic/log"), "/mechanic/log/20\"")
        self.assertEqual(self.client.get("/mechanic/log/99").status_code, 404)
        with mock.patch("core.lanes.fix_menu", return_value=self.MENU), \
                mock.patch("core.lanes.log_fixed", return_value=55) as logged:
            self.assertContains(self.client.get("/mechanic/log/20"), "?issue=10")
            self.assertContains(self.client.get("/mechanic/log/20?issue=10"), 'value="Wire Off Cell"')
            self.assertContains(self.client.post("/mechanic/log/20", {"issue": "10"}), "Pick what was fixed")
            logged.assert_not_called()
            with mock.patch("core.lanes.tech_job") as job, override_settings(TECH_JOB_WRITES_ENABLED=True):
                self.assertRedirects(self.client.post("/mechanic/log/20?issue=10", {"issue": "10", "option": "Wire Off Cell"}),
                                     "/myday", fetch_redirect_response=False)  # nothing else open: home
            logged.assert_called_with(20, "Respot", "Sam", "Respot — Wire Off Cell")
            call = job.call_args[0][0]
            self.assertEqual((call.id, call.lane, call.issue), (55, "20", "Respot"))
            self.assertEqual(job.call_args[0][4:], (10, "Wire Off Cell"))

    def test_fixed_asks_what_was_fixed(self):
        self.make_mechanic()
        self.assertContains(self.client.get("/mechanic"), "/mechanic/7/fixed")
        self.assertContains(self.client.get("/mechanic"), 'name="no_fault"')  # No fault right on the call
        with mock.patch("core.lanes.fix_menu", return_value=self.MENU), mock.patch("core.lanes.fix") as fix:
            page = self.client.get("/mechanic/7/fixed")
            self.assertContains(page, "What was fixed?")
            self.assertContains(page, "Called as: Ball return")  # the marshal's symptom
            self.assertContains(page, "?issue=10")  # Respot has details
            self.assertContains(page, "No fault found")
            self.assertContains(self.client.get("/mechanic/7/fixed?issue=10"), 'value="Wire Off Cell"')
            self.assertContains(self.client.post("/mechanic/7/fixed", {"issue": "10"}), "Pick what was fixed")
            self.assertContains(self.client.post("/mechanic/7/fixed", {"issue": "10", "option": "Nope"}), "Pick what was fixed")
            fix.assert_not_called()
            self.assertRedirects(self.client.post("/mechanic/7/fixed?issue=10", {"issue": "10", "option": "Wire Off Cell"}),
                                 "/mechanic", fetch_redirect_response=False)
            fix.assert_called_with(7, "Sam", "Respot — Wire Off Cell")
            self.client.post("/mechanic/7/fixed", {"issue": "7"})
            fix.assert_called_with(7, "Sam", "Pin in Table")
            self.client.post("/mechanic/7/fixed", {"no_fault": "1"})
            fix.assert_called_with(7, "Sam", "no_fault")
            # Tech Jobs stay off unless MYDAY_TECH_JOBS is on
            with mock.patch("core.lanes.tech_job") as job:
                self.client.post("/mechanic/7/fixed", {"no_fault": "1"})
                job.assert_not_called()
                with self.settings(TECH_JOB_WRITES_ENABLED=True):
                    self.client.post("/mechanic/7/fixed", {"issue": "7"})
                job.assert_called_once()
                self.assertEqual(job.call_args.args[1:], ("Pin in Table", 1, job.call_args.args[3], "7", ""))
                with self.settings(TECH_JOB_WRITES_ENABLED=True):
                    job.side_effect = OSError  # a failed Tech Job doesn't undo the fix
                    self.assertEqual(self.client.post("/mechanic/7/fixed", {"issue": "7"}).status_code, 302)
            # already fixed elsewhere: back to the list
            self.assertRedirects(self.client.get("/mechanic/99/fixed"), "/mechanic", fetch_redirect_response=False)
            # that was the last open call: back to the MyDay home screen
            with mock.patch("core.lanes.open_calls", side_effect=[[self.calls[0]], []]):
                self.assertRedirects(self.client.post("/mechanic/7/fixed", {"no_fault": "1"}),
                                     "/myday", fetch_redirect_response=False)

    BALL_MENU = [{"id": 3, "name": "Ball stuck",
                  "options": ["Back - Pin in the door", "Back - Ball in pit", "Front - Ball rack", "Gutter"]}]

    def test_ball_stuck_back_then_cause(self):
        from core import lanes
        self.assertEqual(lanes.split_option("Back - Pin in the door"), ("Back", "Pin in the door"))
        self.assertEqual(lanes.split_option("Back: Pin in the door"), ("Back", "Pin in the door"))
        self.assertEqual(lanes.split_option("Re-spot"), (None, "Re-spot"))
        choices = lanes.choices_for(self.BALL_MENU[0]["options"])
        self.assertEqual([c.get("group") or c["label"] for c in choices], ["Back", "Front", "Gutter"])
        self.assertEqual([i["label"] for i in choices[0]["items"]], ["Pin in the door", "Ball in pit"])
        self.make_mechanic()
        menu = [dict(i) for i in self.BALL_MENU]
        with mock.patch("core.lanes.fix_menu", return_value=menu), mock.patch("core.lanes.fix") as fix:
            page = self.client.get("/mechanic/7/fixed?issue=3").content.decode()
            self.assertIn("group=Back", page)
            self.assertIn("group=Front", page)
            self.assertIn('value="Gutter"', page)
            self.assertNotIn("Pin in the door", page)
            page = self.client.get("/mechanic/7/fixed?issue=3&group=back").content.decode()
            self.assertIn('value="Back - Pin in the door"', page)
            self.assertIn(">Pin in the door<", page)
            self.assertNotIn("Ball rack", page)
            self.assertIn("?issue=3&amp;group=Back", page)  # the form keeps its place
            self.client.post("/mechanic/7/fixed?issue=3&group=Back", {"issue": "3", "option": "Back - Pin in the door"})
            fix.assert_called_with(7, "Sam", "Ball stuck — Back - Pin in the door")
            page = self.client.get("/mechanic/log/5?issue=3&group=Front").content.decode()
            self.assertIn('value="Front - Ball rack"', page)

    def test_fix_list_from_vensoft_falls_back_to_lane_marshal(self):
        from core import lanes
        lm = [{"id": 1, "name": "Respot", "options": ["Turret"]}]
        with mock.patch("core.lanes._vensoft_fix_menu", side_effect=Exception("no grant")), \
                mock.patch("core.lanes._lane_marshal_fix_menu", return_value=lm):
            self.assertEqual(lanes.fix_menu(1)[0]["name"], "Respot")
        vs = [{"id": 3, "name": "Ball stuck", "options": ["Back - Pin in the door"]}]
        with mock.patch("core.lanes._vensoft_fix_menu", return_value=vs), \
                mock.patch("core.lanes._lane_marshal_fix_menu") as lm_menu:
            menu = lanes.fix_menu(1)
            lm_menu.assert_not_called()
        self.assertEqual(menu[0]["choices"][0]["group"], "Back")
        self.assertEqual(lanes._attach([{"id": 3, "name": "Ball stuck", "options": []}],
                                       [(3, " Back -  Pin "), (3, "Back - Pin"), (9, "x"), (3, "")])[0]["options"],
                         ["Back - Pin"])

    def test_all_clear_and_unreachable(self):
        self.make_mechanic()
        self.calls = []
        self.assertContains(self.client.get("/mechanic/calls"), "All lanes clear")
        with mock.patch("core.lanes.open_calls", side_effect=OSError):
            resp = self.client.get("/mechanic/calls")
        self.assertContains(resp, "reach the lane calls")
        self.assertNotContains(resp, "All lanes clear")

    def test_switch_command(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("mechanic", "sam@suncitytenpin.com.au", "on", stdout=out)
        self.assertIn("Sam Mason: mechanic on", out.getvalue())
        self.assertEqual(self.client.get("/mechanic").status_code, 200)

    def test_elapsed(self):
        from core.lanes import elapsed
        self.assertEqual([elapsed(5), elapsed(125), elapsed(3725)], ["5s", "2m", "1h 2m"])


@override_settings(MECHANIC_ENABLED=True, LANE_COUNT=20)
class MarshalTests(Base):
    """Lane Marshal: report a lane to the mechanic (Lane Marshal's table mocked)."""

    def setUp(self):
        super().setUp()
        self.ctx = self.signed_in()
        self.ctx.enable()
        self.addCleanup(self.ctx.disable)
        self.unlock()
        from core.lanes import Call
        patcher = mock.patch("core.lanes.open_calls", return_value=[Call(7, "4", "Interlock", "", "", 300, None)])
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_marshal(self):
        from core import services
        services.set_lane_tool(self.sam, "marshal", True)

    def test_hidden_unless_switched_on(self):
        self.assertNotContains(self.client.get("/myday"), "Lane Marshal")
        self.assertEqual(self.client.get("/marshal").status_code, 404)
        self.assertEqual(self.client.post("/marshal/4", {"issue": "Interlock"}).status_code, 404)

    def test_control_staff_get_it_from_their_role(self):
        Membership.objects.create(user=self.sam, role="VENUE", bowl_id=1)
        self.assertContains(self.client.get("/myday"), "Lane Marshal")
        self.assertEqual(self.client.get("/marshal").status_code, 200)
        self.assertEqual(self.client.get("/mechanic").status_code, 404)  # Lane Marshal only, not Mechanic

    def test_grid_shows_lanes_and_open_calls(self):
        self.make_marshal()
        self.assertContains(self.client.get("/myday"), "Lane Marshal")
        page = self.client.get("/marshal")
        self.assertContains(page, 'class="lane-btn down urgent"')
        self.assertContains(page, "Interlock")
        self.assertContains(page, ">20<")
        self.assertEqual(self.client.get("/marshal/21").status_code, 404)

    def test_report_a_lane(self):
        self.make_marshal()
        self.assertContains(self.client.get("/marshal/4"), "Already reported")
        with mock.patch("core.lanes.report") as report:
            resp = self.client.post("/marshal/4", {"issue": "Off Spot"})
        report.assert_called_once_with(4, "Off Spot", "", "")
        self.assertRedirects(resp, "/marshal?sent=4", fetch_redirect_response=False)
        with mock.patch("core.lanes.report") as report:
            self.assertContains(self.client.post("/marshal/4", {"issue": "DROP TABLE"}), "Pick what")
        report.assert_not_called()

    def test_respot_goes_to_pin_screen(self):
        self.make_marshal()
        self.assertContains(self.client.get("/marshal/4"), "/marshal/4?fault=Re-spot")
        pins = self.client.get("/marshal/4?fault=Re-spot")
        self.assertContains(pins, "tap the pins")
        self.assertContains(pins, 'name="pins" value="10"')
        with mock.patch("core.lanes.report") as report:
            self.assertContains(self.client.post("/marshal/4?fault=Re-spot", {"issue": "Re-spot"}), "Tap the pins first")
            report.assert_not_called()
            self.client.post("/marshal/4?fault=Re-spot", {"issue": "Re-spot", "pins": ["5", "3", "11"], "note": "front row"})
        report.assert_called_once_with(4, "Re-spot", "", "Pins: 3, 5 · front row")

    def test_switch_command(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("marshal", "sam@suncitytenpin.com.au", "on", stdout=out)
        self.assertIn("Sam Mason: marshal on", out.getvalue())
        self.assertEqual(self.client.get("/marshal").status_code, 200)
        self.assertEqual(self.client.get("/mechanic").status_code, 404)
