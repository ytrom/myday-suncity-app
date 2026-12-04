"""Let another email open MyDay as a staff member.

Cloudflare Access keeps ONE sign-in for every site behind it (MyDay, Our Second Dance...).
Signing in to another site with a different email brings that email to MyDay, which then
says "You're not on the staff list". An alias makes that email open MyDay as the person.

    python manage.py email_alias                                   # list them
    python manage.py email_alias other@example.com staff@suncitytenpin.com.au
    python manage.py email_alias other@example.com --remove
"""
from django.core.management.base import BaseCommand, CommandError

from bc.models import User
from core.models import EmailAlias


class Command(BaseCommand):
    help = "Let another email open MyDay as a staff member (or list/remove those emails)."

    def add_arguments(self, parser):
        parser.add_argument("email", nargs="?", help="the other email")
        parser.add_argument("staff_email", nargs="?", help="the person's email in Vensoft")
        parser.add_argument("--remove", action="store_true")

    def handle(self, email=None, staff_email=None, remove=False, **opts):
        if email and remove:
            n, _ = EmailAlias.objects.filter(email__iexact=email.strip()).delete()
            self.stdout.write(f"Removed {email}." if n else f"{email} wasn't set up.")
            return
        if email and staff_email:
            email = email.strip().lower()
            if User.objects.filter(email__iexact=email).exists():
                raise CommandError(f"{email} is already a Vensoft email: nothing to do.")
            user = User.objects.filter(email__iexact=staff_email.strip()).first()
            if not user:
                raise CommandError(f"No Vensoft user with the email {staff_email}.")
            EmailAlias.objects.update_or_create(email=email, defaults={"user_id": user.id})
            active = "" if user.is_active else " (but that Vensoft user is NOT active, so MyDay still refuses)"
            self.stdout.write(f"OK: {email} now opens MyDay as {user.full_name}{active}.")
            return
        if email:
            raise CommandError("Give the other email AND the person's Vensoft email, or --remove.")
        names = {u.id: f"{u.full_name} <{u.email}>" for u in User.objects.all()}
        rows = EmailAlias.objects.order_by("email")
        if not rows:
            self.stdout.write("No other emails set up.")
        for a in rows:
            self.stdout.write(f"{a.email} -> {names.get(a.user_id, a.user_id)}")
