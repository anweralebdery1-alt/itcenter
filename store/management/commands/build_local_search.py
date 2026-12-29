from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from store.local_search import build
from store.models import Product


class Command(BaseCommand):
    help = 'Build or refresh the local-only semantic product index.'

    def handle(self, **options):
        if not settings.PILOT_SEARCH_MODEL or not settings.PILOT_SEARCH_INDEX:
            raise CommandError('Set the local model folder and index file first.')
        # كل غير المحذوف (حتى المخفي): مساعد الإدارة يبحث فيه، وبوت الزبائن يصفّي لمنتجات الموقع فقط
        rows = Product.objects.visible().order_by('pk').values(
            'pk', 'name', 'sku', 'description', 'specifications', 'category__name'
        ).iterator()
        total, changed = build(rows, settings.PILOT_SEARCH_MODEL, settings.PILOT_SEARCH_INDEX)
        self.stdout.write(self.style.SUCCESS(f'Indexed {total} products; encoded {changed}.'))

