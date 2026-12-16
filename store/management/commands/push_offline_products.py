"""يرسل أسماء وحافظات وأسعار المنتجات من الموقع إلى حاسبات الأوفلاين (مرة واحدة أو عند الحاجة).

  python manage.py push_offline_products            ← معاينة فقط
  python manage.py push_offline_products --apply    ← إرسال فعلي

ما دقّقه إنسان (بالتقليب أو من الإدارة) يُرسل اسمه وأسعاره وحافظته.
غيره تُرسل أسعاره وحافظته فقط ويبقى اسمه بالأوفلاين كما هو (الأسماء المحسّنة آلياً لم يؤكدها أحد بعد).
"""
from django.core.management.base import BaseCommand

from store.models import Product, StockCheck
from store.pos_sync import push_products_to_offline

AI = 'الذكاء الاصطناعي'


class Command(BaseCommand):
    help = 'مزامنة الاسم والحافظة والأسعار من الموقع إلى حاسبات الأوفلاين'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='إرسال فعلي (بدونها: معاينة)')
        parser.add_argument('--show', type=int, default=15, help='عدد الأمثلة المعروضة')

    def handle(self, *args, **opts):
        checked = set(StockCheck.objects.filter(undone=False, action='ok').values_list('product_id', flat=True))
        products = list(Product.objects.filter(deleted_at__isnull=True).order_by('pk'))
        human = [p for p in products if p.pk in checked or (p.verified_by and p.verified_by != AI)]
        hids = {p.pk for p in human}
        others = [p for p in products if p.pk not in hids]
        dry = not opts['apply']
        rep_h, rep_o = [], []
        n_h = push_products_to_offline(human, user_name='مزامنة التقليب', dry_run=dry, report=rep_h)
        n_o = push_products_to_offline(others, user_name='مزامنة الأسعار', keep_name=True, dry_run=dry, report=rep_o)

        def diff_kinds(rows):
            k = {'name': 0, 'sell': 0, 'buy': 0, 'sku': 0}
            for p, off, new in rows:
                k['name'] += str(off.get('name') or '').strip() != new['name'].strip()
                k['sell'] += abs(float(off.get('sell_price') or 0) - new['sell_price']) > 0.5
                k['buy'] += abs(float(off.get('buy_price') or 0) - new['buy_price']) > 0.5
                k['sku'] += str(off.get('sku') or '') != new['sku']
            return k

        self.stdout.write(f'مدقَّقة بشرياً: {len(human)} — تختلف عن الأوفلاين: {len(rep_h)} {diff_kinds(rep_h)}')
        self.stdout.write(f'غيرها: {len(others)} — تختلف (أسعار/حافظة): {len(rep_o)} {diff_kinds(rep_o)}')
        for p, off, new in (rep_h + rep_o)[:opts['show']]:
            bits = []
            if str(off.get('name') or '').strip() != new['name'].strip():
                bits.append(f"اسم: «{str(off.get('name') or '')[:40]}» ← «{new['name'][:50]}»")
            if abs(float(off.get('sell_price') or 0) - new['sell_price']) > 0.5:
                bits.append(f"بيع: {off.get('sell_price')} ← {new['sell_price']:.0f}")
            if abs(float(off.get('buy_price') or 0) - new['buy_price']) > 0.5:
                bits.append(f"شراء: {off.get('buy_price')} ← {new['buy_price']:.0f}")
            if str(off.get('sku') or '') != new['sku']:
                bits.append(f"حافظة: «{off.get('sku') or ''}» ← «{new['sku']}»")
            self.stdout.write(f'  #{p.pk} [{p.sku}] ' + ' · '.join(bits))
        if dry:
            self.stdout.write('معاينة فقط — أضف --apply للإرسال.')
        else:
            self.stdout.write(f'أُرسل {n_h + n_o} منتجاً إلى حاسبات الأوفلاين.')
