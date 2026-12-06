"""Make a copy of the real database safe to develop on: sign everyone out, revoke every personal MCP
token, and add a local `dev` login.

scripts/pull-data.sh runs this on the copy it has just pulled from the server. It must never run on
the server itself, so it refuses unless DEBUG is on or --i-know-this-is-a-copy is given.
"""
import os
import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from inventory.models import AccessToken

DEV_USERNAME = "dev"


class Command(BaseCommand):
    help = (
        "On a copy of the real data only: delete every session, revoke every personal access token, "
        "and create or reset a superuser "
        f"'{DEV_USERNAME}' with a random password, written to a file readable by its owner only."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--i-know-this-is-a-copy",
            action="store_true",
            help="Run although DEBUG is off. Only ever on a copy of the data, never on the server.",
        )
        parser.add_argument(
            "--password-file",
            type=Path,
            help="Where to write the dev user's password (default: <DATA_DIR>/.dev-login).",
        )

    def handle(self, *args, **options):
        if not (settings.DEBUG or options["i_know_this_is_a_copy"]):
            raise CommandError(
                "This signs everyone out and adds a superuser, so it only runs on a copy of the data: "
                "with DEBUG on, or with --i-know-this-is-a-copy."
            )
        password_file = options["password_file"] or Path(settings.DATA_DIR) / ".dev-login"

        sessions, _ = Session.objects.all().delete()
        # The real tokens must not open the copy's MCP endpoint either.
        tokens = AccessToken.objects.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())

        password = secrets.token_urlsafe(18)
        User = get_user_model()
        user, created = User.objects.get_or_create(username=DEV_USERNAME)
        user.is_active = user.is_staff = user.is_superuser = True
        user.set_password(password)
        user.save()

        # Created owner-only from the start, never briefly readable by others.
        password_file.unlink(missing_ok=True)
        fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(password + "\n")

        self.stdout.write(
            f"Deleted {sessions} session(s), revoked {tokens} access token(s). {'Created' if created else 'Reset'} superuser "
            f"'{DEV_USERNAME}'; its password is in {password_file}."
        )
