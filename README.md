# MyDay

The Sun City Tenpin staff app, served at myday.suncitytenpin.com.au.

Staff sign in once with their email and a code (Cloudflare Access), then open the app with the same PIN they use on the login clock. The app has four tabs:

- **MyDay:** today's shift, Log on / Log off and this shift's tasks.
- **My Roster:** upcoming shifts, with a button to confirm each one.
- **RDO:** RDO and leave requests.
- **Messages:** the same staff messages as the login clock, with a "Got it" button.

For staff listed in `MYDAY_WORK_EMAILS`, the header on a PC also has **MyDay | Work | Calendar**. **Work** puts today's schedule next to your tickable task list (assigned to you first, High priority on top).

Under the tabs is a second row of buttons: **Shift Tasks** for everyone, **Mechanic** and **Lane Marshal** for staff switched on for them, and room for more. Techs get a **Mechanic** button: the lane calls from the kiosks, the same list as Lane Marshal's /mechanic page, with On my way and Fixed. The phone beeps and buzzes when a new call comes in while that screen is open.

Log on and Log off ask for the PIN and check the phone's location once. Anyone away from the venue is asked "working off-site today?" and gives a reason. MyDay stores only *on site* or *off site* and that reason. It never stores coordinates or distance.

Built with Django 5.2, HTMX, WhiteNoise and Gunicorn, in one Docker container on VM 106.

## How it fits together

```
phone ──► Cloudflare Access (email + code) ──► tunnel on VM 106 ──► 127.0.0.1:8106 (myday container)
                                                                         │
                                         BowlControl / Vensoft DB on VM 102 (myday_app login)
```

- **Staff, PINs, roster, messages, tasks, leave and the login clock** are all read from BowlControl (`bc/models.py`). Those tables are never migrated by MyDay.
- **MyDay's own data** lives in SQLite in the `myday-data` volume: sessions, PIN attempts, and the on-site/off-site log.
- **Test mode:** with `MYDAY_WRITES_ENABLED=0` (the default), nothing is written to Vensoft. Ticks, confirms and "Got it" last for the session only. Log on and Log off are recorded only in MyDay's own on-site log. Turn writes on once Fletcher has confirmed the tables and values.

## Deploy on VM 106

Prep already done by Seawoz: Docker is installed, `/opt/myday/` exists, and `/opt/myday/.env` holds the `myday_app` password.

```bash
cd /opt/myday
git clone https://github.com/ytrom/myday-suncity-app.git app
cd app

# Merge the template into the existing .env (keep BC_DB_PASSWORD), then:
sudo chmod 600 /opt/myday/.env
#   DJANGO_SECRET_KEY  ->  python3 -c "import secrets; print(secrets.token_urlsafe(50))"
#   MYDAY_DEV_USER_EMAIL -> your staff email, for testing before Cloudflare is set up

docker compose up -d --build
curl -s localhost:8106/healthz            # {"ok": true}
curl -s "localhost:8106/healthz?db=1"     # also checks the BowlControl connection
```

To update later: `git pull && docker compose up -d --build`.

The container listens only on `127.0.0.1:8106`. Fletcher's ANC site keeps Nginx on 80/443 and is not touched.

### Try it before Cloudflare

From your PC, run `ssh -L 8106:localhost:8106 <you>@192.168.0.248`, then open http://localhost:8106 in Chrome. Because `MYDAY_DEV_USER_EMAIL` is set, you're signed in as that staff member and go straight to the PIN pad. This shortcut is ignored for any request that comes through Cloudflare, and also as soon as Cloudflare Access is configured.

### Database permissions for `myday_app`

Run these on VM 102 as the Postgres admin, in the `bowlcontrol` database. Reading only:

```sql
GRANT USAGE ON SCHEMA public TO myday_app;
GRANT SELECT ON accounts_user, accounts_membership,
  core_timeentry, core_bowlnote, core_bowlnoteack,
  roster_shift, roster_shiftassignment, roster_leaverequest,
  tech_techtask, tech_techtask_assignees
TO myday_app;
```

Later, when writes are turned on (after Fletcher confirms):

```sql
GRANT INSERT, UPDATE ON core_timeentry TO myday_app;
GRANT INSERT ON core_bowlnoteack TO myday_app;
GRANT UPDATE (confirmed) ON roster_shiftassignment TO myday_app;
GRANT INSERT ON roster_leaverequest TO myday_app;
GRANT UPDATE (status, completed_at, completed_by_id) ON tech_techtask TO myday_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO myday_app;
```

### Mechanic screen

The lane calls live in Lane Marshal's database (`Suncity_Database`, table `tech_control_troublecall`) on the same Postgres server. On VM 102, as the Postgres admin:

```sql
GRANT CONNECT ON DATABASE "Suncity_Database" TO myday_app;
\c Suncity_Database
GRANT USAGE ON SCHEMA public TO myday_app;
GRANT SELECT, UPDATE (attended_at, fixed_at, fixed_by, resolution) ON tech_control_troublecall TO myday_app;
GRANT SELECT ON issue, issue_options TO myday_app;
-- What-was-fixed list, read from Vensoft (run in the bowlcontrol database):
--   GRANT SELECT ON tech_issueoption, tech_issuesuboption TO myday_app;
-- Lane Marshal screen (reporting a lane) also needs:
GRANT INSERT ON tech_control_troublecall TO myday_app;
DO $$ BEGIN EXECUTE format('GRANT USAGE ON SEQUENCE %s TO myday_app', pg_get_serial_sequence('tech_control_troublecall', 'id')); END $$;
```

Then set `MYDAY_MECHANIC=1` in `.env` and rebuild. Staff whose Vensoft role (`accounts_membership.role`) is in `MYDAY_TECH_ROLES` (default `TECH`) get both screens automatically, and control staff (`MYDAY_MARSHAL_ROLES`, default `VENUE`) get Lane Marshal. To give them to anyone else:
`docker compose exec myday python manage.py mechanic someone@example.com on`, and likewise `manage.py marshal` for the Lane Marshal screen. Calls reported from MyDay are logged with ID `APP` (the tablets use `TAB`).

## Call alerts (techs' phones)

New lane calls ring the phones of everyone with the Mechanic screen who has tapped **Turn on call alerts** on it (Web Push, `core/webpush.py`). They show as a normal notification with the phone's sound and buzz, even when MyDay is closed or the phone is locked, and tapping one opens the Mechanic screen.

- The `myday-alerts` container (same image) runs `python manage.py call_alerts`, which looks for new calls every `MYDAY_CALL_ALERTS_POLL_SECONDS` (3). `docker compose up -d --build` starts it with MyDay. Logs: `sudo docker logs -f myday-alerts`.
- Android: Chrome, installed or not. iPhone: iOS 16.4 or later, and only from MyDay added to the Home Screen; Silent mode and Focus can mute it.
- Test one person's phones: `sudo docker exec myday-alerts python manage.py call_alerts --test EMAIL`, or **Send a test** on the Mechanic screen.
- MyDay's signing key is made on first use in the data volume (`/data/vapid_private.pem`). If it is lost, every tech has to turn alerts on again.
- VM 106 needs outbound HTTPS to the push services (fcm.googleapis.com, web.push.apple.com).

## Cloudflare setup (Morty)

1. **Tunnel.** In Zero Trust, go to Networks, then Tunnels, and create a new tunnel such as `vm106-services`. Install its connector on VM 106 with the command Cloudflare shows. Don't reuse `suncity-live` on VM 100.
2. **Public hostname.** Add `myday.suncitytenpin.com.au` pointing to service `http://localhost:8106`.
3. **Access application.** Under Access, then Applications, add a Self-hosted app for `myday.suncitytenpin.com.au`:
   - Login method: One-time PIN (email code).
   - Policy: Allow, with "Emails" set to the staff email list. Staff need the same email address that is in Vensoft.
   - Session duration: something long, such as 1 month, so staff rarely see the email code. The PIN still guards each opening of the app.
4. **Tell MyDay about it.** Copy the app's *Application Audience (AUD) tag* and your team domain (`<team>.cloudflareaccess.com`) into `/opt/myday/.env`:
   ```
   CF_ACCESS_TEAM_DOMAIN=<team>.cloudflareaccess.com
   CF_ACCESS_AUD=<aud tag>
   MYDAY_DEV_USER_EMAIL=
   ```
   Then run `docker compose up -d`.
5. **Venue Wi-Fi (optional).** Put the venue's public IP in `MYDAY_VENUE_PUBLIC_IPS` so that phones on the venue Wi-Fi count as on site even when location is blocked.

Staff then open the site on their phone and use "Add to Home Screen". It installs like an app.

## Versions

The version shown in the header (and in `/healthz`) is in `myday_project/version.py`. Bump it with every update that goes out: the last part for fixes and small changes (1.0.00 → 1.0.01), the middle for new features (1.0.xx → 1.1.00).
- **1.11.01** (29 Dec 2026): **Call alerts fixed.** The myday-alerts container crashed at every start ("Command.check() missing ... seen"): the watch loop's method was named `check`, which hides Django's own start-up check. Renamed to `check_calls`. Calls already open when it starts still don't ring. Test one phone: `sudo docker exec myday-alerts python manage.py call_alerts --test EMAIL`.
- **1.11.00** (29 Dec 2026): **Day Brief on Venue Today.** /venue shows the morning Day Brief for your job: Control, Tech or Cafe (by Vensoft role: TECH -> Tech, MYDAY_CAFE_ROLES (default KITCHEN,CAFE,FOOD,BAR,CHEF,COOK) -> Cafe, everyone else Control), with buttons to switch to the others. MyDay reads it from Mission Control /api/day-brief on the venue network (written on .253 by the Day Brief agent at 7:15am and refreshed every 30 minutes). Morty's own version is never shown here. Read only.
- **1.10.03** (5 Dec 2026): **Sign out / use another email.** Cloudflare Access keeps one sign-in for every site behind it, so signing in to Our Second Dance with another email made MyDay say "You're not on the staff list" with no way out. That page now shows the email you're signed in as and a **Sign out and use another email** button; the PIN pad's "Not you?" link and My details' sign out use the same `/signout` (clears MyDay's PIN unlock and Cloudflare cookie, then ends the shared Cloudflare sign-in at the team domain). `manage.py email_alias OTHER STAFF_EMAIL` lets another email open MyDay as that person (list with no arguments, `--remove` to undo).
- **1.10.02** (1 Dec 2026): Cash Handling taken out of the Venue Today menu; the menu is empty for now ("Nothing here yet").
- **1.10.01** (1 Dec 2026): **Venue Today** button for all staff, beside Event Tools under the tool buttons. It opens a menu of venue jobs (/venue), first item Cash Handling (link to Mission Control's Day Cash Handling).
- **1.10.00** (20 Nov 2026): **Event Tools > Athlete Head Shot** (replaces the "More, coming soon" button). Pick a ComScore event, search for the bowler, take their photo, drag/zoom it into the circle and upload. Mission Control keeps the photos (`/api/headshots`, MissionControl/headshots) and Banner Builder V2 puts the face in the bowler's circle. MyDay reaches Mission Control on the venue network at `MYDAY_MC_URL` (default `http://192.168.0.253:3000`); `MYDAY_EVENT_TOOLS=0` hides the button. Nothing is written to ComScore or Vensoft.
- **1.9.00** (11 Nov 2026): the Mechanic "What was fixed?" list now comes from Vensoft's own fault list (Tech Settings: issue options and sub-items), so anything added there shows straight away. Sub-items named with a dash go one level deeper: "Back - Pin in the door" shows as Ball stuck > Back > Pin in the door. Falls back to Lane Marshal's list if Vensoft can't be read. Check with `manage.py fix_menu`. Needs GRANT SELECT ON tech_issueoption, tech_issuesuboption (bowlcontrol).
- **1.8.02** (5 Nov 2026): control staff get Lane Marshal. Anyone with the Vensoft role VENUE (MYDAY_MARSHAL_ROLES) now sees the Lane Marshal button automatically, without manage.py marshal. They don't get Mechanic.
- **1.8.01** (31 Oct 2026): Log call on the Mechanic screen. A mechanic who catches a fault before the marshal picks the lane, then what was fixed (e.g. Lane 20, Full Set, Cells closed); it's saved as a call that is already fixed, with a Tech Job like any other fix.
- **1.8.00** (31 Oct 2026): call alerts. New lane calls ring the techs' phones as a notification, even with MyDay closed or the phone locked (Turn on call alerts on the Mechanic screen; new `myday-alerts` container).
- **1.7.02** (31 Oct 2026): after Fixed or No fault, if no lane calls are left open MyDay goes back to the MyDay home screen instead of "All lanes clear".
- **1.7.01** (31 Oct 2026): after the PIN pad, MyDay goes back to the page you were on (e.g. the Mechanic fix screen) instead of the MyDay tab. Mechanics and marshals stay unlocked for a shift (MYDAY_TOOL_PIN_IDLE_MINUTES, default 720) so logging or fixing a call doesn't ask for the PIN each time; everyone else still locks after MYDAY_PIN_IDLE_MINUTES.
- **1.7.00** (27 Oct 2026): **Breakdown** button on each mechanic call, same as Lane Marshal. The call stays open, pulses red here and on Lane Marshal's Mechanic and Control screens, and Fixed or No fault clears it. Stored as resolution = "breakdown" on the open call (no database change).
- **1.6.01** (27 Oct 2026): the Work page and the MyDay | Work | Calendar header are only for the emails in MYDAY_WORK_EMAILS (Morty for now); everyone else sees MyDay as before.
- **1.6.00** (27 Oct 2026): on a PC the header has **MyDay | Work | Calendar** and the page goes wide. **Work** (/work) shows today's schedule (everyone rostered today, you highlighted, "On now") beside your tickable tasks: yours first with High priority on top, then today's tasks for anyone. Calendar opens My Roster. Ticks use the same switch as Shift Tasks (test mode until MYDAY_WRITES_ENABLED=1).
- **1.5.03** (26 Oct 2026): "No fault" button on each call next to Fixed (like Mission Control), for when the tech gets there and nothing is wrong.
- **1.5.02** (25 Oct 2026): Tech Jobs record what the mechanic fixed: issue option = the fix issue, issue_sub_option_id = the matching detail (e.g. Respot / Wire Off Cell). Needs GRANT SELECT ON tech_issuesuboption.
- **1.5.01** (25 Oct 2026): Mechanic Fixed can also log a finished Tech Job in Vensoft (bowlcontrol.tech_techentry) like Lane Marshal: title = the call, description "call · note · fix", issue option matched by name, credited to the tech. Off until MYDAY_TECH_JOBS=1 in .env; needs GRANT SELECT ON tech_issueoption, GRANT INSERT ON tech_techentry and USAGE on its id sequence.

- **1.5.00** (25 Oct 2026): Mechanic Fixed asks what was actually fixed, using Lane Marshal's own fix list and its second-level menus (issue, issue_options), saved to resolution as "Issue — Detail", "Issue" or no_fault. Re-spot pins now go in NOTE as "Pins: 3, 5" like Lane Marshal. Needs GRANT SELECT ON issue, issue_options and GRANT UPDATE (resolution) ON tech_control_troublecall.
- **1.4.00** (25 Oct 2026): once logged on, the shift card goes away and a Finish shift pill sits by the greeting (opens the Log off PIN pad).
- **1.3.02** (25 Oct 2026): rostered shifts can be confirmed any time, past weeks included (never un-confirmed).
- **1.3.01** (25 Oct 2026): confirm each shift's hours (works while still logged on for today), plus Confirm all; Payroll shows "2 of 3" for part-confirmed weeks.
- **1.3.00** (25 Oct 2026): staff confirm their hours each pay week (or flag what's wrong); managers get a Payroll screen showing who has confirmed. Stored in MyDay, not Vensoft.
- **1.2.01** (25 Oct 2026): My Roster shows one pay week (Friday to Thursday) with arrows for earlier and later weeks.
- **1.2.00** (25 Oct 2026): My Roster shows Hours worked for the last 2 weeks from the time log, including days you weren't rostered (marked Extra).
- **1.1.00** (24 Oct 2026): techs get Mechanic and Lane Marshal automatically from their Vensoft role (MYDAY_TECH_ROLES, default TECH); manage.py mechanic/marshal still adds others.
- **1.0.09** (24 Oct 2026): Test mode bar removed from the top (it only shows for the LAN test sign-in now).
- **1.0.08** (24 Oct 2026): optional note for the mechanic on Lane Marshal (saved in NOTE, like the tablet).
- **1.0.07** (24 Oct 2026): Re-spot opens a pin screen (tap the pins); saved as e.g. "Pins 3, 5".
- **1.0.06** (24 Oct 2026): Mechanic and Lane Marshal cover the greeting and both rows of buttons; just the logo bar and the title with Close.
- **1.0.05** (24 Oct 2026): Lane Marshal faults match the live Lane Marshal (13 faults, same wording); button reads Notify mechanic.
- **1.0.04** (24 Oct 2026): lane-call database errors are written to the log; tapping Call the mechanic without a fault says so on the page.
- **1.0.03** (24 Oct 2026): lane report screen: What's wrong? / Lane # / All lanes on one line; fault buttons closer together.
- **1.0.02** (24 Oct 2026): tighter Lane Marshal and Mechanic screens: no help text, "All lanes" beside the lane number.
- **1.0.01** (24 Oct 2026): Mechanic and Lane Marshal keep the top tabs; their title and Close take the place of the second row of buttons.
- **1.0.00** (24 Oct 2026): first numbered release. Second row of buttons (Shift Tasks, Mechanic, Lane Marshal, More).

## Development

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
DJANGO_DEBUG=1 python manage.py test --settings=tests.settings

# Local preview with demo data (PIN 1234):
mkdir -p /tmp/myday && export SMOKE_DIR=/tmp/myday DJANGO_DEBUG=1 DJANGO_SETTINGS_MODULE=tests.smoke_settings
python manage.py migrate && python -m tests.seed && python manage.py runserver 8106
```

## Still to confirm with Fletcher

- Leave `type` and `status` values (set in `MYDAY_LEAVE_TYPES` and `MYDAY_LEAVE_NEW_STATUS`).
- Tech task status values (`OPEN` / `DONE` assumed).
- How the login clock fills `core_timeentry` (source, notes, payable minutes, locking), before writes are enabled.
- The meaning of `core_bowlnote.action_scope`, `action_status` and `source`.
