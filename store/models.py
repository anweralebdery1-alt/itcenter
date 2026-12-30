import json
import io
import logging
import os
import uuid
from django.db import models
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils import timezone
from .image_processing import prepare_product_image


logger = logging.getLogger(__name__)

try:
    from PIL import Image
except Exception:  # Pillow غير متوفر → نتجاوز الضغط بهدوء
    Image = None


def _compress_imagefield(field_file, max_dim=1200, quality=82):
    """يصغّر ويضغط الصورة ليكون الموقع أخف على الزبائن.
    يُعيد (buffer, ext) أو None عند الفشل."""
    if Image is None:
        return None
    try:
        field_file.seek(0)
        img = Image.open(field_file)
        img.load()
    except Exception:
        return None

    has_alpha = img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info)
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)

    buffer = io.BytesIO()
    if has_alpha:
        # نُبقي الشفافية → PNG مُحسّن
        img.convert('RGBA').save(buffer, format='PNG', optimize=True)
        ext = 'png'
    else:
        img.convert('RGB').save(buffer, format='JPEG', quality=quality, optimize=True, progressive=True)
        ext = 'jpg'
    buffer.seek(0)
    return buffer, ext


class ImageCompressMixin(models.Model):
    """يضغط حقول الصور تلقائياً عند رفع ملف جديد فقط (لا يلمس صوراً موجودة)."""
    image_fields = ('image',)

    class Meta:
        abstract = True

    def process_image_field(self, field_name, field_file):
        return _compress_imagefield(field_file)

    def save(self, *args, **kwargs):
        for fname in self.image_fields:
            f = getattr(self, fname, None)
            # نضغط فقط الملفات المرفوعة حديثاً (غير المحفوظة بعد في التخزين)
            if f and not getattr(f, '_committed', True):
                result = self.process_image_field(fname, f)
                if result:
                    buffer, ext = result
                    base = os.path.splitext(os.path.basename(f.name))[0]
                    f.save(f"{base}.{ext}", ContentFile(buffer.read()), save=False)
        super().save(*args, **kwargs)
class Category(models.Model):
    name = models.CharField(max_length=200)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE, related_name='children')
    order = models.IntegerField(default=0, blank=True, verbose_name='أولوية الظهور',
                                help_text='الأصغر يظهر أولاً في شريط التصنيفات.')
    is_active = models.BooleanField(default=True, verbose_name='مفعّل')

    class Meta:
        ordering = ('order', 'name')
        verbose_name = 'تصنيف'
        verbose_name_plural = 'التصنيفات'

    def __str__(self):
        return self.full_path

    @property
    def full_path(self):
        """المسار كاملاً: «الأب › الابن › الحفيد» مهما تعمّق."""
        names = [self.name]
        node = self
        seen = {self.pk}
        while node.parent_id and node.parent_id not in seen:
            seen.add(node.parent_id)
            node = node.parent
            names.append(node.name)
        return ' › '.join(reversed(names))

    def ancestor_ids(self):
        """معرّفات الآباء من الأقرب إلى الجذر."""
        ids = []
        node = self
        while node.parent_id and node.parent_id not in ids and node.parent_id != self.pk:
            ids.append(node.parent_id)
            node = node.parent
        return ids

    def descendant_ids(self):
        """معرّف هذا التصنيف وكل ما تحته مهما تعمّق (للتصفية في المتجر)."""
        ids = [self.pk]
        frontier = [self.pk]
        while frontier:
            children = list(
                Category.objects.filter(parent_id__in=frontier)
                .exclude(pk__in=ids)
                .values_list('id', flat=True)
            )
            if not children:
                break
            ids.extend(children)
            frontier = children
        return ids

    def clean(self):
        """يمنع أن يصير التصنيف أباً لنفسه أو لأحد آبائه — حلقة تُجمّد الشجرة."""
        if self.parent_id and self.pk:
            if self.parent_id == self.pk:
                raise ValidationError({'parent': 'لا يمكن أن يكون التصنيف أباً لنفسه.'})
            if self.pk in Category.objects.get(pk=self.parent_id).ancestor_ids():
                raise ValidationError(
                    {'parent': 'لا يمكن نقل التصنيف تحت أحد فروعه.'})

class SiteSettings(ImageCompressMixin, models.Model):
    image_fields = ('logo', 'hero_image')
    site_name = models.CharField(max_length=200, default='متجر المكونات')
    tagline = models.CharField(max_length=300, default='كل ما تحتاجه من قطع ومستلزمات إلكترونية')
    hero_title = models.CharField(max_length=300, default='مكونات إلكترونية جاهزة للطلب')
    hero_subtitle = models.TextField(default='تصفح المنتجات المتوفرة في المخزن واطلبها بنظام الدفع عند الاستلام.')
    phone = models.CharField(max_length=50, blank=True, verbose_name='هاتف أول')
    phone_label = models.CharField(max_length=60, blank=True, default='د. أنور',
        verbose_name='اسم صاحب الهاتف الأول', help_text='يظهر قبل الرقم الأول في الهيدر، مثل: د. أنور.')
    phone2 = models.CharField(max_length=50, blank=True, verbose_name='هاتف ثانٍ')
    phone2_label = models.CharField(max_length=60, blank=True, default='د. مهند',
        verbose_name='اسم صاحب الهاتف الثاني', help_text='يظهر قبل الرقم الثاني في الهيدر، مثل: د. مهند.')
    whatsapp = models.CharField(max_length=50, blank=True)
    address = models.CharField(max_length=300, blank=True)
    logo = models.ImageField(upload_to='site/', blank=True, null=True)
    hero_image = models.ImageField(upload_to='site/', blank=True, null=True)
    primary_color = models.CharField(max_length=20, default='#0B4EA2')
    accent_color = models.CharField(max_length=20, default='#FF8A00')
    meta_description = models.CharField(
        max_length=300, blank=True, verbose_name='وصف الموقع لمحركات البحث (Meta Description)',
        help_text='وصف مختصر (حتى 160 حرفاً) يظهر في نتائج بحث جوجل للصفحة الرئيسية.')
    meta_keywords = models.CharField(
        max_length=300, blank=True, verbose_name='كلمات مفتاحية',
        help_text='كلمات يفصل بينها فاصلة، مثل: أردوينو, حسّاسات, روبوت, قطع إلكترونية.')
    google_site_verification = models.CharField(
        max_length=200, blank=True, verbose_name='رمز التحقق من Google Search Console',
        help_text='الصق قيمة "content" من وسم التحقق google-site-verification فقط.')
    # ---- التسعير التلقائي: الأساس دولاري ثم يُضرب بسعر الصرف والهوامش ----
    usd_rate = models.FloatField(
        default=1600, verbose_name='سعر صرف الدولار (دينار لكل دولار)',
        help_text='كم ديناراً يساوي الدولار الواحد. منه يُحوَّل السعر الدولاري إلى سعر الشراء.')
    # قديمة — لم تعد تُستعمل في الحساب (حلّت محلها الشرائح أدناه)، تبقى للأرشفة فقط
    shipping_margin_pct = models.FloatField(default=30, editable=False, verbose_name='هامش الشحن القديم %')
    profit_margin_pct = models.FloatField(default=35, editable=False, verbose_name='هامش الربح القديم %')
    # ---- شرائح التسعير حسب السعر الدولاري: لكل شريحة نسبة نقل ونسبة ربح ----
    tier1_max_usd = models.FloatField(default=1, verbose_name='الشريحة 1 — أقل من ($)')
    tier1_ship_pct = models.FloatField(default=50, verbose_name='نقل %')
    tier1_profit_pct = models.FloatField(default=35, verbose_name='ربح %')
    tier2_max_usd = models.FloatField(default=3, verbose_name='الشريحة 2 — أقل من ($)')
    tier2_ship_pct = models.FloatField(default=45, verbose_name='نقل %')
    tier2_profit_pct = models.FloatField(default=35, verbose_name='ربح %')
    tier3_max_usd = models.FloatField(default=10, verbose_name='الشريحة 3 — أقل من ($)')
    tier3_ship_pct = models.FloatField(default=40, verbose_name='نقل %')
    tier3_profit_pct = models.FloatField(default=35, verbose_name='ربح %')
    tier4_max_usd = models.FloatField(default=15, verbose_name='الشريحة 4 — أقل من ($)')
    tier4_ship_pct = models.FloatField(default=35, verbose_name='نقل %')
    tier4_profit_pct = models.FloatField(default=35, verbose_name='ربح %')
    # المواد الغالية (بيعها فوق ~50 ألف): نقل وربح أقل كلما غلا السعر
    tier5_max_usd = models.FloatField(default=40, verbose_name='الشريحة 5 — أقل من ($)')
    tier5_ship_pct = models.FloatField(default=20, verbose_name='نقل %')
    tier5_profit_pct = models.FloatField(default=30, verbose_name='ربح %')
    tier6_max_usd = models.FloatField(default=80, verbose_name='الشريحة 6 — أقل من ($)')
    tier6_ship_pct = models.FloatField(default=15, verbose_name='نقل %')
    tier6_profit_pct = models.FloatField(default=20, verbose_name='ربح %')
    tier7_ship_pct = models.FloatField(default=10, verbose_name='الشريحة 7 (ما فوق ذلك) — نقل %')
    tier7_profit_pct = models.FloatField(default=10, verbose_name='ربح %')
    # ---- تقريب سعر البيع للأعلى ----
    round_threshold = models.FloatField(
        default=500, verbose_name='حدّ التقريب (د.ع)',
        help_text='سعر البيع حتى هذا الرقم (ومساوٍ له) يُقرَّب للأعلى بالخطوة الصغيرة، وما فوقه بالخطوة الكبيرة.')
    round_step_low = models.PositiveIntegerField(default=50, verbose_name='تقريب الأسعار الصغيرة لأعلى (د.ع)')
    round_step_high = models.PositiveIntegerField(default=250, verbose_name='تقريب الأسعار الكبيرة لأعلى (د.ع)')
    delivery_fee = models.FloatField(
        default=6000, verbose_name='أجور التوصيل (د.ع)',
        help_text='تُضاف لكل طلب من الموقع لكل المحافظات (عدا المذكورة أدناه). ضع 0 لإلغائها.')
    delivery_fees_by_province = models.TextField(
        default='النجف = 4000', blank=True, verbose_name='أجور توصيل خاصة لمحافظات',
        help_text='سطر لكل محافظة بالشكل: النجف = 4000 — المحافظات غير المذكورة تأخذ الأجور العامة أعلاه.')
    # بوت الدردشة: متى يعود للرد إن انشغل الموظف
    bot_wait_minutes = models.PositiveIntegerField(
        default=10, verbose_name='يعود البوت للرد بعد (دقيقة) إن لم يرد الموظف',
        help_text='حين يطلب الزبون موظفاً ولا يرد أحد خلال هذه المدة، يرجع البوت يجيبه (وتبقى المحادثة بانتظاركم).')
    bot_staff_idle_minutes = models.PositiveIntegerField(
        default=30, verbose_name='يعود البوت بعد آخر رد للموظف بـ (دقيقة)',
        help_text='بعد أن يرد الموظف، يسكت البوت. إن عاد الزبون يسأل بعد هذه المدة من آخر رد للموظف يجيبه البوت.')
    # أجوبة البوت الجاهزة لأسئلة المحل العامة (تُترك فارغة ← يحوّل السؤال للموظف)
    work_hours = models.CharField(
        max_length=200, blank=True, default='مساءً من 6 إلى 10', verbose_name='أوقات الدوام (لجواب البوت)',
        help_text='يجيب بها البوت حين يسأل الزبون «شوكت تفتحون؟» أو «أوقات الدوام». فارغ = يحوّل السؤال للموظف.')
    delivery_time = models.CharField(
        max_length=200, blank=True, default='عادةً يوصل الطلب ثاني يوم', verbose_name='مدة وصول الطلب (لجواب البوت)',
        help_text='يجيب بها البوت حين يسأل الزبون «شوكت يوصل الطلب؟». فارغ = يحوّل السؤال للموظف.')
    bot_llm = models.BooleanField(
        default=True, verbose_name='النموذج اللغوي المحلي يساعد البوت والمساعد',
        help_text='حين لا يفهم البوت أو مساعد القطع طلباً، يسأل نموذجاً لغوياً صغيراً يعمل على السيرفر نفسه '
                  '(بالخلفية، بضع ثوانٍ) ثم يقترح القطع الموجودة فعلاً. أطفئه إن ثقل السيرفر.')
    # بداية جولة «تدقيق المنتجات بالتقليب» الحالية: ما قُلّب قبلها يعود للتدقيق
    check_round_at = models.DateTimeField(null=True, blank=True, editable=False,
                                          verbose_name='بداية جولة التدقيق')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'إعدادات الموقع'
        verbose_name_plural = 'إعدادات الموقع'

    def __str__(self):
        return self.site_name

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def whatsapp_intl(self):
        """رقم واتساب بصيغة دولية (9647...) من حقل واتساب فقط (لا يرجع لحقل الهاتف).
        يقتطع أول رقم إن احتوى الحقل أكثر من رقم — أرقام العراق: 10 خانات محلية تبدأ بـ7."""
        d = ''.join(ch for ch in (self.whatsapp or '') if ch.isdigit())
        if not d:
            return ''
        if d.startswith('964'):
            d = d[:13]        # 964 + 10 خانات
        elif d.startswith('0'):
            d = d[1:11]       # أزل الصفر ثم خذ 10 خانات
        else:
            d = d[:10]
        return d if d.startswith('964') else '964' + d

    def clean(self):
        from django.core.exceptions import ValidationError
        bounds = [self.tier1_max_usd, self.tier2_max_usd, self.tier3_max_usd,
                  self.tier4_max_usd, self.tier5_max_usd, self.tier6_max_usd]
        bounds = [b or 0 for b in bounds]
        if not (0 < bounds[0] and all(x < y for x, y in zip(bounds, bounds[1:]))):
            raise ValidationError('حدود الشرائح يجب أن تكون تصاعدية: الشريحة 1 < 2 < 3 < 4 < 5 < 6 (وأكبر من صفر).')
        from .iraq_areas import PROVINCES
        for line in (self.delivery_fees_by_province or '').splitlines():
            if not line.strip():
                continue
            name = line.replace(':', '=').split('=')[0].strip()
            if name not in PROVINCES or name not in self.province_fees():
                raise ValidationError({'delivery_fees_by_province':
                                       f'السطر «{line.strip()}» غير صحيح — اكتبه هكذا: النجف = 4000 (باسم محافظة صحيح).'})

    def province_fees(self):
        """{المحافظة: الأجور} من حقل «أجور توصيل خاصة» — الأسطر غير الصحيحة تُتجاهل."""
        out = {}
        for line in (self.delivery_fees_by_province or '').splitlines():
            for sep in ('=', ':', '：'):
                if sep in line:
                    name, _, value = line.partition(sep)
                    break
            else:
                continue
            name = name.strip()
            try:
                fee = float(value.strip().replace(',', '').replace('٬', ''))
            except ValueError:
                continue
            if name and fee >= 0:
                out[name] = fee
        return out

    def delivery_fee_for(self, province=None):
        """أجور التوصيل لمحافظة (أو العامة إن لم تُعرف المحافظة)."""
        general = max(0.0, float(self.delivery_fee or 0))
        if province:
            return self.province_fees().get(province.strip(), general)
        return general

    def delivery_fee_text(self):
        """«6,000 د.ع لكل المحافظات (النجف 4,000 د.ع)» — للنصوص الظاهرة للزبون."""
        general = self.delivery_fee_for()
        if not general and not self.province_fees():
            return 'مجاني لكل المحافظات'
        main = f'{int(general):,} د.ع لكل المحافظات' if general else 'مجاني لكل المحافظات'
        extra = '، '.join(f'{name} {int(fee):,} د.ع' if fee else f'{name} مجاناً'
                         for name, fee in self.province_fees().items())
        return f'{main} ({extra})' if extra else main

    def round_sell(self, x):
        """تقريب سعر البيع للأعلى: حتى الحدّ بالخطوة الصغيرة (50)، وفوقه بالكبيرة (250)."""
        import math
        x = round(x or 0, 6)
        if x <= 0:
            return 0
        step = (self.round_step_high if x > (self.round_threshold or 0) else self.round_step_low) or 50
        return int(math.ceil(x / step) * step)

    def price_tiers(self):
        """قائمة الشرائح: (من $، إلى $ أو None، نقل %، ربح %)."""
        bounds = [0, self.tier1_max_usd, self.tier2_max_usd, self.tier3_max_usd,
                  self.tier4_max_usd, self.tier5_max_usd, self.tier6_max_usd, None]
        out = []
        for i in range(1, 8):
            out.append((bounds[i - 1], bounds[i], getattr(self, f'tier{i}_ship_pct') or 0,
                        getattr(self, f'tier{i}_profit_pct') or 0))
        return out

    def tier_for(self, usd):
        """(نقل %، ربح %) للسعر الدولاري المعطى."""
        for lo, hi, ship, profit in self.price_tiers():
            if hi is None or (usd or 0) < hi:
                return ship, profit
        return self.tier7_ship_pct or 0, self.tier7_profit_pct or 0

    def usd_from_buy(self, buy, ship_override=None):
        """عكس المعادلة: السعر الدولاري الذي يعطي سعر الشراء هذا. مع الشرائح نجرّب كل
        شريحة ونأخذ التي يقع الناتج داخل حدودها."""
        rate = self.usd_rate or 0
        if not rate or not buy:
            return None
        if ship_override is not None:
            return round(buy / (rate * (1 + ship_override / 100.0)), 4)
        for lo, hi, ship, _ in self.price_tiers():
            usd = buy / (rate * (1 + ship / 100.0))
            if usd >= (lo or 0) and (hi is None or usd < hi):
                return round(usd, 4)
        return round(buy / (rate * (1 + (self.tier7_ship_pct or 0) / 100.0)), 4)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # تغيير سعر الصرف أو الهوامش يعيد تسعير كل منتج له أساس دولاري
        try:
            self.reprice_products()
        except Exception:
            logger.exception('reprice_products failed after SiteSettings.save')

    def reprice_products(self):
        """يعيد حساب سعر الشراء والبيع لكل منتج يملك سعراً دولارياً وفق سعر
        الصرف والهوامش الحالية. يرجع عدد المنتجات التي تغيّرت أسعارها."""
        products = list(
            Product.objects.filter(price_usd__isnull=False, price_locked=False).exclude(price_usd=0))
        changed = []
        for p in products:
            res = p.compute_prices(self)
            if res and (p.buy_price, p.sell_price) != res:
                p.buy_price, p.sell_price = res
                changed.append(p)
        if changed:
            Product.objects.bulk_update(changed, ['buy_price', 'sell_price'])
            # الأسعار الجديدة تصل حاسبات الأوفلاين، مع إبقاء أسمائها هناك كما هي
            from .pos_sync import push_products_to_offline
            push_products_to_offline(changed, user_name='إعادة التسعير', keep_name=True)
        return len(changed)


class ProductQuerySet(models.QuerySet):
    def visible(self):
        """المنتجات غير المحذوفة من نقطة البيع (للاستخدام الداخلي والإدارة)."""
        return self.filter(deleted_at__isnull=True)

    def storefront(self):
        """المنتجات التي يراها الزبون في الموقع: غير محذوفة ومعتمدة يدوياً فقط.
        أي منتج جديد/غير مفحوص لا يظهر للزبائن حتى تؤشّره «تم الفحص» في صفحة المراجعة."""
        return self.filter(deleted_at__isnull=True, reviewed=True)


class Product(ImageCompressMixin, models.Model):
    image_fields = ('image',)
    objects = ProductQuerySet.as_manager()
    # مفتاح المزامنة الموحّد بين الموقع والحاسبتين — يسمح بتكرار الـSKU
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    # معرف المنتج في برنامج الأوفلاين (المزامنة القديمة) — يبقى للتوافق فقط
    local_id = models.IntegerField(null=True, blank=True, unique=True, db_index=True)
    # حذف منطقي: المنتج المحذوف من نقطة البيع يختفي من المتجر ولا يُمسح صفّه،
    # وإلا عاد من جديد عند أول مزامنة من الحاسبة الأخرى.
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name='تاريخ الحذف')
    # طابع آخر تعديل كما أرسلته نقطة البيع — يُستخدم لحسم التعارض (الأحدث يفوز)
    pos_updated_at = models.CharField(max_length=40, blank=True, editable=False)
    sku = models.CharField(max_length=100, blank=True)
    name = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    specifications = models.JSONField(default=dict, blank=True)
    image = models.ImageField(upload_to='products/', blank=True, null=True)
    # نسخة مصغّرة خفيفة جداً للعرض في قوائم المنتجات (تُولَّد تلقائياً)
    thumbnail = models.ImageField(upload_to='products/thumbs/', blank=True, null=True, editable=False)
    price_usd = models.FloatField(
        null=True, blank=True, verbose_name='السعر الدولاري (المصدر)',
        help_text='تكلفة المنتج بالدولار من علي إكسبريس/علي بابا. منه يُحسب سعر '
                  'الشراء والبيع تلقائياً وفق سعر الصرف والهوامش في إعدادات الموقع.')
    shipping_pct = models.FloatField(
        null=True, blank=True, verbose_name='هامش النقل الخاص %',
        help_text='اتركه فارغاً ليتبع شرائح النقل في إعدادات الموقع (حسب سعره الدولاري). '
                  'اكتب رقماً فقط إن أردت نسبة ثابتة لهذا المنتج وحده لا تتغيّر مع الشرائح.')
    sell_floor = models.FloatField(
        null=True, blank=True, verbose_name='أدنى سعر بيع',
        help_text='سعر البيع المحسوب لا ينزل عن هذا الرقم (مثلاً سعر أردنك). فارغ = بلا حدّ.')
    price_locked = models.BooleanField(
        default=False, verbose_name='سعر يدوي (لا يُعاد تسعيره)',
        help_text='يُؤشَّر تلقائياً حين يُعدَّل السعر من برنامج الأوفلاين، فلا تكتب إعادة التسعير '
                  'التلقائي فوقه. أزل التأشير ليعود المنتج إلى خطة التسعير.')
    buy_price = models.FloatField(default=0)
    sell_price = models.FloatField(default=0)
    quantity = models.IntegerField(default=0)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL)
    is_offer = models.BooleanField(default=False)
    is_featured = models.BooleanField(default=False, verbose_name='منتج مميّز')
    featured_priority = models.IntegerField(default=0, blank=True, verbose_name='أولوية الظهور',
                                            help_text='الأعلى يظهر أولاً بين المنتجات المميّزة')
    views_count = models.PositiveIntegerField(default=0, verbose_name='عدد المشاهدات')
    # حقول المراجعة والمقارنة — يديرها الموقع وحده، والمزامنة لا تلمسها إطلاقاً.
    competitor_price = models.FloatField(
        null=True, blank=True, verbose_name='سعر المنافس',
        help_text='معدّل سعر المنافسين (أوروك/أردنك). تقارن به لوحة الأسعار بالألوان. فارغ = لا مقارنة.')
    auto_filled = models.BooleanField(
        default=False, verbose_name='مملوء تلقائياً',
        help_text='مُلئ اسمه/سعره تلقائياً ويحتاج مراجعتك. صفِّ القائمة بهذا الحقل لمراجعة الدفعة.')
    needs_review = models.BooleanField(
        default=False, verbose_name='يحتاج انتباهاً',
        help_text='لم يُحدَّد اسمه/سعره بثقة — راجعه أولاً.')
    review_note = models.CharField(max_length=300, blank=True, verbose_name='ملاحظة المراجعة')
    # من دقّق المنتج وأكّده: اسم الشخص (انور، مهند…) أو «الذكاء الاصطناعي»
    verified_by = models.CharField(max_length=60, blank=True, verbose_name='دقّقه',
                                   help_text='يُملأ تلقائياً عند التأكيد من بطاقات التدقيق أو لوحة المنتجات.')
    verified_at = models.DateTimeField(null=True, blank=True, verbose_name='تاريخ التدقيق')
    reviewed = models.BooleanField(
        default=False, verbose_name='تم الفحص',
        help_text='أشّره عند مراجعتك للعنصر واعتماده. تأشيره يزيل علامة «يحتاج انتباهاً».')
    legacy_name = models.CharField(
        max_length=300, blank=True, editable=False,
        verbose_name='الاسم الأصلي (قبل التعديل)',
        help_text='الاسم كما أُدخل يدوياً في نقطة البيع قبل التسمية التلقائية — للأرشفة والمقارنة.')
    alibaba_url = models.URLField(
        max_length=600, blank=True, verbose_name='رابط علي بابا',
        help_text='رابط المنتج على علي بابا (خطة التسعير الثالثة — يُقارَن سعر الجملة).')
    aliexpress_url = models.URLField(
        max_length=600, blank=True, verbose_name='رابط علي إكسبريس',
        help_text='رابط المنتج على علي إكسبريس (مصدر سعر الشراء).')
    competitor_url = models.URLField(
        max_length=600, blank=True, verbose_name='رابط المنافس',
        help_text='رابط المنتج عند أردنك أو أي متجر عراقي (مصدر سعر المقارنة).')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'منتج'
        verbose_name_plural = '📦 المنتجات'

    def process_image_field(self, field_name, field_file):
        if field_name == 'image':
            try:
                return prepare_product_image(field_file)
            except Exception:
                logger.exception('Failed to add branding to product image')
                return _compress_imagefield(field_file)
        return super().process_image_field(field_name, field_file)

    def save(self, *args, **kwargs):
        img = getattr(self, 'image', None)
        new_image = bool(img) and not getattr(img, '_committed', True)
        if new_image:
            self.thumbnail = None  # صورة جديدة → أعد توليد المصغّرة
        super().save(*args, **kwargs)
        self._ensure_thumbnail()

    def _ensure_thumbnail(self):
        """يولّد نسخة مصغّرة خفيفة جداً من الصورة الرئيسية إن لم تكن موجودة."""
        if not self.image or self.thumbnail:
            return
        try:
            self.image.open('rb')
            result = _compress_imagefield(self.image, max_dim=430, quality=62)
        except Exception:
            logger.exception('thumbnail generation failed')
            return
        finally:
            try:
                self.image.close()
            except Exception:
                pass
        if not result:
            return
        buffer, ext = result
        base = os.path.splitext(os.path.basename(self.image.name))[0]
        self.thumbnail.save(f"{base}-thumb.{ext}", ContentFile(buffer.read()), save=False)
        super().save(update_fields=['thumbnail'])

    @staticmethod
    def _round50(x):
        """تقريب لأقرب 50 ديناراً."""
        return int(round(x / 50.0)) * 50

    def compute_prices(self, settings=None):
        """يحسب (سعر الشراء، سعر البيع) من السعر الدولاري وإعدادات الموقع.
        سعر الشراء = الدولاري × سعر الصرف × (1 + هامش النقل%)، وهامش النقل هو
        الخاص بالمنتج إن وُجد وإلا العام. سعر البيع = سعر الشراء × (1 + هامش
        الربح%)، ولا ينزل عن «أدنى سعر بيع»، ويُقرَّب للأعلى (50 حتى 500، و250 فوقها).
        يرجع None إن لا سعر دولاري أو كان السعر يدوياً (مقفلاً)."""
        if not self.price_usd or self.price_locked:
            return None
        s = settings or SiteSettings.load()
        buy = self.price_usd * (s.usd_rate or 0) * (1 + self.effective_shipping_pct(s) / 100.0)
        sell = max(buy * (1 + self.effective_profit_pct(s) / 100.0), self.sell_floor or 0)
        return self._round50(buy), s.round_sell(sell)

    def effective_shipping_pct(self, settings=None):
        """نسبة النقل: الخاصة بالمنتج إن كُتبت، وإلا حسب شريحة سعره الدولاري."""
        if self.shipping_pct is not None:
            return self.shipping_pct
        s = settings or SiteSettings.load()
        return s.tier_for(self.price_usd)[0]

    def effective_profit_pct(self, settings=None):
        s = settings or SiteSettings.load()
        return s.tier_for(self.price_usd)[1]

    def apply_pricing(self, settings=None, save=True):
        """يشتق سعر الشراء/البيع من السعر الدولاري ويخزّنهما. يرجع True إن طُبّق."""
        res = self.compute_prices(settings)
        if not res:
            return False
        self.buy_price, self.sell_price = res
        if save:
            super().save(update_fields=['buy_price', 'sell_price', 'updated_at'])
        return True

    @property
    def list_image_url(self):
        """رابط الصورة الخفيفة للقوائم (المصغّرة إن وُجدت وإلا الأصلية)."""
        if self.thumbnail:
            return self.thumbnail.url
        if self.image:
            return self.image.url
        return ''

    def __str__(self): return self.name

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse('product_detail', args=[self.pk])

    @property
    def meta_description(self):
        text = (self.description or '').strip()
        if not text:
            text = self.name
        text = ' '.join(text.split())
        return text[:160]


# أقصى عدد صور للمنتج: الرئيسية + الباقي في المعرض
MAX_PRODUCT_IMAGES = 10
MAX_GALLERY_IMAGES = MAX_PRODUCT_IMAGES - 1


class ProductReview(Product):
    """نفس جدول المنتجات — تفتح صفحة إدارة مخصّصة لمراجعة وتسعير المنتجات
    (مقارنة الاسم القديم/الجديد والصورة وأسعار الشراء/البيع وروابط المصادر)."""
    class Meta:
        proxy = True
        verbose_name = 'مراجعة وتسعير منتج'
        verbose_name_plural = '⭐ مراجعة وتسعير المنتجات'


class ProductImage(ImageCompressMixin, models.Model):
    image_fields = ('image',)
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='gallery_images',
    )
    image = models.ImageField(upload_to='products/gallery/')
    position = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_GALLERY_IMAGES)],
    )
    alt_text = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('position', 'id')
        verbose_name = 'صورة إضافية للمنتج'
        verbose_name_plural = 'صور المنتج الإضافية'

    def clean(self):
        super().clean()
        if self.product_id:
            existing = ProductImage.objects.filter(product_id=self.product_id)
            if self.pk:
                existing = existing.exclude(pk=self.pk)
            if existing.count() >= MAX_GALLERY_IMAGES:
                raise ValidationError(
                    f'الحد الأقصى {MAX_PRODUCT_IMAGES} صور للمنتج الواحد.'
                )

    def process_image_field(self, field_name, field_file):
        if field_name == 'image':
            try:
                return prepare_product_image(field_file)
            except Exception:
                logger.exception('Failed to add branding to gallery image')
                return _compress_imagefield(field_file)
        return super().process_image_field(field_name, field_file)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.product} - صورة {self.position}'


class Review(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='reviews')
    name = models.CharField(max_length=120, verbose_name='الاسم')
    phone = models.CharField(max_length=50, blank=True, verbose_name='هاتف المقيّم')
    rating = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1), MaxValueValidator(5)], verbose_name='التقييم (نجوم)')
    comment = models.TextField(blank=True, verbose_name='التعليق')
    is_approved = models.BooleanField(default=True, verbose_name='معتمَد للنشر')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'تقييم'
        verbose_name_plural = 'التقييمات'

    def __str__(self):
        return f'{self.product} - {self.rating}★ - {self.name}'


class PushSubscription(models.Model):
    """اشتراك إشعارات ويب لجهاز الأدمن (المثبِّت للموقع كتطبيق)."""
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    label = models.CharField(max_length=120, blank=True, verbose_name='الجهاز/الاسم')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'اشتراك إشعارات'
        verbose_name_plural = 'اشتراكات الإشعارات'

    def __str__(self):
        return self.label or self.endpoint[:40]


class Customer(models.Model):
    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL)
    phone = models.CharField(max_length=50, unique=True)
    full_name = models.CharField(max_length=255, blank=True)
    province = models.CharField(max_length=100, blank=True)
    district = models.CharField(max_length=100, blank=True, verbose_name='المنطقة / القضاء')
    address = models.TextField(blank=True)
    landmark = models.CharField(max_length=200, blank=True, verbose_name='أقرب نقطة دالة')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'زبون'
        verbose_name_plural = '👥 الزبائن'

    def __str__(self):
        return self.full_name or self.phone


class PhoneOTP(models.Model):
    phone = models.CharField(max_length=50)
    code = models.CharField(max_length=6)
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'رمز تحقق هاتف'
        verbose_name_plural = 'رموز تحقق الهاتف'

    def is_valid(self):
        return not self.is_used and timezone.now() <= self.created_at + timezone.timedelta(minutes=10)

    def __str__(self):
        return f"{self.phone} - {self.code}"


class Order(models.Model):
    PAYMENT_CHOICES = [('cod', 'الدفع عند الاستلام'), ('card', 'دفع إلكتروني')]
    STATUS_CHOICES = [
        ('pending', 'قيد المراجعة'),
        ('confirmed', 'مؤكد'),
        ('prepared', 'تم التجهيز'),
        ('shipped', 'قيد التوصيل'),
        ('delivered', 'تم التسليم'),
        ('paid', 'مدفوع'),
        ('cancelled', 'ملغي'),
    ]
    CANCELLED_BY_CHOICES = [('customer', 'الزبون'), ('admin', 'الإدارة'), ('pos', 'البرنامج')]
    # يستطيع الزبون إلغاء طلبه بنفسه ما دام لم يُجهَّز بعد
    CUSTOMER_CANCELLABLE = ('pending', 'confirmed')
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL)
    full_name = models.CharField(max_length=255, verbose_name='الاسم')
    phone = models.CharField(max_length=50, verbose_name='الهاتف')
    province = models.CharField(max_length=100, verbose_name='المحافظة')
    district = models.CharField(max_length=100, blank=True, verbose_name='المنطقة / القضاء')
    address = models.TextField(verbose_name='العنوان')
    landmark = models.CharField(max_length=200, blank=True, verbose_name='أقرب نقطة دالة')
    payment_method = models.CharField(max_length=20, choices=PAYMENT_CHOICES, default='cod',
                                      verbose_name='طريقة الدفع')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending',
                              verbose_name='الحالة')
    subtotal = models.FloatField(default=0, verbose_name='مجموع المواد')
    delivery_fee = models.FloatField(default=0, verbose_name='أجور التوصيل')
    total = models.FloatField(default=0, verbose_name='الإجمالي')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='التاريخ')
    # تجهيز الطلب من برنامج الأوفلاين: يتحول لوصل بيع رسمي هناك
    prepared_at = models.DateTimeField(null=True, blank=True, verbose_name='وقت التجهيز')
    pos_receipt_no = models.CharField(max_length=30, blank=True, verbose_name='رقم الوصل في البرنامج')
    # أُعيدت كميات الطلب للمخزون (عند الإلغاء) — حتى لا تُعاد مرتين
    stock_released = models.BooleanField(default=False, editable=False)
    cancelled_at = models.DateTimeField(null=True, blank=True, verbose_name='وقت الإلغاء')
    cancelled_by = models.CharField(max_length=20, blank=True, choices=CANCELLED_BY_CHOICES,
                                    verbose_name='ألغاه')
    cancel_reason = models.CharField(max_length=300, blank=True, verbose_name='سبب الإلغاء')

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'طلب'
        verbose_name_plural = '🧾 الطلبات'

    def __str__(self):
        return f"طلب #{self.id} — {self.full_name}"

    @property
    def items_subtotal(self):
        """مجموع المواد — للطلبات القديمة (قبل حقل subtotal) يُحسب من العناصر."""
        if self.subtotal:
            return self.subtotal
        return sum(float(i.line_total or 0) for i in self.items.all())

    @property
    def address_line(self):
        """العنوان كاملاً بلا المحافظة: المنطقة — العنوان — قرب النقطة الدالة."""
        parts = [self.district, self.address]
        line = ' — '.join(p.strip() for p in parts if p and p.strip())
        if self.landmark and self.landmark.strip():
            line += f' — أقرب نقطة دالة: {self.landmark.strip()}'
        return line

    @property
    def customer_can_cancel(self):
        return self.status in self.CUSTOMER_CANCELLABLE and not self.prepared_at

    @property
    def timeline(self):
        """مراحل الطلب كما يراها الزبون: [(العنوان, منجزة؟, حالية؟)]."""
        steps = [('pending', 'استلمنا طلبك'), ('confirmed', 'تم التأكيد'),
                 ('prepared', 'تم التجهيز'), ('shipped', 'قيد التوصيل'),
                 ('delivered', 'تم التسليم')]
        order = [s for s, _ in steps]
        status = 'delivered' if self.status == 'paid' else self.status
        idx = order.index(status) if status in order else 0
        return [{'label': label, 'done': i <= idx, 'current': i == idx}
                for i, (_, label) in enumerate(steps)]


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL)
    product_sku = models.CharField(max_length=100)
    product_name = models.CharField(max_length=300)
    price = models.FloatField(default=0)
    quantity = models.IntegerField(default=1)
    line_total = models.FloatField(default=0)

    class Meta:
        verbose_name = 'عنصر طلب'
        verbose_name_plural = 'عناصر الطلب'

    def __str__(self):
        return self.product_name

class SiteSection(ImageCompressMixin, models.Model):
    image_fields = ('image',)
    SECTION_TYPES = [
        ('electronics', 'قسم الإلكترونيات'),
        ('courses', 'الدورات التدريبية'),
        ('videos', 'فيديوهات تعليمية'),
        ('about', 'حول المركز'),
        ('custom', 'بطاقة مخصصة'),
    ]
    title = models.CharField(max_length=200)
    section_type = models.CharField(max_length=30, choices=SECTION_TYPES, default='custom')
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='sections/', blank=True, null=True)
    url = models.CharField(max_length=300, blank=True)
    order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'قسم في الصفحة الرئيسية'
        verbose_name_plural = 'أقسام الصفحة الرئيسية'

    def __str__(self):
        return self.title


class Course(ImageCompressMixin, models.Model):
    image_fields = ('image',)
    title = models.CharField(max_length=250)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='courses/', blank=True, null=True)
    price = models.FloatField(default=0)
    duration = models.CharField(max_length=100, blank=True)
    trainer = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'دورة تدريبية'
        verbose_name_plural = '🎓 الدورات التدريبية'

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse('course_detail', args=[self.pk])

    @property
    def lectures_count(self):
        return self.lectures.count()


class CourseLecture(models.Model):
    """محاضرة ضمن دورة — تظهر مرقّمة بعنوانها في صفحة الدورة."""
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='lectures')
    order = models.IntegerField(default=0, verbose_name='الترتيب')
    title = models.CharField(max_length=250, verbose_name='عنوان المحاضرة')
    description = models.TextField(blank=True, verbose_name='تفاصيل المحاضرة')
    duration = models.CharField(max_length=60, blank=True, verbose_name='المدة',
                                help_text='اختياري، مثل: ساعتان.')

    class Meta:
        ordering = ('order', 'id')
        verbose_name = 'محاضرة'
        verbose_name_plural = 'محاضرات الدورة'

    def __str__(self):
        return self.title


class CourseMedia(ImageCompressMixin, models.Model):
    """صورة أو فيديو من دورات سابقة يُعرض في صفحة الدورة."""
    image_fields = ('image',)
    MEDIA_CHOICES = [('image', 'صورة'), ('video', 'فيديو YouTube')]
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='media')
    media_type = models.CharField(max_length=10, choices=MEDIA_CHOICES, default='image',
                                  verbose_name='النوع')
    image = models.ImageField(upload_to='courses/media/', blank=True, null=True, verbose_name='صورة')
    video_url = models.URLField(blank=True, verbose_name='رابط فيديو (YouTube)')
    caption = models.CharField(max_length=250, blank=True, verbose_name='تعليق')
    order = models.IntegerField(default=0, verbose_name='الترتيب')

    class Meta:
        ordering = ('order', 'id')
        verbose_name = 'صورة/فيديو للدورة'
        verbose_name_plural = 'صور وفيديوهات الدورة (من دورات سابقة)'

    def __str__(self):
        return self.caption or f'{self.get_media_type_display()} #{self.pk}'

    @property
    def youtube_id(self):
        import re
        m = re.search(r'(?:v=|youtu\.be/|/embed/|/shorts/|/live/)([A-Za-z0-9_-]{11})', self.video_url or '')
        return m.group(1) if m else ''

    @property
    def youtube_embed_url(self):
        vid = self.youtube_id
        return f'https://www.youtube.com/embed/{vid}' if vid else ''

    @property
    def thumb_url(self):
        if self.image:
            return self.image.url
        if self.youtube_id:
            return f'https://img.youtube.com/vi/{self.youtube_id}/hqdefault.jpg'
        return ''


class CourseRegistration(models.Model):
    """تسجيل زبون في دورة — يراجعه الأدمن ويؤكّده ليحقّ لصاحبه التقييم."""
    STATUS_CHOICES = [
        ('pending', 'بانتظار التأكيد'),
        ('confirmed', 'مؤكّد'),
        ('cancelled', 'ملغى'),
    ]
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='registrations')
    full_name = models.CharField(max_length=120, verbose_name='الاسم')
    phone = models.CharField(max_length=50, verbose_name='رقم الهاتف')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending',
                              verbose_name='الحالة')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        unique_together = ('course', 'phone')
        verbose_name = 'تسجيل دورة'
        verbose_name_plural = '📝 تسجيلات الدورات'

    def __str__(self):
        return f'{self.full_name} - {self.course}'


class CourseReview(models.Model):
    """تقييم دورة من زبون ثبت تسجيله فيها."""
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='reviews')
    name = models.CharField(max_length=120, verbose_name='الاسم')
    phone = models.CharField(max_length=50, blank=True, verbose_name='هاتف المقيّم')
    rating = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1), MaxValueValidator(5)], verbose_name='التقييم (نجوم)')
    comment = models.TextField(blank=True, verbose_name='التعليق')
    is_approved = models.BooleanField(default=True, verbose_name='معتمَد للنشر')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'تقييم دورة'
        verbose_name_plural = 'تقييمات الدورات'

    def __str__(self):
        return f'{self.name} - {self.course} ({self.rating}★)'


class EducationalVideo(ImageCompressMixin, models.Model):
    image_fields = ('thumbnail',)
    title = models.CharField(max_length=250)
    description = models.TextField(blank=True)
    video_url = models.URLField(blank=True)
    thumbnail = models.ImageField(upload_to='videos/', blank=True, null=True)
    components = models.TextField(blank=True, verbose_name='المكوّنات المطلوبة',
                                 help_text='اكتب مكوّناً في كل سطر.')
    wiring = models.TextField(blank=True, verbose_name='طريقة التوصيل',
                             help_text='كل توصيلة في سطر، مثل: طرف الحسّاس Trig ← الطرف 9.')
    code = models.TextField(blank=True, verbose_name='الكود (Arduino)')
    source = models.CharField(max_length=300, blank=True, verbose_name='المصدر',
                              help_text='اسم صاحب الفيديو/المصدر (للأمانة).')
    project_number = models.IntegerField(default=0, verbose_name='رقم المشروع',
                                        help_text='رقم متسلسل لتسهيل البحث عن المشروع.')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('project_number', 'id')
        verbose_name = 'فيديو تعليمي'
        verbose_name_plural = '🎬 الفيديوهات التعليمية'

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse('video_detail', args=[self.pk])

    @property
    def youtube_id(self):
        import re
        m = re.search(r'(?:v=|youtu\.be/|/embed/|/shorts/|/live/)([A-Za-z0-9_-]{11})', self.video_url or '')
        return m.group(1) if m else ''

    @property
    def youtube_embed_url(self):
        vid = self.youtube_id
        return f'https://www.youtube.com/embed/{vid}' if vid else ''

    @property
    def components_list(self):
        return [line.strip() for line in (self.components or '').splitlines() if line.strip()]

    @property
    def wiring_list(self):
        return [line.strip() for line in (self.wiring or '').splitlines() if line.strip()]

    @property
    def thumbnail_url(self):
        if self.thumbnail:
            return self.thumbnail.url
        if self.youtube_id:
            return f'https://img.youtube.com/vi/{self.youtube_id}/hqdefault.jpg'
        return ''


class GraduationProject(ImageCompressMixin, models.Model):
    """مشروع تخرّج مُنجَز سابقاً — يُعرض كمعرض مصنّف في صفحة المساعدة بمشاريع التخرج."""
    image_fields = ('image',)
    CATEGORY_CHOICES = [
        ('medical', 'أجهزة طبية'),
        ('computers', 'حاسبات'),
        ('electronics', 'إلكترونيات'),
        ('communications', 'اتصالات'),
        ('power', 'كهرباء وقدرة'),
        ('mechatronics', 'ميكاترونكس وروبوت'),
        ('iot', 'إنترنت الأشياء (IoT)'),
        ('ai', 'ذكاء اصطناعي ورؤية حاسوبية'),
        ('other', 'أخرى'),
    ]
    title = models.CharField(max_length=250, verbose_name='اسم المشروع')
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='other',
                                verbose_name='التصنيف')
    image = models.ImageField(upload_to='grad_projects/', blank=True, null=True,
                              verbose_name='صورة المشروع')
    description = models.TextField(blank=True, verbose_name='وصف المشروع',
                                   help_text='يظهر عند الضغط على صورة المشروع.')
    study_type = models.CharField(max_length=60, blank=True, verbose_name='نوع الدراسة',
                                  help_text='اختياري: بكالوريوس/ماجستير/دكتوراه…')
    year = models.CharField(max_length=20, blank=True, verbose_name='السنة')
    order = models.IntegerField(default=0, verbose_name='الترتيب')
    is_active = models.BooleanField(default=True, verbose_name='ظاهر في الموقع')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('order', '-created_at')
        verbose_name = 'مشروع تخرّج'
        verbose_name_plural = '🎓 مشاريع التخرّج'

    def __str__(self):
        return self.title

    @property
    def category_label(self):
        return dict(self.CATEGORY_CHOICES).get(self.category, self.category)


class ProjectHelpRequest(models.Model):
    """طلب مساعدة في مشروع تخرّج يُقدَّم من الزائر لنتواصل معه بأجور الخدمة."""
    STUDY_CHOICES = [
        ('bachelor', 'بكالوريوس'),
        ('master', 'ماجستير'),
        ('phd', 'دكتوراه'),
        ('institute', 'معهد'),
        ('mini', 'مشروع مصغّر (Mini Project)'),
        ('vocational', 'مهني'),
        ('other', 'أخرى'),
    ]
    STATUS_CHOICES = [
        ('new', 'جديد'),
        ('contacted', 'تم التواصل'),
        ('done', 'منجز'),
        ('cancelled', 'ملغى'),
    ]
    full_name = models.CharField(max_length=120, verbose_name='الاسم')
    phone = models.CharField(max_length=50, verbose_name='رقم الهاتف')
    specialization = models.CharField(max_length=150, verbose_name='الاختصاص')
    study_type = models.CharField(max_length=20, choices=STUDY_CHOICES, default='bachelor',
                                  verbose_name='نوع الدراسة')
    details = models.TextField(verbose_name='تفاصيل المشروع')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='new',
                              verbose_name='الحالة')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'طلب مساعدة مشروع'
        verbose_name_plural = '🧑‍🎓 طلبات مساعدة المشاريع'

    def __str__(self):
        return f'{self.full_name} — {self.get_study_type_display()}'

    @property
    def study_type_label(self):
        return dict(self.STUDY_CHOICES).get(self.study_type, self.study_type)


class DownloadableFile(models.Model):
    title = models.CharField(max_length=250)
    description = models.TextField(blank=True)
    file = models.FileField(upload_to='downloads/')
    video = models.ForeignKey(EducationalVideo, null=True, blank=True, on_delete=models.CASCADE, related_name='files')
    course = models.ForeignKey(Course, null=True, blank=True, on_delete=models.CASCADE, related_name='files')
    is_free = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'ملف للتحميل'
        verbose_name_plural = 'الملفات للتحميل'

    def __str__(self):
        return self.title


class TeamMember(ImageCompressMixin, models.Model):
    image_fields = ('image',)
    name = models.CharField(max_length=200)
    role = models.CharField(max_length=200, blank=True)
    bio = models.TextField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    facebook = models.URLField(blank=True)
    instagram = models.URLField(blank=True)
    linkedin = models.URLField(blank=True)
    image = models.ImageField(upload_to='team/', blank=True, null=True)
    order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'عضو فريق'
        verbose_name_plural = '👔 فريق العمل'

    def __str__(self):
        return self.name

class PosDevice(models.Model):
    """حاسبة نقطة بيع مصرّح لها بالمزامنة. لكل جهاز رمزه الخاص ليمكن إيقافه وحده."""
    device_id = models.CharField(max_length=64, unique=True, verbose_name='معرّف الجهاز')
    name = models.CharField(max_length=100, verbose_name='الاسم', help_text='مثل: حاسبة أنور')
    token = models.CharField(max_length=64, unique=True, verbose_name='رمز الاتصال')
    is_active = models.BooleanField(default=True, verbose_name='مفعّل')
    last_seen = models.DateTimeField(null=True, blank=True, verbose_name='آخر اتصال')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'جهاز نقطة بيع'
        verbose_name_plural = 'أجهزة نقاط البيع'

    def __str__(self):
        return self.name or self.device_id


class AppRelease(models.Model):
    """إصدار من برنامج نقطة البيع. ترفع ملف MSI هنا، فتكتشفه الحاسبات
    تلقائياً عند التشغيل وتعرض على المستخدم زر تحديث."""
    version = models.CharField(max_length=20, unique=True, verbose_name='رقم الإصدار',
                               help_text='مثل 1.3.2 — أرقام يفصلها نقاط')
    installer = models.FileField(upload_to='releases/', verbose_name='ملف التنصيب (MSI)')
    notes = models.TextField(blank=True, verbose_name='ما الجديد',
                             help_text='يظهر للمستخدم في نافذة التحديث. سطر لكل تغيير.')
    is_active = models.BooleanField(default=True, verbose_name='منشور',
                                    help_text='أزل العلامة لإيقاف توزيع هذا الإصدار فوراً.')
    is_mandatory = models.BooleanField(default=False, verbose_name='تحديث إلزامي',
                                       help_text='يُطلب التحديث بإلحاح ولا يُسمح بتأجيله.')
    sha256 = models.CharField(max_length=64, blank=True, editable=False,
                              verbose_name='بصمة الملف')
    size_bytes = models.BigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'إصدار البرنامج'
        verbose_name_plural = 'إصدارات البرنامج'

    def __str__(self):
        return f'v{self.version}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # نحسب البصمة بعد الحفظ ليكون الملف على القرص — بها تتأكد الحاسبة
        # أن ما نزّلته سليم وغير مبتور قبل تشغيله.
        if self.installer and not self.sha256:
            import hashlib
            digest = hashlib.sha256()
            size = 0
            self.installer.open('rb')
            try:
                for block in iter(lambda: self.installer.read(1024 * 1024), b''):
                    digest.update(block)
                    size += len(block)
            finally:
                self.installer.close()
            AppRelease.objects.filter(pk=self.pk).update(
                sha256=digest.hexdigest(), size_bytes=size)
            self.sha256 = digest.hexdigest()
            self.size_bytes = size

    @property
    def version_tuple(self):
        parts = []
        for chunk in str(self.version or '').split('.'):
            digits = ''.join(ch for ch in chunk if ch.isdigit())
            parts.append(int(digits) if digits else 0)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])


def _mobile_device_id():
    return f'mobile-{uuid.uuid4()}'


class MobilePosProfile(models.Model):
    """حساب البيع المباشر (صفحة /pos/ — من الهاتف أو الحاسبة). يكتب الوصولات والمشاريع بنفس صيغة أحداث
    البرنامج، فتظهر على الحاسبتين كأنها من جهاز ثالث. لكل حساب بادئة وصولات خاصة."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='mobile_pos',
                                verbose_name='حساب الدخول')
    pos_username = models.CharField(max_length=100, verbose_name='اسم المستخدم في البرنامج',
                                    help_text='مثل: انور — يظهر في سجل العمليات على الحاسبتين')
    receipt_prefix = models.CharField(
        max_length=10, unique=True, verbose_name='بادئة الوصولات',
        help_text='مثل AP أو MP. لا تستعمل A أو M أو S (بادئات الحاسبات) حتى لا يتكرر رقم وصل.')
    last_receipt_no = models.PositiveIntegerField(default=0, verbose_name='آخر رقم وصل')
    device_id = models.CharField(max_length=64, unique=True, default=_mobile_device_id,
                                 editable=False, verbose_name='معرّف الجهاز')
    is_active = models.BooleanField(default=True, verbose_name='مفعّل')

    class Meta:
        verbose_name = 'حساب بيع مباشر'
        verbose_name_plural = 'حسابات البيع المباشر'

    def __str__(self):
        return f'{self.pos_username} ({self.receipt_prefix})'


class PosEvent(models.Model):
    """سجل المزامنة المركزي: كل تغيير حصل على أي حاسبة يُخزَّن هنا مرة واحدة،
    وتسحبه الحاسبة الأخرى بالترتيب. هذا السجل هو مصدر الحقيقة الكامل للنظام."""
    seq = models.AutoField(primary_key=True)
    uuid = models.CharField(max_length=64, unique=True)
    entity = models.CharField(max_length=30, db_index=True)
    entity_uuid = models.CharField(max_length=64, db_index=True)
    op = models.CharField(max_length=10)
    payload = models.JSONField(default=dict)
    device_id = models.CharField(max_length=64, db_index=True)
    user_name = models.CharField(max_length=100, blank=True, verbose_name='المستخدم')
    created_at = models.CharField(max_length=40)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('seq',)
        verbose_name = 'حدث مزامنة'
        verbose_name_plural = 'أحداث المزامنة'

    def __str__(self):
        return f'{self.seq} · {self.entity}.{self.op}'


class StockMove(models.Model):
    """حركة مخزون واحدة. الكمية المعروضة = مجموع الحركات، لا رقماً يُكتب فوقه.
    هكذا لا تضيع بيعة عند بيع حاسبتين بلا إنترنت في وقت واحد."""
    REASONS = [
        ('opening', 'رصيد افتتاحي'),
        ('sale', 'بيع في المحل'),
        ('sale_void', 'إلغاء وصل'),
        ('return', 'إرجاع من زبون'),
        ('adjust', 'تسوية يدوية'),
        ('online_order', 'طلب من الموقع'),
        ('online_order_cancel', 'إلغاء طلب من الموقع'),
    ]
    uuid = models.CharField(max_length=64, unique=True)
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='stock_moves')
    product_uuid = models.CharField(max_length=64, db_index=True)
    delta = models.IntegerField(verbose_name='التغيير')
    reason = models.CharField(max_length=30, choices=REASONS, default='adjust')
    ref_type = models.CharField(max_length=20, blank=True)
    ref_uuid = models.CharField(max_length=64, blank=True, db_index=True)
    note = models.CharField(max_length=250, blank=True)
    device_id = models.CharField(max_length=64, blank=True)
    created_at = models.CharField(max_length=40)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-received_at',)
        verbose_name = 'حركة مخزون'
        verbose_name_plural = 'حركات المخزون'

    def __str__(self):
        return f'{self.product_uuid} {self.delta:+d} ({self.reason})'


class SaleReservation(models.Model):
    STATUS_CHOICES = [('reserved','reserved'),('processed','processed')]
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    full_name = models.CharField(max_length=255)
    phone = models.CharField(max_length=50)
    items = models.JSONField()  # list of {product_sku, qty, price}
    total = models.FloatField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='reserved')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'حجز بيع (أونلاين)'
        verbose_name_plural = 'حجوزات البيع (أونلاين)'

    def __str__(self): return f"Reservation {self.uuid} — {self.full_name}"


class ChatThread(models.Model):
    """محادثة زبون مع المتجر من نافذة الدردشة في الموقع."""
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    name = models.CharField(max_length=120, blank=True, verbose_name='الاسم')
    phone = models.CharField(max_length=50, blank=True, verbose_name='الهاتف')
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL)
    last_page = models.CharField(max_length=300, blank=True, verbose_name='آخر صفحة')
    admin_unread = models.PositiveIntegerField(default=0, verbose_name='غير مقروءة')
    customer_unread = models.PositiveIntegerField(default=0)
    is_closed = models.BooleanField(default=False, verbose_name='مغلقة')
    support_state = models.CharField(max_length=8, choices=[('bot', 'آلي'), ('waiting', 'ينتظر الدعم'), ('human', 'بيد الموظف')], default='bot', db_index=True)
    bot_clarified = models.BooleanField(default=False)
    bot_product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # متى ولماذا حُوّلت للموظف: customer = طلبه الزبون (يسكت البوت مدة)، bot = لم يفهم البوت (يبقى يساعد)
    handoff_at = models.DateTimeField(null=True, blank=True)
    handoff_by = models.CharField(max_length=10, blank=True)
    # آخر قائمة اقترحها البوت (أرقام المنتجات) — يختار الزبون منها برقمها 1، 2، 3…
    bot_choices = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name='آخر رسالة')

    class Meta:
        ordering = ('-last_message_at',)
        verbose_name = 'محادثة'
        verbose_name_plural = '💬 المحادثات'

    def __str__(self):
        return self.name or self.phone or f'زائر #{self.pk}'


class ChatMessage(models.Model):
    SENDER_CHOICES = [('customer', 'الزبون'), ('admin', 'المتجر')]
    thread = models.ForeignKey(ChatThread, on_delete=models.CASCADE, related_name='messages')
    sender = models.CharField(max_length=10, choices=SENDER_CHOICES)
    text = models.TextField(max_length=1500)
    admin_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('id',)
        verbose_name = 'رسالة'
        verbose_name_plural = 'الرسائل'

    def __str__(self):
        return self.text[:60]


class BotWord(models.Model):
    """كلمة يعلّمها الموظف لعقل البوت والمساعد: «ريزستر» = resistor، «ماطور ماي» = مضخة."""
    word = models.CharField(max_length=60, unique=True, verbose_name='كلمة الزبون',
                            help_text='كما يكتبها الزبون (عربي أو إنكليزي)، مثل: ريزستر، كيبل شحن، ماطور ماي.')
    meaning = models.CharField(max_length=200, verbose_name='تعني',
                               help_text='كلمات من أسماء القطع، مثل: resistor مقاومة — أو رقم الموديل.')
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('word',)
        verbose_name = 'كلمة علّمتها للبوت'
        verbose_name_plural = '🎓 كلمات علّمتها للبوت'

    def __str__(self):
        return f'{self.word} = {self.meaning}'


class BotThought(models.Model):
    """ما فهمه النموذج اللغوي المحلي من سطر لم يفهمه العقل: «شي احط بيه البطاريات» ← battery holder.
    يُحفظ حتى لا يُسأل النموذج عن نفس الكلام مرتين؛ احذف الخطأ فيُعاد فهمه بالمرة القادمة."""
    key = models.CharField(max_length=40, unique=True)
    text = models.CharField(max_length=200, verbose_name='كلام الزبون/السطر')
    parts = models.TextField(default='[]', verbose_name='فهمه النموذج')
    hits = models.PositiveIntegerField(default=0, verbose_name='استُعمل مجدداً')
    ms = models.PositiveIntegerField(default=0, verbose_name='الوقت (ملي ثانية)')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='التاريخ')

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'ما فهمه النموذج اللغوي'
        verbose_name_plural = '🤖 ما فهمه النموذج اللغوي'

    def phrases(self):
        try:
            value = json.loads(self.parts or '[]')
        except ValueError:
            return []
        return [str(v) for v in value if v][:2] if isinstance(value, list) else []

    def __str__(self):
        return f'{self.text} → {", ".join(self.phrases()) or "-"}'


class BotLesson(models.Model):
    """سؤال ← القطعة الصحيحة: يتعلّمه العقل من اختيار الموظف (تصحيح) أو الزبون (من القائمة المرقّمة)."""
    SOURCES = [('staff', 'موظف'), ('customer', 'زبون')]
    key = models.CharField(max_length=200, db_index=True)
    text = models.CharField(max_length=200, verbose_name='السؤال')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='+', verbose_name='القطعة')
    source = models.CharField(max_length=10, choices=SOURCES, default='staff', verbose_name='من')
    hits = models.PositiveIntegerField(default=1, verbose_name='مرات')
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخر مرة')

    class Meta:
        ordering = ('-updated_at',)
        unique_together = ('key', 'product')
        verbose_name = 'درس تعلّمه البوت'
        verbose_name_plural = '🎓 دروس تعلّمها البوت'

    def __str__(self):
        return f'{self.text} → {self.product_id}'


AI_VERIFIER = 'الذكاء الاصطناعي'


class StockCheckLink(models.Model):
    """رابط تقليب سرّي لشخص (أنور، مهند…): يفتح بطاقات المنتجات على الهاتف بلا تسجيل دخول.
    كل شخص رابطه الخاص حتى تتوزع البطاقات بينهم ويُعرف من دقّق ماذا."""
    name = models.CharField(max_length=60, verbose_name='الاسم')
    token = models.CharField(max_length=40, unique=True, editable=False)
    is_active = models.BooleanField(default=True, verbose_name='فعّال')
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False, verbose_name='آخر استعمال')

    class Meta:
        ordering = ('created_at',)
        verbose_name = 'رابط تدقيق'
        verbose_name_plural = 'تدقيق المنتجات بالتقليب'

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = self.new_token()
        super().save(*args, **kwargs)

    @staticmethod
    def new_token():
        import secrets
        return secrets.token_urlsafe(12)


class StockCheck(models.Model):
    """كل تقليبة بطاقة، مع القيم السابقة للتراجع وللإحصاء."""
    ACTIONS = [('ok', 'مؤكَّد وظاهر'), ('hide', 'مخفي'), ('grey', 'للتأكيد بالمحل')]
    link = models.ForeignKey(StockCheckLink, null=True, blank=True, on_delete=models.SET_NULL, related_name='checks')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='stock_checks')
    action = models.CharField(max_length=10, choices=ACTIONS)
    old_reviewed = models.BooleanField(default=False)
    old_needs_review = models.BooleanField(default=False)
    old_locked = models.BooleanField(default=False)
    old_sell = models.FloatField(null=True, blank=True)
    new_sell = models.FloatField(null=True, blank=True)
    old_name = models.CharField(max_length=300, blank=True)
    old_verified_by = models.CharField(max_length=60, blank=True)
    # القائمة الرمادية: سبب التأجيل (والسعر المقترح في new_sell إن كُتب) — لا يتغيّر المنتج نفسه
    note = models.CharField(max_length=200, blank=True)
    old_verified_at = models.DateTimeField(null=True, blank=True)
    new_name = models.CharField(max_length=300, blank=True)
    undone = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'تدقيق منتج'
        verbose_name_plural = 'سجل تدقيق المنتجات'

    @property
    def price_changed(self):
        return self.old_sell is not None and self.new_sell is not None and abs(self.old_sell - self.new_sell) > 0.5


class StockCheckClaim(models.Model):
    """بطاقة محجوزة مؤقتاً لشخص حتى لا تظهر نفسها لشريكه في نفس الوقت."""
    product = models.OneToOneField(Product, on_delete=models.CASCADE, related_name='check_claim')
    link = models.ForeignKey(StockCheckLink, on_delete=models.CASCADE)
    until = models.DateTimeField()


class PartnerStore(models.Model):
    """متجر/موقع شريك يعرض منتجاتنا (مثل شمس العراق): يسحب الكتالوج بمفتاحه،
    ونُشعره فوراً (webhook موقَّع) بكل تغيير في الأسعار والصور والتوفر."""
    name = models.CharField(max_length=120, verbose_name='اسم المتجر الشريك')
    api_key = models.CharField(max_length=64, unique=True, editable=False, verbose_name='مفتاح الربط')
    webhook_url = models.URLField(blank=True, verbose_name='رابط استلام الإشعارات (Webhook)',
                                  help_text='عنوان في موقع الشريك نرسل إليه التغييرات فور حدوثها. فارغ = يسحب بنفسه فقط.')
    webhook_secret = models.CharField(max_length=64, editable=False, verbose_name='سر توقيع الإشعارات')
    discount_pct = models.FloatField(default=0, verbose_name='خصم الشريك %',
                                     help_text='سعر الشريك = سعر بيعنا × (1 − الخصم%)، مقرّباً. 0 = نفس سعرنا.')
    is_active = models.BooleanField(default=True, verbose_name='فعّال')
    created_at = models.DateTimeField(auto_now_add=True)
    last_pull_at = models.DateTimeField(null=True, blank=True, editable=False, verbose_name='آخر سحب')
    last_delivered_version = models.BigIntegerField(default=0, editable=False)
    last_delivery_at = models.DateTimeField(null=True, blank=True, editable=False, verbose_name='آخر إشعار ناجح')
    last_attempt_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_error = models.TextField(blank=True, editable=False, verbose_name='آخر خطأ')
    fail_count = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ('created_at',)
        verbose_name = 'متجر شريك'
        verbose_name_plural = 'الربط مع المتاجر الشريكة'

    def __str__(self):
        return self.name

    @staticmethod
    def new_secret():
        import secrets
        return secrets.token_urlsafe(32)

    def save(self, *args, **kwargs):
        if not self.api_key:
            self.api_key = 'itc_' + self.new_secret()[:40]
        if not self.webhook_secret:
            self.webhook_secret = self.new_secret()
        super().save(*args, **kwargs)


class PartnerFeedItem(models.Model):
    """حالة كل منتج في كتالوج الشركاء: بصمة بياناته الظاهرة ورقم آخر تغيير (يزداد دائماً).
    الشريك يطلب «كل ما تغيّر بعد الرقم N» فلا يفوته شيء حتى لو تعطّل موقعه."""
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    product_uuid = models.CharField(max_length=64, unique=True)
    version = models.BigIntegerField(db_index=True)
    digest = models.CharField(max_length=64)
    active = models.BooleanField(default=True)
    changed_at = models.DateTimeField()

    class Meta:
        ordering = ('version',)
