from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings


COMMAND = "core.management.commands.init_db"


class InitDBCommandSafetyTests(SimpleTestCase):
    @override_settings(DEBUG=True, FLOODGUARD_ALLOW_DEV_RESET=True)
    def test_requires_explicit_reset_confirmation(self):
        output = StringIO()
        with patch(f"{COMMAND}.transaction.atomic") as atomic:
            call_command("init_db", stdout=output)
        self.assertIn("To proceed, run again with --skip-confirmation", output.getvalue())
        atomic.assert_not_called()

    @override_settings(DEBUG=False, FLOODGUARD_ALLOW_DEV_RESET=True)
    def test_refuses_reset_outside_development(self):
        with patch(f"{COMMAND}.transaction.atomic") as atomic:
            with self.assertRaisesMessage(CommandError, "requires DEBUG=True"):
                call_command("init_db", "--skip-confirmation")
        atomic.assert_not_called()

    @override_settings(DEBUG=True, FLOODGUARD_ALLOW_DEV_RESET=False)
    def test_debug_alone_cannot_enable_reset(self):
        with patch(f"{COMMAND}.transaction.atomic") as atomic:
            with self.assertRaisesMessage(CommandError, "FLOODGUARD_ALLOW_DEV_RESET=True"):
                call_command("init_db", "--skip-confirmation")
        atomic.assert_not_called()

    @override_settings(DEBUG=True, FLOODGUARD_ALLOW_DEV_RESET=True)
    def test_seeds_demo_accounts_without_login_passwords(self):
        output = StringIO()
        with (
            patch(f"{COMMAND}.transaction.atomic"),
            patch(f"{COMMAND}.NAIROBI_LOCATIONS", ()),
            patch(f"{COMMAND}.AlertZone") as zone,
            patch(f"{COMMAND}.FloodReading"),
            patch(f"{COMMAND}.Group") as group,
            patch(f"{COMMAND}.UserProfile"),
            patch("core.models.IncidentReport"),
            patch("core.models.AlertLog"),
            patch(f"{COMMAND}.User") as user,
        ):
            zone.objects.filter.return_value.count.return_value = 0
            group.objects.get_or_create.return_value = (object(), True)
            user.objects.filter.return_value.exists.return_value = False
            call_command("init_db", "--skip-confirmation", stdout=output)
        creations = (
            user.objects.create_user.call_args_list
            + user.objects.create_superuser.call_args_list
        )
        self.assertEqual(len(creations), 5)
        for creation in creations:
            self.assertIsNone(creation.kwargs["password"])
