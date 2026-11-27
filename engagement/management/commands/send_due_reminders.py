from django.core.management.base import BaseCommand

from engagement.jobs import publish_scheduled_announcements, send_due_reminders


class Command(BaseCommand):
    help = "Remind students of assignments/exams due within 24h (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=24)

    def handle(self, *args, hours=24, **options):
        sent = send_due_reminders(window_hours=hours)
        published = publish_scheduled_announcements()
        self.stdout.write(self.style.SUCCESS(
            f"{sent} reminder(s) sent, {published} scheduled announcement(s) published."
        ))
