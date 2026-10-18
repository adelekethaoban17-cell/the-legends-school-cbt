from django.core.management.base import BaseCommand, CommandError

from results.services import finalize_and_grade_overdue_attempts


class Command(BaseCommand):
    help = "Finalize overdue or school-closed exam attempts and create their results."

    def add_arguments(self, parser):
        parser.add_argument(
            "--batch-size", type=int, default=500,
            help="Maximum number of attempts to process in this run (default: 500).",
        )

    def handle(self, *args, **options):
        batch_size = options["batch_size"]
        if batch_size < 1:
            raise CommandError("--batch-size must be a positive integer.")
        totals = {"finalized": 0, "graded": 0, "processed": 0}
        while True:
            stats = finalize_and_grade_overdue_attempts(batch_size=batch_size)
            for key in totals:
                totals[key] += stats[key]
            if stats["processed"] < batch_size:
                break
        self.stdout.write(
            self.style.SUCCESS(
                "Processed {processed} finalized attempt(s): finalized {finalized}, "
                "created {graded} result(s).".format(**totals)
            )
        )
