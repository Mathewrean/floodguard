from django.core.management.base import BaseCommand, CommandError

from core.official_advisories import refresh_official_advisories


class Command(BaseCommand):
    help = "Fetch official public Kenya Met advisories into the read-only map cache."

    def handle(self, *args, **options):
        result = refresh_official_advisories()
        if result["state"] != "current":
            raise CommandError("Kenya Met feed could not be fully checked. Verify directly.")
        self.stdout.write(
            f'KMD records checked: {result["records_checked"]}; '
            f'current advisories: {len(result["advisories"])}. '
            'Feed silence is not an all-clear.'
        )
