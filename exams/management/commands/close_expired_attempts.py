from django.core.management.base import BaseCommand

from exams.services import expire_overdue


class Command(BaseCommand):
    help = "Auto-submit exam attempts whose deadline has passed (safe to run from cron)."

    def handle(self, *args, **options):
        count = expire_overdue()
        self.stdout.write(f"Auto-submitted {count} attempt(s).")
