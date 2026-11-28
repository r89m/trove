import time

from django.core.management.base import BaseCommand

from inventory import search


class Command(BaseCommand):
    help = (
        "Rebuild the keyword index (and its triggers) and embed anything without a search vector. "
        "Safe to run at any time; run on every start."
    )

    def handle(self, *args, **options):
        started = time.monotonic()
        search.install()
        self.stdout.write(f"keyword index rebuilt in {time.monotonic() - started:.1f}s")
        embedder = search.get_embedder()
        if embedder is None:
            self.stdout.write("search model unavailable: search will be keyword-only")
            return
        started = time.monotonic()
        count = search.fill_embeddings(embedder)
        self.stdout.write(f"embedded {count} new or changed texts in {time.monotonic() - started:.1f}s")
