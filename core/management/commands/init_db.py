from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Explain the safe alternative to the retired destructive seed command."

    def add_arguments(self, parser):
        parser.add_argument("--skip-confirmation", action="store_true")

    def handle(self, *args, **options):
        raise CommandError(
            "init_db is retired: it deleted flood records and created shared-password users. "
            "Run migrate, then add approved zones through the admin. "
            "Use a disposable database for synthetic fixtures."
        )
