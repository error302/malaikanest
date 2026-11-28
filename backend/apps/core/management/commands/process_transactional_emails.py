from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from apps.core.models import TransactionalEmail
from apps.core.transactional_email import process_due


class Command(BaseCommand):
    help = "Send due transactional emails or report delivery counts without sending."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=3)
        parser.add_argument("--status", action="store_true")

    def handle(self, *args, **options):
        if options["status"]:
            counts = {
                row["state"]: row["total"]
                for row in TransactionalEmail.objects.values("state").annotate(total=Count("pk"))
            }
        else:
            limit = options["limit"]
            if not 1 <= limit <= 20:
                raise CommandError("Limit must be between 1 and 20.")
            counts = Counter(process_due(limit))
        self.stdout.write(" ".join(f"{state}={count}" for state, count in sorted(counts.items())) or "No emails to report.")
