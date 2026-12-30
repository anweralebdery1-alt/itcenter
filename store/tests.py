import io
import json
import tempfile
from html import unescape

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .image_processing import (
    CANVAS_SIZE,
    FOOTER_TEXT,
    MAX_OUTPUT_BYTES,
    prepare_product_image,
)
from .admin import ProductAdminForm
from .models import Product, ProductImage


def _uploaded_test_image(width=1800, height=1200):
    image = Image.new("RGB", (width, height), (235, 240, 245))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return SimpleUploadedFile(
        "sample-product.png",
        buffer.getvalue(),
        content_type="image/png",
    )


class ProductImageProcessingTests(TestCase):
    def test_processor_creates_small_square_branded_image(self):
        uploaded = _uploaded_test_image()
        output, extension = prepare_product_image(uploaded)

        self.assertEqual(extension, "jpg")
        self.assertLessEqual(output.getbuffer().nbytes, MAX_OUTPUT_BYTES)
        self.assertEqual(
            FOOTER_TEXT,
            "مركز آي تي للتطوير والتدريب - النجف الاشرف -",
        )
        with Image.open(output) as image:
            self.assertEqual(image.size, (CANVAS_SIZE, CANVAS_SIZE))
            self.assertEqual(image.format, "JPEG")

    def test_product_save_processes_new_upload_only(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                product = Product.objects.create(
                    name="Test product",
                    sku="TEST-IMAGE",
                    sell_price=1000,
                    quantity=3,
                    image=_uploaded_test_image(),
                )
                original_name = product.image.name

                self.assertTrue(original_name.endswith(".jpg"))
                with Image.open(product.image.path) as image:
                    self.assertEqual(image.size, (CANVAS_SIZE, CANVAS_SIZE))

                product.sell_price = 1500
                product.save()
                product.refresh_from_db()
                self.assertEqual(product.image.name, original_name)


class ProductAvailabilityDisplayTests(TestCase):
    def test_storefront_hides_exact_stock_quantity(self):
        available = Product.objects.create(
            name="Available product",
            sku="AVAILABLE",
            sell_price=1000,
            quantity=37,
            reviewed=True,
        )
        Product.objects.create(
            name="Unavailable product",
            sku="UNAVAILABLE",
            sell_price=1000,
            quantity=0,
            reviewed=True,
        )

        home_response = self.client.get("/")
        self.assertContains(home_response, "● متوفر")
        self.assertContains(home_response, "● غير متوفر")
        self.assertNotContains(home_response, "متوفر 37")

        detail_response = self.client.get(f"/product/{available.pk}/")
        self.assertContains(detail_response, ">متوفر</span>", html=False)
        self.assertNotContains(detail_response, "متوفر في المخزن")


class ProductGalleryTests(TestCase):
    def test_gallery_accepts_nine_extra_images_and_rejects_the_tenth(self):
        """الحد الأقصى عشر صور: الرئيسية + تسع في المعرض."""
        from .models import MAX_GALLERY_IMAGES, MAX_PRODUCT_IMAGES

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                product = Product.objects.create(
                    name="Gallery product",
                    sku="GALLERY",
                    sell_price=1000,
                    quantity=5,
                    image=_uploaded_test_image(800, 800),
                    reviewed=True,
                )
                for position in range(1, MAX_GALLERY_IMAGES + 1):
                    ProductImage.objects.create(
                        product=product,
                        image=_uploaded_test_image(800, 800),
                        position=position,
                    )

                self.assertEqual(product.gallery_images.count(), MAX_GALLERY_IMAGES)
                first_gallery_image = product.gallery_images.first()
                with Image.open(first_gallery_image.image.path) as image:
                    self.assertEqual(image.size, (CANVAS_SIZE, CANVAS_SIZE))

                response = self.client.get(f"/product/{product.pk}/")
                self.assertEqual(response.content.count(b'data-image='),
                                 MAX_PRODUCT_IMAGES)

                with self.assertRaises(ValidationError):
                    ProductImage.objects.create(
                        product=product,
                        image=_uploaded_test_image(800, 800),
                        position=1,
                    )


class ProductAdminSpecificationsTests(TestCase):
    def test_plain_lines_are_saved_as_structured_specifications(self):
        form = ProductAdminForm(
            data={
                'name': 'Arduino board',
                'sku': 'ARD-1',
                'description': 'Test',
                'specifications_text': (
                    'نوع المتحكم: Arduino Uno\n'
                    'جهد التشغيل = 5V\n'
                    'اللون： أزرق'
                ),
                'buy_price': 1000,
                'sell_price': 1500,
                'quantity': 4,
                'is_offer': False,
                'category': '',
                            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()
        self.assertEqual(
            product.specifications,
            {
                'نوع المتحكم': 'Arduino Uno',
                'جهد التشغيل': '5V',
                'اللون': 'أزرق',
            },
        )

    def test_invalid_line_has_clear_validation_error(self):
        form = ProductAdminForm(
            data={
                'name': 'Arduino board',
                'sku': 'ARD-2',
                'description': '',
                'specifications_text': 'سطر بلا فاصل',
                'buy_price': 1000,
                'sell_price': 1500,
                'quantity': 4,
                'is_offer': False,
                'category': '',
                            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn('السطر 1 غير صحيح', form.errors['specifications_text'][0])


class PosSyncTests(TestCase):
    """اختبارات مزامنة نقاط البيع — العقد الذي تعتمد عليه الحاسبتان."""

    def setUp(self):
        import secrets

        from .models import PosDevice
        self.device_a = PosDevice.objects.create(
            device_id='device-a', name='حاسبة أنور', token=secrets.token_hex(16))
        self.device_b = PosDevice.objects.create(
            device_id='device-b', name='حاسبة مهند', token=secrets.token_hex(16))

    def _auth(self, device):
        return {'HTTP_AUTHORIZATION': f'Token {device.token}'}

    def _event(self, entity, op, entity_uuid, payload, event_uuid=None):
        import uuid as uuid_module
        return {
            'uuid': event_uuid or str(uuid_module.uuid4()),
            'entity': entity, 'op': op, 'entity_uuid': entity_uuid,
            'payload': payload, 'created_at': '2026-08-10T10:00:00.000Z',
        }

    def _push(self, device, events):
        import json
        return self.client.post(
            '/api/pos/push/', data=json.dumps({'events': events}),
            content_type='application/json', **self._auth(device))

    def test_product_sku_event_changes_only_the_sku(self):
        """إعادة ترتيب الحافظات: يتغيّر SKU وحده، ويبقى اسم الموقع وأسعاره كما هي،
        ويصل الحدث للحاسبة الأخرى."""
        from .models import Product
        product = Product.objects.create(name='اسم الموقع المنقّح', sku='137',
                                         buy_price=5000, sell_price=8000, quantity=3)
        uid = str(product.uuid)
        response = self._push(self.device_a, [self._event('product_sku', 'update', uid, {
            'uuid': uid, 'sku': '324', 'old_sku': '137', 'updated_at': '2026-10-31T10:00:00.000Z'})])
        self.assertEqual(response.json()['accepted'].__len__(), 1)
        product.refresh_from_db()
        self.assertEqual(product.sku, '324')
        self.assertEqual(product.name, 'اسم الموقع المنقّح')
        self.assertEqual((product.buy_price, product.sell_price), (5000, 8000))

        pulled = self.client.get('/api/pos/pull/', {'since': 0}, **self._auth(self.device_b)).json()
        self.assertIn('product_sku', [e['entity'] for e in pulled['events']])

    def test_push_requires_a_valid_device_token(self):
        response = self.client.post('/api/pos/push/', data='{"events": []}',
                                    content_type='application/json',
                                    HTTP_AUTHORIZATION='Token wrong-token')
        self.assertEqual(response.status_code, 401)

    def test_disabled_device_cannot_sync(self):
        self.device_a.is_active = False
        self.device_a.save(update_fields=['is_active'])
        self.assertEqual(self._push(self.device_a, []).status_code, 401)

    def test_quantity_is_built_from_the_movement_ledger(self):
        import uuid as uuid_module

        from .models import Product
        product_uuid = str(uuid_module.uuid4())
        self._push(self.device_a, [
            self._event('product', 'insert', product_uuid, {
                'uuid': product_uuid, 'name': 'أردوينو UNO', 'sku': '8',
                'buy_price': 10000, 'sell_price': 15000,
                'updated_at': '2026-08-10T10:00:00.000Z'}),
            self._event('stock_move', 'insert', 'm1', {
                'uuid': 'm1', 'product_uuid': product_uuid, 'delta': 5,
                'reason': 'opening', 'created_at': '2026-08-10T10:00:00.000Z'}),
        ])
        self.assertEqual(Product.objects.get(uuid=product_uuid).quantity, 5)

        # بيعتان من حاسبتين مختلفتين بلا إنترنت → تُجمعان ولا تضيع واحدة
        self._push(self.device_a, [self._event('stock_move', 'insert', 'm2', {
            'uuid': 'm2', 'product_uuid': product_uuid, 'delta': -2, 'reason': 'sale',
            'created_at': '2026-08-10T11:00:00.000Z'})])
        self._push(self.device_b, [self._event('stock_move', 'insert', 'm3', {
            'uuid': 'm3', 'product_uuid': product_uuid, 'delta': -1, 'reason': 'sale',
            'created_at': '2026-08-10T11:00:00.000Z'})])
        self.assertEqual(Product.objects.get(uuid=product_uuid).quantity, 2)

    def test_resending_the_same_event_changes_nothing(self):
        import uuid as uuid_module

        from .models import Product, StockMove
        product_uuid = str(uuid_module.uuid4())
        move = self._event('stock_move', 'insert', 'm1', {
            'uuid': 'm1', 'product_uuid': product_uuid, 'delta': 5,
            'reason': 'opening', 'created_at': '2026-08-10T10:00:00.000Z'})
        self._push(self.device_a, [
            self._event('product', 'insert', product_uuid, {
                'uuid': product_uuid, 'name': 'منتج', 'sku': '1',
                'updated_at': '2026-08-10T10:00:00.000Z'}),
            move,
        ])
        # الإنترنت المتقطّع يُعيد إرسال نفس الحدث — يجب ألا يتضاعف المخزون
        response = self._push(self.device_a, [move])
        self.assertEqual(response.json()['duplicates'], [move['uuid']])
        self.assertEqual(response.json()['accepted'], [])
        self.assertEqual(StockMove.objects.filter(product_uuid=product_uuid).count(), 1)
        self.assertEqual(Product.objects.get(uuid=product_uuid).quantity, 5)

    def test_deleting_one_product_keeps_others_with_the_same_sku(self):
        import uuid as uuid_module

        from .models import Product
        first, second = str(uuid_module.uuid4()), str(uuid_module.uuid4())
        for product_uuid, name in ((first, 'أردوينو'), (second, 'حسّاس')):
            self._push(self.device_a, [self._event('product', 'insert', product_uuid, {
                'uuid': product_uuid, 'name': name, 'sku': '8',
                'updated_at': '2026-08-10T10:00:00.000Z'})])

        self._push(self.device_a, [self._event('product', 'delete', first, {'uuid': first})])

        self.assertIsNotNone(Product.objects.get(uuid=first).deleted_at)
        self.assertIsNone(Product.objects.get(uuid=second).deleted_at)
        self.assertEqual([p.name for p in Product.objects.visible()], ['حسّاس'])

    def test_pull_delivers_the_other_device_changes_only(self):
        import uuid as uuid_module

        product_uuid = str(uuid_module.uuid4())
        self._push(self.device_a, [self._event('product', 'insert', product_uuid, {
            'uuid': product_uuid, 'name': 'منتج أنور', 'sku': '1',
            'updated_at': '2026-08-10T10:00:00.000Z'})])

        own = self.client.get('/api/pos/pull/?since=0', **self._auth(self.device_a)).json()
        self.assertEqual(own['events'], [])
        self.assertGreater(own['next_since'], 0)   # المؤشر يتقدّم فلا تتكرر الطلبات

        other = self.client.get('/api/pos/pull/?since=0', **self._auth(self.device_b)).json()
        self.assertEqual(len(other['events']), 1)
        self.assertEqual(other['events'][0]['payload']['name'], 'منتج أنور')

    def test_older_edit_never_overwrites_a_newer_one(self):
        import uuid as uuid_module

        from .models import Product
        product_uuid = str(uuid_module.uuid4())
        self._push(self.device_a, [self._event('product', 'insert', product_uuid, {
            'uuid': product_uuid, 'name': 'الاسم الأحدث', 'sku': '1',
            'sell_price': 20000, 'updated_at': '2026-08-10T12:00:00.000Z'})])
        # تعديل أقدم يصل متأخراً من الحاسبة الأخرى
        self._push(self.device_b, [self._event('product', 'update', product_uuid, {
            'uuid': product_uuid, 'name': 'الاسم الأقدم', 'sku': '1',
            'sell_price': 5000, 'updated_at': '2026-08-10T09:00:00.000Z'})])

        product = Product.objects.get(uuid=product_uuid)
        self.assertEqual(product.name, 'الاسم الأحدث')
        self.assertEqual(product.sell_price, 20000)

    def test_online_order_reduces_stock_and_reaches_the_devices(self):
        import uuid as uuid_module

        from .models import Order, OrderItem, PosEvent, Product
        from .pos_sync import record_online_order_moves
        product_uuid = str(uuid_module.uuid4())
        self._push(self.device_a, [
            self._event('product', 'insert', product_uuid, {
                'uuid': product_uuid, 'name': 'منتج', 'sku': '1', 'sell_price': 1000,
                'updated_at': '2026-08-10T10:00:00.000Z'}),
            self._event('stock_move', 'insert', 'm1', {
                'uuid': 'm1', 'product_uuid': product_uuid, 'delta': 4,
                'reason': 'opening', 'created_at': '2026-08-10T10:00:00.000Z'}),
        ])
        product = Product.objects.get(uuid=product_uuid)

        order = Order.objects.create(full_name='زبون', phone='9647800000000',
                                     province='النجف', address='عنوان', total=1000)
        OrderItem.objects.create(order=order, product=product, product_sku='1',
                                 product_name='منتج', price=1000, quantity=3, line_total=3000)
        record_online_order_moves(order)

        product.refresh_from_db()
        self.assertEqual(product.quantity, 1)
        # الحاسبتان تريان الخصم عند أول مزامنة
        pulled = self.client.get('/api/pos/pull/?since=0', **self._auth(self.device_a)).json()
        reasons = [event['payload'].get('reason') for event in pulled['events']]
        self.assertIn('online_order', reasons)
        self.assertTrue(PosEvent.objects.filter(device_id='website').exists())

    def test_admin_only_products_keep_their_manual_quantity(self):
        """منتج مضاف من لوحة الإدارة بلا حركات لا تُصفَّر كميته."""
        from .models import Product
        from .pos_sync import recompute_product_quantity

        product = Product.objects.create(name='منتج إداري', sku='ADM', quantity=12)
        recompute_product_quantity(str(product.uuid))
        product.refresh_from_db()
        self.assertEqual(product.quantity, 12)


class LegacyEndpointsClosedTests(TestCase):
    """المسارات القديمة كانت محميّة برمز مشترك وُزّع داخل المُثبِّتات، وكانت
    تكشف أسعار الشراء وتسمح بتعديل المخزون. يجب أن تبقى مغلقة إلى الأبد."""

    CLOSED = [
        ('get', '/api/stock_snapshot/'),
        ('post', '/api/stock_update/'),
        ('post', '/api/sync/push/'),
        ('get', '/api/sync/pull/'),
        ('post', '/api/reserve/'),
    ]

    def test_legacy_write_endpoints_no_longer_exist(self):
        for method, path in self.CLOSED:
            response = getattr(self.client, method)(
                path, HTTP_AUTHORIZATION='Token any-old-shared-token')
            self.assertEqual(
                response.status_code, 404,
                f'{path} ما زال موجوداً — يجب حذفه لا حراسته')

    def test_public_product_api_hides_purchase_price(self):
        from .models import Product
        Product.objects.create(name='منتج', sku='1', buy_price=7500,
                               sell_price=10500, quantity=3, reviewed=True)
        body = self.client.get('/api/products/').content.decode()
        self.assertIn('10500', body)
        self.assertNotIn('7500', body)      # سعر الشراء لا يخرج للعلن

    def test_orders_count_requires_a_device_token(self):
        import secrets

        from .models import PosDevice
        self.assertEqual(self.client.get('/api/pos/orders_count/').status_code, 401)
        self.assertEqual(
            self.client.get('/api/pos/orders_count/',
                            HTTP_AUTHORIZATION='Token wrong').status_code, 401)

        device = PosDevice.objects.create(device_id='d', name='حاسبة',
                                          token=secrets.token_hex(16))
        response = self.client.get('/api/pos/orders_count/',
                                   HTTP_AUTHORIZATION=f'Token {device.token}')
        self.assertEqual(response.status_code, 200)
        self.assertIn('pending_orders', response.json())


class UnifiedImageUploaderTests(TestCase):
    """رفع الصور من مكان واحد.

    تمرّ الاختبارات بمسار لوحة الإدارة الحقيقي: save(commit=False) ثم حفظ
    الكائن ثم save_model — لا باستدعاء save(commit=True) مباشرة، لأن ذلك
    لا يشبه ما يحدث فعلاً وقد يُخفي أخطاء.
    """

    def _save_through_admin(self, files, data=None, instance=None):
        from django.contrib import admin as django_admin
        from django.utils.datastructures import MultiValueDict

        payload = {
            'name': 'منتج', 'sku': '1', 'description': '',
            'specifications_text': '', 'buy_price': 1000, 'sell_price': 1500,
            'quantity': 4, 'is_offer': False, 'category': '',             'featured_priority': 0,
        }
        payload.update(data or {})
        multi = MultiValueDict()
        for key, value in payload.items():
            multi.setlist(key, value if isinstance(value, list) else [value])

        form = ProductAdminForm(multi, MultiValueDict({'product_images': list(files)}),
                                instance=instance)
        if not form.is_valid():
            return form, None

        product = form.save(commit=False)          # كما تفعل اللوحة
        model_admin = django_admin.site._registry[Product]
        model_admin.save_model(None, product, form, change=instance is not None)
        form.save_m2m()
        product.refresh_from_db()
        return form, product

    def test_first_upload_becomes_main_and_rest_go_to_gallery(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                form, product = self._save_through_admin(
                    [_uploaded_test_image(600, 600) for _ in range(4)])
                self.assertTrue(form.is_valid(), form.errors)
                self.assertTrue(product.image, 'الصورة الأولى لم تصبح رئيسية')
                self.assertEqual(product.gallery_images.count(), 3)

    def test_more_images_append_to_the_existing_ones(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                _, product = self._save_through_admin(
                    [_uploaded_test_image(600, 600) for _ in range(3)])
                form, product = self._save_through_admin(
                    [_uploaded_test_image(600, 600) for _ in range(2)], instance=product)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(1 + product.gallery_images.count(), 5)

    def test_uploading_past_the_limit_is_refused(self):
        from .models import MAX_PRODUCT_IMAGES

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                form, product = self._save_through_admin(
                    [_uploaded_test_image(400, 400)
                     for _ in range(MAX_PRODUCT_IMAGES + 1)])
                self.assertFalse(form.is_valid())
                self.assertIsNone(product)
                self.assertIn(str(MAX_PRODUCT_IMAGES), str(form.errors))

    def test_marked_images_are_deleted_on_save(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                _, product = self._save_through_admin(
                    [_uploaded_test_image(600, 600) for _ in range(3)])
                extra = product.gallery_images.first()

                form, product = self._save_through_admin(
                    [], data={'pi_remove': f'g{extra.pk}'}, instance=product)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(product.gallery_images.count(), 1)
                self.assertTrue(product.image, 'الرئيسية حُذفت بالخطأ')

    def test_removing_the_main_image_promotes_nothing_but_clears_it(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                _, product = self._save_through_admin(
                    [_uploaded_test_image(600, 600) for _ in range(2)])
                form, product = self._save_through_admin(
                    [], data={'pi_remove': 'main'}, instance=product)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertFalse(product.image, 'الرئيسية لم تُحذف')
                self.assertEqual(product.gallery_images.count(), 1)

    def test_non_image_upload_is_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        bad = SimpleUploadedFile('notes.txt', b'hello', content_type='text/plain')
        form, product = self._save_through_admin([bad])
        self.assertFalse(form.is_valid())
        self.assertIsNone(product)
        self.assertIn('ليس صورة', str(form.errors))


class CategoryCascadeTests(TestCase):
    """قوائم التصنيفات المتتابعة وإضافة تصنيف من داخل استمارة المنتج.

    تمرّ عبر عنوان اللوحة الحقيقي لا بالنداء المباشر على الدالة، لأن
    الصلاحيات و admin_view جزء من السلوك المطلوب فحصه.
    """

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import Category

        self.url = reverse('admin:store_category_quick_add')
        self.boss = User.objects.create_superuser('boss', 'b@x.com', 'pw-12345678')
        self.clerk = User.objects.create_user('clerk', 'c@x.com', 'pw-12345678',
                                              is_staff=True)
        self.root = Category.objects.create(name='إلكترونيات')
        self.child = Category.objects.create(name='مقاومات', parent=self.root)

    def test_widget_shows_only_roots_and_the_selected_chain(self):
        from .admin import CategoryCascadeWidget

        html = CategoryCascadeWidget().render('category', str(self.child.pk))
        self.assertIn('cc-levels', html)
        self.assertIn(str(self.child.pk), html)
        # الشجرة كاملة تُمرَّر لجافاسكربت (مُهرَّبة داخل data-tree)
        self.assertIn('__roots__', html)
        tree = json.loads(unescape(
            html.split("data-tree='")[1].split("'\n")[0]))
        self.assertIn(str(self.root.pk), tree['__roots__'])
        self.assertNotIn(str(self.child.pk), tree['__roots__'])
        self.assertEqual(tree[str(self.root.pk)]['children'],
                         [str(self.child.pk)])

    def test_quick_add_creates_a_child_under_the_chosen_parent(self):
        from .models import Category

        self.client.force_login(self.boss)
        response = self.client.post(self.url, {'name': 'مكثفات',
                                               'parent': self.root.pk})
        body = response.json()

        self.assertTrue(body['ok'], body)
        created = Category.objects.get(pk=body['id'])
        self.assertEqual(created.parent, self.root)

    def test_quick_add_can_go_one_level_deeper_than_a_leaf(self):
        from .models import Category

        self.client.force_login(self.boss)
        body = self.client.post(self.url, {'name': 'كربونية',
                                           'parent': self.child.pk}).json()

        self.assertTrue(body['ok'], body)
        self.assertEqual(Category.objects.get(pk=body['id']).parent, self.child)

    def test_quick_add_creates_a_root_when_no_parent_is_sent(self):
        from .models import Category

        self.client.force_login(self.boss)
        body = self.client.post(self.url, {'name': 'أدوات'}).json()

        self.assertTrue(body['ok'], body)
        self.assertIsNone(Category.objects.get(pk=body['id']).parent)

    def test_duplicate_name_under_the_same_parent_is_refused(self):
        self.client.force_login(self.boss)
        body = self.client.post(self.url, {'name': 'مقاومات',
                                           'parent': self.root.pk}).json()

        self.assertFalse(body['ok'])
        self.assertIn('مسبقاً', body['error'])

    def test_staff_without_permission_cannot_add(self):
        from .models import Category

        self.client.force_login(self.clerk)
        response = self.client.post(self.url, {'name': 'تهريب'})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Category.objects.filter(name='تهريب').exists())

    def test_get_is_not_allowed(self):
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_chosen_category_is_saved_on_the_product(self):
        from django.contrib import admin as django_admin
        from django.utils.datastructures import MultiValueDict

        payload = MultiValueDict()
        for key, value in {'name': 'منتج', 'sku': 'CC-1', 'description': '',
                           'specifications_text': '', 'buy_price': 1000,
                           'sell_price': 1500, 'quantity': 2,                            'featured_priority': 0,
                           'category': str(self.child.pk)}.items():
            payload.setlist(key, [value])

        form = ProductAdminForm(payload, MultiValueDict())
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save(commit=False)
        django_admin.site._registry[Product].save_model(None, product, form,
                                                        change=False)
        form.save_m2m()
        product.refresh_from_db()

        self.assertEqual(product.category, self.child)


class CategoryUnifiedTreeTests(TestCase):
    """مصدر واحد للتصنيفات: قائمة الثلاث خطوط، شريط التصفية، وصفحة الإدارة.

    الشجرة صارت بعمق حر، فالفحص هنا يبني ثلاثة مستويات ويتأكد أن كل واجهة
    تعرضها وأن التصفية تلتقط الأحفاد لا الأبناء فقط.
    """

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import Category

        self.root = Category.objects.create(name='روبوتات')
        self.child = Category.objects.create(name='درونات', parent=self.root)
        self.grandchild = Category.objects.create(name='مراوح درون', parent=self.child)
        self.boss = User.objects.create_superuser('boss2', 'b2@x.com', 'pw-12345678')

        self.deep_product = Product.objects.create(
            name='مروحة كاربون', sku='DR-1', sell_price=5000, quantity=4,
            category=self.grandchild, reviewed=True)

    def test_choosing_a_root_shows_products_of_its_grandchildren(self):
        response = self.client.get('/', {'view': 'electronics',
                                         'category': self.root.pk})
        self.assertContains(response, 'مروحة كاربون')

    def test_descendant_ids_covers_every_level(self):
        ids = self.root.descendant_ids()
        self.assertEqual(set(ids),
                         {self.root.pk, self.child.pk, self.grandchild.pk})

    def test_drawer_menu_renders_the_third_level(self):
        response = self.client.get('/')
        self.assertContains(response, 'درونات')
        self.assertContains(response, 'مراوح درون')

    def test_full_path_shows_the_whole_chain(self):
        self.assertEqual(self.grandchild.full_path, 'روبوتات › درونات › مراوح درون')

    # ملفات static المضغوطة لا تُجمَّع في بيئة الاختبار، فنستعمل التخزين البسيط
    _plain_static = override_settings(
        STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')

    @_plain_static
    def test_admin_page_is_a_tree_with_counts(self):
        self.client.force_login(self.boss)
        response = self.client.get(reverse('admin:store_category_changelist'))

        self.assertTemplateUsed(response, 'admin/store/category_tree.html')
        self.assertContains(response, 'مراوح درون')
        self.assertContains(response, 'ct-tree')
        # المنتج محسوب على تصنيفه وعلى مجموع أجداده
        self.assertContains(response, '1 منتج')

    @_plain_static
    def test_admin_flat_view_still_available(self):
        self.client.force_login(self.boss)
        response = self.client.get(
            reverse('admin:store_category_changelist'), {'flat': '1'})

        self.assertTemplateNotUsed(response, 'admin/store/category_tree.html')

    def test_a_category_cannot_be_moved_under_its_own_branch(self):
        self.root.parent = self.grandchild
        with self.assertRaises(ValidationError):
            self.root.full_clean()

    def test_parent_chooser_hides_the_category_and_its_branch(self):
        from .admin import CategoryAdminForm

        html = CategoryAdminForm(instance=self.root)['parent'].as_widget()
        tree = json.loads(unescape(html.split("data-tree='")[1].split("'\n")[0]))

        self.assertNotIn(str(self.root.pk), tree)
        self.assertNotIn(str(self.grandchild.pk), tree)

    def test_series_is_gone(self):
        from django.apps import apps

        with self.assertRaises(LookupError):
            apps.get_model('store', 'Series')
        self.assertFalse(
            any(f.name == 'series' for f in Product._meta.get_fields()))


class ProductPricingTests(TestCase):
    def setUp(self):
        from .models import SiteSettings
        self.settings = SiteSettings.load()
        self.settings.usd_rate = 1700

    def test_product_shipping_pct_overrides_the_tier(self):
        product = Product(name='x', price_usd=1.0, shipping_pct=50)
        self.assertEqual(product.compute_prices(self.settings), (2550, 3500))
        product.shipping_pct = None  # 1$ تقع في الشريحة 2 → نقل 45%
        self.assertEqual(product.compute_prices(self.settings), (2450, 3500))

    def test_tiers_pick_shipping_and_profit_by_usd_price(self):
        s = self.settings
        self.assertEqual(s.tier_for(0.5), (50, 35))
        self.assertEqual(s.tier_for(2.99), (45, 35))
        self.assertEqual(s.tier_for(3), (40, 35))
        self.assertEqual(s.tier_for(12), (35, 35))
        s.tier3_max_usd, s.tier4_profit_pct = 13, 25
        self.assertEqual(s.tier_for(12), (40, 35))
        self.assertEqual(s.tier_for(14), (35, 25))
        product = Product(name='x', price_usd=14)
        self.assertEqual(product.compute_prices(s), (32150, 40250))

    def test_expensive_items_get_lower_shipping_and_profit(self):
        s = self.settings
        s.usd_rate = 1750
        self.assertEqual(s.tier_for(20), (20, 30))
        self.assertEqual(s.tier_for(50), (15, 20))
        self.assertEqual(s.tier_for(118), (10, 10))
        # راسبيري باي زيرو 2W: 118$ → 250 ألف
        self.assertEqual(Product(name='pz', price_usd=118).compute_prices(s), (227150, 250000))
        self.assertAlmostEqual(s.usd_from_buy(227150), 118, places=2)

    def test_sell_rounds_up_50_until_500_then_250(self):
        r = self.settings.round_sell
        self.assertEqual([r(0), r(120), r(480), r(500), r(501), r(1000), r(1001)], [0, 150, 500, 500, 750, 1000, 1250])

    def test_offline_price_edit_locks_product_against_repricing(self):
        import uuid as U
        from . import pos_sync
        u = str(U.uuid4())
        p = Product.objects.create(name='x', uuid=u, price_usd=1.0, buy_price=2450, sell_price=3500)
        # نفس السعر من الأوفلاين → لا قفل
        pos_sync._apply_product({'uuid': u, 'name': 'x', 'sku': '', 'buy_price': 2450, 'sell_price': 3500,
                                 'updated_at': '2030-01-01T00:00:00.000Z'})
        p.refresh_from_db(); self.assertFalse(p.price_locked)
        # سعر جديد من الأوفلاين → يُقفل ويصعد للموقع
        pos_sync._apply_product({'uuid': u, 'name': 'x', 'sku': '', 'buy_price': 2450, 'sell_price': 4000,
                                 'updated_at': '2030-01-02T00:00:00.000Z'})
        p.refresh_from_db()
        self.assertTrue(p.price_locked); self.assertEqual(p.sell_price, 4000)
        self.assertIsNone(p.compute_prices(self.settings))
        self.settings.save()  # إعادة التسعير لا تلمسه
        p.refresh_from_db(); self.assertEqual(p.sell_price, 4000)

    def test_tier_bounds_must_ascend(self):
        from django.core.exceptions import ValidationError
        self.settings.tier2_max_usd = 0.5
        with self.assertRaises(ValidationError):
            self.settings.clean()

    def test_usd_from_buy_inverts_the_tier_formula(self):
        s = self.settings
        for usd in (0.4, 2.0, 5.0, 30.0):
            buy = usd * 1700 * (1 + s.tier_for(usd)[0] / 100.0)
            self.assertAlmostEqual(s.usd_from_buy(buy), usd, places=3)
        self.assertAlmostEqual(s.usd_from_buy(2550, 50), 1.0, places=3)

    def test_sell_floor_raises_but_never_lowers_the_sell_price(self):
        product = Product(name='x', price_usd=1.0, shipping_pct=50, sell_floor=5000)
        self.assertEqual(product.compute_prices(self.settings), (2550, 5000))
        product.sell_floor = 1000
        self.assertEqual(product.compute_prices(self.settings), (2550, 3500))


class OnlineOrderFlowTests(TestCase):
    """طلب الموقع: أجور التوصيل، قائمة البرنامج، التجهيز والإلغاء، والدردشة."""

    def setUp(self):
        import secrets

        from .models import Order, OrderItem, PosDevice, Product
        from .pos_sync import record_online_order_moves
        self.device = PosDevice.objects.create(device_id='dev', name='حاسبة',
                                               token=secrets.token_hex(16))
        self.product = Product.objects.create(name='أردوينو', sku='12', buy_price=5000,
                                              sell_price=8000, quantity=10)
        # رصيد افتتاحي كما في الواقع (كل منتج عنده حركات من البرنامج)
        from .models import StockMove
        StockMove.objects.create(uuid='open-1', product=self.product,
                                 product_uuid=str(self.product.uuid), delta=10, reason='opening')
        self.order = Order.objects.create(full_name='زبون تجريبي', phone='7701234567',
                                          province='بغداد', address='الكرادة', subtotal=16000,
                                          delivery_fee=6000, total=22000)
        OrderItem.objects.create(order=self.order, product=self.product, product_sku='12',
                                 product_name='أردوينو', price=8000, quantity=2, line_total=16000)
        record_online_order_moves(self.order)

    def _auth(self):
        return {'HTTP_AUTHORIZATION': f'Token {self.device.token}'}

    def _push(self, op):
        import uuid as uuid_module
        event = {'uuid': str(uuid_module.uuid4()), 'entity': 'online_order', 'op': op,
                 'entity_uuid': str(self.order.uuid), 'created_at': '2026-11-19T10:00:00.000Z',
                 'payload': {'order_uuid': str(self.order.uuid), 'receipt_no': 'A-9'}}
        return self.client.post('/api/pos/push/', data=json.dumps({'events': [event]}),
                                content_type='application/json', **self._auth())

    def test_delivery_fee_default_is_6000(self):
        from .models import SiteSettings
        self.assertEqual(SiteSettings.load().delivery_fee, 6000)

    def test_orders_endpoint_lists_items_and_totals(self):
        data = self.client.get('/api/pos/orders/', **self._auth()).json()
        self.assertEqual(len(data['orders']), 1)
        order = data['orders'][0]
        self.assertEqual(order['delivery_fee'], 6000)
        self.assertEqual(order['total'], 22000)
        self.assertEqual(order['items'][0]['product_uuid'], str(self.product.uuid))
        self.assertEqual(order['items'][0]['qty'], 2)

    def test_prepare_event_marks_order_prepared_and_hides_it(self):
        self.assertEqual(self._push('prepare').json()['accepted'].__len__(), 1)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'prepared')
        self.assertEqual(self.order.pos_receipt_no, 'A-9')
        self.assertEqual(self.client.get('/api/pos/orders/', **self._auth()).json()['orders'], [])
        self.product.refresh_from_db()
        self.assertEqual(self.product.quantity, 8)      # التجهيز لا يخصم مرة ثانية

    def test_cancel_event_returns_stock_once(self):
        self._push('cancel')
        self._push('cancel')
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.order.status, 'cancelled')
        self.assertEqual(self.product.quantity, 10)

    def _login_as_owner(self):
        session = self.client.session
        session['customer_phone'] = self.order.phone
        session.save()

    def test_customer_sees_order_details(self):
        self._login_as_owner()
        r = self.client.get(f'/order/{self.order.id}/')
        self.assertContains(r, 'أردوينو')
        self.assertContains(r, 'إلغاء الطلب')
        self.assertContains(r, f'/order/{self.order.id}/')
        self.assertContains(self.client.get('/account/'), f'/order/{self.order.id}/')

    def test_stranger_cannot_view_or_cancel(self):
        session = self.client.session
        session['customer_phone'] = '7709999999'
        session.save()
        self.assertEqual(self.client.get(f'/order/{self.order.id}/').status_code, 302)
        self.client.post(f'/order/{self.order.id}/cancel/', {'reason': 'غيّرت رأيي'})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'pending')

    def test_customer_cancel_returns_stock_and_hides_from_pos(self):
        self._login_as_owner()
        self.client.post(f'/order/{self.order.id}/cancel/', {'reason': 'غيّرت رأيي', 'other': 'لاحقاً'})
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.order.status, 'cancelled')
        self.assertEqual(self.order.cancelled_by, 'customer')
        self.assertEqual(self.order.cancel_reason, 'غيّرت رأيي: لاحقاً')
        self.assertEqual(self.product.quantity, 10)
        self.assertEqual(self.client.get('/api/pos/orders/', **self._auth()).json()['orders'], [])
        # إلغاء ثانٍ لا يُرجع المخزون مرتين
        self.client.post(f'/order/{self.order.id}/cancel/', {'reason': 'غيّرت رأيي'})
        self.product.refresh_from_db()
        self.assertEqual(self.product.quantity, 10)

    def test_prepared_order_cannot_be_cancelled_by_customer(self):
        self._push('prepare')
        self._login_as_owner()
        r = self.client.get(f'/order/{self.order.id}/')
        self.assertNotContains(r, 'تأكيد الإلغاء')
        self.client.post(f'/order/{self.order.id}/cancel/', {'reason': 'غيّرت رأيي'})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'prepared')

    def test_receipt_after_customer_cancel_deducts_again(self):
        """الزبون ألغى بينما البرنامج يجهّز وصدر وصل: المواد خرجت فعلاً."""
        self._login_as_owner()
        self.client.post(f'/order/{self.order.id}/cancel/', {'reason': 'غيّرت رأيي'})
        self._push('prepare')
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(self.order.status, 'prepared')
        self.assertEqual(self.product.quantity, 8)
        # إلغاء لاحق من الإدارة بعد إرجاعه للانتظار يُرجع الكمية مرة واحدة فقط
        from .pos_sync import release_online_order_moves
        from .models import Order
        Order.objects.filter(pk=self.order.pk).update(status='cancelled')
        self.order.refresh_from_db()
        release_online_order_moves(self.order)
        self.product.refresh_from_db()
        self.assertEqual(self.product.quantity, 10)

    def test_reorder_fills_the_cart(self):
        from .models import Product
        Product.objects.filter(pk=self.product.pk).update(reviewed=True)
        self._login_as_owner()
        r = self.client.post(f'/order/{self.order.id}/reorder/')
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.session['cart'], {str(self.product.id): {'qty': 2}})

    def test_chat_send_and_poll(self):
        r = self.client.post('/chat/send/', data=json.dumps({'text': 'هل المنتج متوفر؟', 'page': '/'}),
                             content_type='application/json', HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()['messages']), 2)   # الرسالة + الرد الآلي
        state = self.client.get('/chat/state/', {'after': 0, 'open': '1'}, HTTP_HOST='localhost').json()
        self.assertTrue(state['thread'])
        self.assertEqual(state['messages'][0]['text'], 'هل المنتج متوفر؟')


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class MobilePosTests(TestCase):
    """البيع المباشر يكتب أحداث البرنامج نفسها ويخصم المخزون."""

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import MobilePosProfile, StockMove
        self.user = User.objects.create_user('pos_test', password='x-test-pass', is_staff=True)
        self.profile = MobilePosProfile.objects.create(user=self.user, pos_username='انور',
                                                       receipt_prefix='AP')
        self.p1 = Product.objects.create(name='Hidden part', sku='12', sell_price=1500,
                                         buy_price=900, quantity=0, reviewed=False)
        self.p2 = Product.objects.create(name='Visible part', sku='55', sell_price=250,
                                         buy_price=100, quantity=0, reviewed=True)
        for p, q in ((self.p1, 3), (self.p2, 10)):
            StockMove.objects.create(uuid=f'mv-{p.pk}', product=p, product_uuid=str(p.uuid),
                                     delta=q, reason='adjust', created_at='2026-01-01T00:00:00.000Z')
            Product.objects.filter(pk=p.pk).update(quantity=q)
        self.client.force_login(self.user)

    def _post(self, url, body):
        return self.client.post(url, data=json.dumps(body), content_type='application/json')

    def test_requires_profile(self):
        from django.contrib.auth.models import User
        other = User.objects.create_user('np', password='x-test-pass', is_staff=True)
        self.client.force_login(other)
        self.assertEqual(self.client.get('/pos/').status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get('/pos/').status_code, 302)

    def test_products_include_hidden(self):
        data = self.client.get('/pos/api/products/').json()
        names = {p['n'] for p in data['products']}
        self.assertIn('Hidden part', names)
        self.assertNotIn('buy_price', json.dumps(data))

    def test_sale_writes_offline_events(self):
        from .models import PosEvent
        r = self._post('/pos/api/sale/', {'buyer': 'زبون', 'phone': '+964 781 545 3320',
                                           'discount': 250, 'items': [
                                               {'u': str(self.p1.uuid), 'q': 2, 'p': 1500},
                                               {'u': str(self.p2.uuid), 'q': 1, 'p': 250}]})
        d = r.json()
        self.assertTrue(d['ok'], d)
        self.assertEqual(d['receipt_no'], 'AP-1')
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.quantity, 1)
        sale = PosEvent.objects.get(entity='sale')
        self.assertEqual(sale.device_id, self.profile.device_id)
        self.assertEqual(sale.user_name, 'انور')
        p = sale.payload
        self.assertEqual(p['total'], 3250.0)
        self.assertEqual(p['discount'], 250.0)
        self.assertEqual(p['phone'], '07815453320')
        self.assertEqual({i['quantity'] for i in p['items']}, {2, 1})
        moves = PosEvent.objects.filter(entity='stock_move', device_id=self.profile.device_id)
        self.assertEqual(sorted(m.payload['delta'] for m in moves), [-2, -1])
        self.assertTrue(all(m.payload['ref_uuid'] == p['uuid'] for m in moves))
        page = self.client.get(f"/pos/receipt/{p['uuid']}/")
        self.assertContains(page, 'AP-1')
        self.assertContains(page, '3,000.00 د.ع')
        sales = self.client.get('/pos/api/sales/').json()['sales']
        self.assertEqual(sales[0]['no'], 'AP-1')
        self.assertEqual(sales[0]['net'], 3000.0)
        d2 = self._post('/pos/api/sale/', {'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]}).json()
        self.assertEqual(d2['receipt_no'], 'AP-2')

    def test_oversell_rejected(self):
        from .models import PosEvent
        r = self._post('/pos/api/sale/', {'items': [{'u': str(self.p1.uuid), 'q': 4, 'p': 1500}]})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(PosEvent.objects.exists())
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.last_receipt_no, 0)

    def test_deleted_sale_hidden(self):
        from .models import PosEvent
        d = self._post('/pos/api/sale/', {'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]}).json()
        PosEvent.objects.create(uuid='del-1', entity='sale', entity_uuid=d['uuid'], op='delete',
                                payload={'uuid': d['uuid'], 'deleted_at': 'x'}, device_id='pc')
        self.assertEqual(self.client.get('/pos/api/sales/').json()['sales'], [])

    def test_project_add_update_payment(self):
        from .models import PosEvent
        d = self._post('/pos/api/projects/save/', {'name': 'مشروع تخرج', 'person': 'علي',
                                                    'practical_price': '200,000', 'materials_cost': 80000,
                                                    'theory_price': 100000, 'theory_share_pct': ''}).json()
        self.assertTrue(d['ok'])
        ev = PosEvent.objects.get(entity='project')
        for key in ('name', 'person', 'phone', 'practical_details', 'practical_price', 'materials_cost',
                    'theory_details', 'theory_price', 'theory_owner', 'theory_share_pct', 'note',
                    'status', 'year', 'archived_at', 'uuid', 'device_id', 'created_at',
                    'updated_at', 'deleted_at'):
            self.assertIn(key, ev.payload)
        self.assertEqual(ev.payload['theory_share_pct'], 80.0)
        self.assertEqual(ev.payload['status'], 'open')
        r = self._post('/pos/api/projects/payment/', {'project_uuid': d['uuid'], 'kind': 'client',
                                                       'amount': 150000, 'date': '2026-11-21'}).json()
        self.assertTrue(r['ok'])
        self._post('/pos/api/projects/save/', {'uuid': d['uuid'], 'name': 'مشروع تخرج 2',
                                                'practical_price': 200000, 'materials_cost': 80000,
                                                'theory_price': 100000, 'theory_share_pct': 80})
        projects = self.client.get('/pos/api/projects/').json()['projects']
        self.assertEqual(len(projects), 1)
        pj = projects[0]
        self.assertEqual(pj['name'], 'مشروع تخرج 2')
        self.assertEqual(pj['fin']['total_fees'], 300000)
        self.assertEqual(pj['fin']['client_remaining'], 150000)
        self.assertEqual(pj['fin']['our_income'], 140000)  # 120000 ربح عملي + 20000 حصتنا
        self.assertEqual(PosEvent.objects.filter(entity='project', op='update').count(), 1)

    def test_seller_and_editable_date(self):
        d = self._post('/pos/api/sale/', {'date': '2026-11-20T09:30',
                                           'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]}).json()
        row = self.client.get('/pos/api/sales/').json()['sales'][0]
        self.assertEqual(row['date'], '2026-11-20 09:30')
        self.assertEqual(row['seller'], 'انور · البيع المباشر')
        page = self.client.get(f"/pos/receipt/{d['uuid']}/")
        self.assertContains(page, 'انور · البيع المباشر')
        self.assertContains(page, '2026-11-20 09:30')
        home = self.client.get('/pos/')
        self.assertContains(home, 'AP-2')
        # تاريخ غير صالح → الآن
        d2 = self._post('/pos/api/sale/', {'date': 'xx', 'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]})
        self.assertTrue(d2.json()['ok'])

    def test_project_duration_and_first_payment(self):
        from .models import PosEvent
        d = self._post('/pos/api/projects/save/', {'name': 'p', 'duration': 'أسبوعان',
                                                    'practical_price': 100000, 'first_pay': 30000}).json()
        ev = PosEvent.objects.get(entity='project')
        self.assertEqual(ev.payload['duration'], 'أسبوعان')
        pay = PosEvent.objects.get(entity='project_payment')
        self.assertEqual(pay.payload['amount'], 30000.0)
        self.assertEqual(pay.payload['note'], 'دفعة أولى')
        pj = self.client.get('/pos/api/projects/').json()['projects'][0]
        self.assertEqual(pj['duration'], 'أسبوعان')
        self.assertEqual(pj['fin']['client_remaining'], 70000)
        # التعديل لا يضيف دفعة أولى ثانية
        self._post('/pos/api/projects/save/', {'uuid': d['uuid'], 'name': 'p', 'first_pay': 5})
        self.assertEqual(PosEvent.objects.filter(entity='project_payment').count(), 1)


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class AdminPanelTests(TestCase):
    """لوحة الإدارة الجديدة: الرئيسية، مساحة المنتجات والأسعار، الطلبات ومشاركة الوصل."""

    def setUp(self):
        from django.contrib.auth.models import User

        from .models import Order, OrderItem, SiteSettings, StockMove
        from .pos_sync import record_online_order_moves
        self.boss = User.objects.create_superuser('panel', 'p@x.com', 'pw-12345678')
        self.client.force_login(self.boss)
        s = SiteSettings.load()
        s.usd_rate = 1750
        s.save()
        self.p = Product.objects.create(name='Arduino Uno | أردوينو أونو', sku='12', buy_price=5000,
                                        sell_price=8000, quantity=10, reviewed=True, needs_review=True)
        self.hidden = Product.objects.create(name='Hidden Thing', sku='99', sell_price=0, quantity=0)
        StockMove.objects.create(uuid='open-p', product=self.p, product_uuid=str(self.p.uuid), delta=10, reason='opening')
        self.order = Order.objects.create(full_name='زبون اللوحة', phone='9647701234567', province='بغداد',
                                          address='الكرادة', subtotal=16000, delivery_fee=6000, total=22000)
        OrderItem.objects.create(order=self.order, product=self.p, product_sku='12', product_name='أردوينو',
                                 price=8000, quantity=2, line_total=16000)
        record_online_order_moves(self.order)

    def _save(self, pk, **data):
        return self.client.post(reverse('admin:store_productreview_ws_save', args=[pk]),
                                data=json.dumps(data), content_type='application/json')

    def test_dashboard_and_sidebar(self):
        r = self.client.get(reverse('admin:index'))
        self.assertContains(r, 'يحتاج انتباهك')
        self.assertContains(r, 'طلبات جديدة تنتظر التأكيد')
        self.assertContains(r, 'pn-side')
        self.assertContains(r, 'المنتجات والأسعار')
        self.assertContains(r, 'panel/panel.css')

    def test_workspace_lists_filters_and_searches(self):
        url = reverse('admin:store_productreview_changelist')
        r = self.client.get(url)
        self.assertTemplateUsed(r, 'admin/store/productreview/workspace.html')
        self.assertContains(r, 'Arduino Uno')
        self.assertContains(r, 'Hidden Thing')
        r = self.client.get(url, {'f': 'hidden'})
        self.assertNotContains(r, 'Arduino Uno')
        self.assertContains(r, 'Hidden Thing')
        r = self.client.get(url, {'q': '12'})
        self.assertContains(r, 'Arduino Uno')
        self.assertNotContains(r, 'Hidden Thing')
        self.assertEqual(self.client.get(reverse('admin:store_productreview_classic')).status_code, 200)

    def test_saving_usd_computes_prices_like_the_admin(self):
        res = self._save(self.p.pk, price_usd=20).json()
        self.assertTrue(res['ok'])
        self.p.refresh_from_db()
        self.assertEqual((self.p.buy_price, self.p.sell_price), tuple(map(float, self.p.compute_prices())))
        self.assertEqual(res['row']['sell'], self.p.sell_price)
        self.assertTrue(res['row']['verified'])

    def test_manual_sell_is_kept_and_visibility_clears_attention(self):
        res = self._save(self.p.pk, sell_price='9,250', reviewed=True).json()
        self.assertTrue(res['ok'])
        self.p.refresh_from_db()
        self.assertEqual(self.p.sell_price, 9250)
        self.assertFalse(self.p.needs_review)
        self.assertFalse(self._save(self.p.pk, sell_price='abc').json()['ok'])
        self._save(self.p.pk, reviewed=False, name='  اسم جديد  ')
        self.p.refresh_from_db()
        self.assertFalse(self.p.reviewed)
        self.assertEqual(self.p.name, 'اسم جديد')

    def test_bulk_show_hide(self):
        url = reverse('admin:store_productreview_ws_bulk')
        r = self.client.post(url, data=json.dumps({'ids': [self.p.pk, self.hidden.pk], 'action': 'hide'}),
                             content_type='application/json').json()
        self.assertEqual(r['updated'], 2)
        self.assertEqual(Product.objects.filter(reviewed=True).count(), 0)

    def test_staff_only(self):
        self.client.logout()
        r = self._save(self.p.pk, sell_price=1)
        self.assertEqual(r.status_code, 302)
        self.p.refresh_from_db()
        self.assertEqual(self.p.sell_price, 8000)

    def test_orders_list_and_order_page_share(self):
        r = self.client.get(reverse('admin:store_order_changelist'), {'status': 'pending'})
        self.assertTemplateUsed(r, 'admin/store/order/orders.html')
        self.assertContains(r, 'زبون اللوحة')
        self.assertContains(r, 'https://wa.me/9647701234567')
        r = self.client.get(reverse('admin:store_order_change', args=[self.order.pk]))
        self.assertContains(r, 'حافظة 12')
        self.assertContains(r, 'https://wa.me/9647701234567?text=')
        self.assertContains(r, f'/invoice/{self.order.uuid}/')
        self.assertEqual(self.client.get(reverse('admin:store_order_classic')).status_code, 200)

    def test_quick_status_buttons(self):
        url = reverse('admin:store_order_set_status', args=[self.order.pk])
        self.client.post(url, {'quick_status': 'delivered'})      # غير مسموح من «جديد»
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'pending')
        self.client.post(url, {'quick_status': 'confirmed'})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'confirmed')
        self.client.post(url, {'quick_status': 'cancelled'})
        self.order.refresh_from_db()
        self.p.refresh_from_db()
        self.assertEqual(self.order.status, 'cancelled')
        self.assertEqual(self.order.cancelled_by, 'admin')
        self.assertEqual(self.p.quantity, 10)                    # عادت المواد للمخزون

    def test_public_invoice_has_no_sku(self):
        self.client.logout()
        r = self.client.get(f'/invoice/{self.order.uuid}/', HTTP_HOST='localhost')
        self.assertContains(r, 'وصل طلب #')
        self.assertContains(r, 'زبون اللوحة')
        self.assertNotContains(r, 'حافظة')
        self.assertEqual(r['X-Robots-Tag'], 'noindex, nofollow')
        import uuid as U
        self.assertEqual(self.client.get(f'/invoice/{U.uuid4()}/', HTTP_HOST='localhost').status_code, 404)


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class StockCheckTests(TestCase):
    """تدقيق المنتجات بالتقليب: يمين يُظهر ويؤكّد السعر، يسار يُخفي، الحجز بين شخصين، التراجع."""

    def setUp(self):
        from .models import StockCheckLink
        self.a = StockCheckLink.objects.create(name='انور')
        self.b = StockCheckLink.objects.create(name='مهند')
        self.p1 = Product.objects.create(name='حساس 1', sku='1', buy_price=1000, sell_price=2000, quantity=3,
                                         reviewed=False, needs_review=True)
        self.p2 = Product.objects.create(name='حساس 2', sku='2', buy_price=1000, sell_price=2500, quantity=3,
                                         price_usd=1.0)
        self.p3 = Product.objects.create(name='حساس 3', sku='3', sell_price=3000, quantity=0)

    def _act(self, link, **data):
        return self.client.post(f'/check/{link.token}/act/', data=json.dumps(data),
                                content_type='application/json', HTTP_HOST='localhost')

    def test_page_needs_a_valid_token(self):
        self.assertEqual(self.client.get('/check/wrong/', HTTP_HOST='localhost').status_code, 404)
        r = self.client.get(f'/check/{self.a.token}/', HTTP_HOST='localhost')
        self.assertEqual([c['name'] for c in r.context['cards']], ['حساس 1', 'حساس 2', 'حساس 3'])
        self.assertContains(r, 'تدقيق المنتجات')
        self.assertEqual(r['X-Robots-Tag'], 'noindex, nofollow')
        self.a.is_active = False
        self.a.save()
        self.assertEqual(self.client.get(f'/check/{self.a.token}/', HTTP_HOST='localhost').status_code, 404)

    def test_confirm_shows_and_locks_an_unverified_price(self):
        r = self._act(self.a, id=self.p1.pk, action='ok', sell='2,000').json()
        self.assertTrue(r['ok'])
        self.p1.refresh_from_db()
        self.assertTrue(self.p1.reviewed)
        self.assertFalse(self.p1.needs_review)
        self.assertTrue(self.p1.price_locked)        # أُكِّد كما هو → صار مؤكَّداً
        self.assertEqual(self.p1.sell_price, 2000)

    def test_confirm_keeps_auto_price_unlocked_unless_changed(self):
        self._act(self.a, id=self.p2.pk, action='ok', sell=2500)
        self.p2.refresh_from_db()
        self.assertFalse(self.p2.price_locked)       # له سعر دولاري → يبقى على التسعير التلقائي
        self._act(self.b, id=self.p3.pk, action='ok', sell='٣٥٠٠', name='حساس ثلاثة')
        self.p3.refresh_from_db()
        self.assertEqual(self.p3.sell_price, 3500)
        self.assertTrue(self.p3.price_locked)
        self.assertEqual(self.p3.name, 'حساس ثلاثة')

    def test_zero_price_cannot_be_confirmed_and_hide_hides(self):
        self.assertFalse(self._act(self.a, id=self.p1.pk, action='ok', sell='0').json()['ok'])
        self._act(self.a, id=self.p2.pk, action='hide')
        self.p2.refresh_from_db()
        self.assertFalse(self.p2.reviewed)

    def test_cards_are_split_between_people_and_done_ones_leave(self):
        from . import stock_check
        cards_a, _ = stock_check._batch(self.a, 'all', '', [])
        self.assertEqual({c['id'] for c in cards_a}, {self.p1.pk, self.p2.pk, self.p3.pk})
        cards_b, _ = stock_check._batch(self.b, 'all', '', [])
        self.assertEqual(cards_b, [])                # كلها محجوزة لأنور الآن
        self._act(self.a, id=self.p1.pk, action='skip')
        cards_b, _ = stock_check._batch(self.b, 'all', '', [])
        self.assertEqual([c['id'] for c in cards_b], [self.p1.pk])
        self._act(self.b, id=self.p1.pk, action='ok', sell=2000)
        self.assertNotIn(self.p1.pk, [p.pk for p in stock_check._pending(self.a)])
        self.assertEqual(stock_check.progress()['done'], 1)

    def test_undo_restores_the_product(self):
        cid = self._act(self.a, id=self.p1.pk, action='ok', sell=2750).json()['cid']
        r = self.client.post(f'/check/{self.a.token}/undo/', data=json.dumps({'cid': cid}),
                             content_type='application/json', HTTP_HOST='localhost').json()
        self.assertTrue(r['ok'])
        self.p1.refresh_from_db()
        self.assertFalse(self.p1.reviewed)
        self.assertTrue(self.p1.needs_review)
        self.assertFalse(self.p1.price_locked)
        self.assertEqual(self.p1.sell_price, 2000)
        # شخص آخر لا يتراجع عن تقليبة غيره
        cid = self._act(self.a, id=self.p1.pk, action='hide').json()['cid']
        r = self.client.post(f'/check/{self.b.token}/undo/', data=json.dumps({'cid': cid}),
                             content_type='application/json', HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 404)

    def test_photo_from_phone(self):
        import io
        import shutil
        import tempfile

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        media_root = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=media_root):
                buf = io.BytesIO()
                Image.new('RGB', (300, 200), (200, 30, 30)).save(buf, 'JPEG')
                f = SimpleUploadedFile('p.jpg', buf.getvalue(), content_type='image/jpeg')
                r = self.client.post(f'/check/{self.a.token}/photo/', {'id': self.p1.pk, 'photo': f},
                                     HTTP_HOST='localhost').json()
                self.assertTrue(r['ok'])
                self.p1.refresh_from_db()
                self.assertTrue(self.p1.image)
        finally:
            shutil.rmtree(media_root, ignore_errors=True)

    def test_admin_board_add_person_and_new_round(self):
        from django.contrib.auth.models import User
        from . import stock_check
        self.client.force_login(User.objects.create_superuser('ck', 'c@x.com', 'pw-12345678'))
        self._act(self.a, id=self.p1.pk, action='ok', sell=2900)
        r = self.client.get(reverse('admin:store_stockchecklink_changelist'))
        self.assertContains(r, 'تدقيق المنتجات بالتقليب')
        self.assertContains(r, f'/check/{self.a.token}/')
        self.assertContains(r, 'أسعار تغيّرت في هذه الجولة')
        self.client.post(reverse('admin:store_stockchecklink_add_person'), {'name': 'علي'})
        from .models import StockCheckLink
        self.assertTrue(StockCheckLink.objects.filter(name='علي').exists())
        self.assertEqual(stock_check.progress()['done'], 1)
        self.client.post(reverse('admin:store_stockchecklink_new_round'))
        self.assertEqual(stock_check.progress()['done'], 0)


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class VerifiedByTests(TestCase):
    """«دقّقه»: يُسجَّل اسم من أكّد المنتج (من البطاقات أو لوحة المنتجات) ويُعاد عند التراجع."""

    def setUp(self):
        from django.contrib.auth.models import User

        from .models import SiteSettings, StockCheckLink
        s = SiteSettings.load()
        s.usd_rate = 1750
        s.save()
        self.link = StockCheckLink.objects.create(name='مهند')
        self.p = Product.objects.create(name='Sensor | حساس', legacy_name='حساس قديم', sku='5',
                                        buy_price=4000, sell_price=6000, quantity=2, price_usd=2.0)
        self.boss = User.objects.create_superuser('07815453320', 'v@x.com', 'pw-12345678')

    def test_card_confirm_records_the_person_and_undo_clears_it(self):
        r = self.client.post(f'/check/{self.link.token}/act/', content_type='application/json', HTTP_HOST='localhost',
                             data=json.dumps({'id': self.p.pk, 'action': 'ok', 'sell': 6000, 'name': 'حساس قديم'})).json()
        self.p.refresh_from_db()
        self.assertEqual(self.p.verified_by, 'مهند')
        self.assertIsNotNone(self.p.verified_at)
        self.assertEqual(self.p.name, 'حساس قديم')          # اختار الاسم السابق
        self.client.post(f'/check/{self.link.token}/undo/', content_type='application/json', HTTP_HOST='localhost',
                         data=json.dumps({'cid': r['cid']}))
        self.p.refresh_from_db()
        self.assertEqual(self.p.verified_by, '')
        self.assertEqual(self.p.name, 'Sensor | حساس')

    def test_card_shows_price_breakdown(self):
        from . import stock_check
        card = stock_check._card(self.p)
        k = card['calc']
        self.assertEqual(k['base'], 3500)                    # 2$ × 1750
        self.assertEqual(k['ship_pct'], 45)                  # شريحة 1–3$
        self.assertEqual(k['buy'], self.p.compute_prices()[0])
        self.assertEqual(k['plan_sell'], self.p.compute_prices()[1])
        self.assertIn('google.com/search', card['google'])

    def test_workspace_show_uses_the_shop_name(self):
        from .models import MobilePosProfile
        MobilePosProfile.objects.create(user=self.boss, pos_username='انور', receipt_prefix='AP')
        self.client.force_login(self.boss)
        self.client.post(reverse('admin:store_productreview_ws_save', args=[self.p.pk]),
                         data=json.dumps({'reviewed': True}), content_type='application/json')
        self.p.refresh_from_db()
        self.assertEqual(self.p.verified_by, 'انور')
        r = self.client.get(reverse('admin:store_productreview_changelist'), {'by': 'انور'})
        self.assertEqual([row['id'] for row in r.context['rows']], [self.p.pk])


class DeliveryAndAddressTests(TestCase):
    """أجور التوصيل حسب المحافظة (النجف 4000 والباقي 6000)، والعنوان: محافظة ← منطقة ← نقطة دالة."""

    def setUp(self):
        from .models import SiteSettings
        self.s = SiteSettings.load()
        self.p = Product.objects.create(name='مقاومة', sku='9', sell_price=10000, quantity=5, reviewed=True)

    def _checkout_session(self, phone='9647701112233'):
        session = self.client.session
        session['cart'] = {str(self.p.pk): {'qty': 2}}
        session['otp_verified'] = True
        session['otp_phone'] = phone
        session['customer_phone'] = phone
        session.save()

    def test_fee_by_province_and_text(self):
        self.assertEqual(self.s.delivery_fee_for('النجف'), 4000)
        self.assertEqual(self.s.delivery_fee_for('بغداد'), 6000)
        self.assertEqual(self.s.delivery_fee_for(), 6000)
        self.assertIn('النجف 4,000', self.s.delivery_fee_text())
        from django.core.exceptions import ValidationError
        self.s.delivery_fees_by_province = 'نجف = 4000'
        with self.assertRaises(ValidationError):
            self.s.clean()

    def test_checkout_saves_district_landmark_and_najaf_fee(self):
        from .models import Order
        self._checkout_session()
        r = self.client.post('/checkout/details/', {
            'full_name': 'علي حسن كاظم', 'province': 'النجف', 'district': 'حي الأمير',
            'address': 'شارع 20 دار 5', 'landmark': 'قرب جامع الحكيم'}, HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 302)
        o = Order.objects.get()
        self.assertEqual((o.delivery_fee, o.total), (4000, 24000))
        self.assertEqual(o.district, 'حي الأمير')
        self.assertEqual(o.address_line, 'حي الأمير — شارع 20 دار 5 — أقرب نقطة دالة: قرب جامع الحكيم')

    def test_other_provinces_pay_general_fee_and_district_is_optional(self):
        from .models import Order
        self._checkout_session('9647709998877')
        self.client.post('/checkout/details/', {
            'full_name': 'زيد علي حسين', 'province': 'بغداد', 'district': 'أخرى',
            'address': 'الكرادة داخل'}, HTTP_HOST='localhost')
        o = Order.objects.get()
        self.assertEqual(o.delivery_fee, 6000)
        self.assertEqual(o.district, '')
        self.assertEqual(o.address_line, 'الكرادة داخل')

    def test_province_is_required(self):
        from .models import Order
        self._checkout_session()
        r = self.client.post('/checkout/details/', {'full_name': 'علي حسن كاظم', 'province': 'مدينة وهمية',
                                                    'address': 'شارع'}, HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Order.objects.exists())

    def test_checkout_page_lists_areas(self):
        self._checkout_session()
        r = self.client.get('/checkout/details/', HTTP_HOST='localhost')
        self.assertContains(r, 'addr-areas')
        self.assertContains(r, 'أقرب نقطة دالة')
        self.assertEqual(r.context['fee_map']['النجف'], 4000)


class HiddenProductPreviewTests(TestCase):
    """زر «كيف يبدو في الموقع»: المخفي يُعرض لصاحب رابط التدقيق أو المدير فقط، ولا يُحسب مشاهدة."""

    def setUp(self):
        from .models import StockCheckLink
        self.link = StockCheckLink.objects.create(name='انور')
        self.p = Product.objects.create(name='منتج مخفي للمعاينة', sku='77', sell_price=5000, reviewed=False)

    def test_hidden_product_needs_a_check_link_or_staff(self):
        url = f'/product/{self.p.pk}/'
        self.assertEqual(self.client.get(url, HTTP_HOST='localhost').status_code, 404)
        self.assertEqual(self.client.get(url, {'chk': 'wrong'}, HTTP_HOST='localhost').status_code, 404)
        r = self.client.get(url, {'chk': self.link.token}, HTTP_HOST='localhost')
        self.assertContains(r, 'مخفي عن الزبائن')
        self.assertEqual(r['X-Robots-Tag'], 'noindex, nofollow')
        self.p.refresh_from_db()
        self.assertEqual(self.p.views_count, 0)
        self.link.is_active = False
        self.link.save()
        self.assertEqual(self.client.get(url, {'chk': self.link.token}, HTTP_HOST='localhost').status_code, 404)

    def test_visible_product_has_no_preview_banner(self):
        self.p.reviewed = True
        self.p.save()
        r = self.client.get(f'/product/{self.p.pk}/', HTTP_HOST='localhost')
        self.assertNotContains(r, 'مخفي عن الزبائن')


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class PartnerFeedTests(TestCase):
    """الربط مع المتاجر الشريكة: إصدارات التغيير، السحب بالمفتاح، والإشعار الموقَّع."""

    def setUp(self):
        from .models import PartnerStore
        self.partner = PartnerStore.objects.create(name='شمس العراق', webhook_url='https://partner.test/hook/')
        self.a = Product.objects.create(name='Uno | أردوينو', sku='1', buy_price=5000, sell_price=8000,
                                        quantity=4, reviewed=True)
        self.b = Product.objects.create(name='مخفي', sku='2', sell_price=3000, quantity=1, reviewed=False)

    def _get(self, url, key=None, **params):
        headers = {'HTTP_AUTHORIZATION': f'Bearer {key or self.partner.api_key}'}
        return self.client.get(url, params, HTTP_HOST='localhost', **headers)

    def test_versions_follow_changes(self):
        from . import partner_feed
        self.assertEqual(partner_feed.refresh_feed(), 1)          # المخفي لا يُنشر
        self.assertEqual(partner_feed.refresh_feed(), 0)          # لا تغيير
        v1 = partner_feed.latest_version()
        Product.objects.filter(pk=self.a.pk).update(sell_price=9000)   # تحديث بلا save() يُلتقط أيضاً
        self.assertEqual(partner_feed.refresh_feed(), 1)
        self.assertGreater(partner_feed.latest_version(), v1)
        Product.objects.filter(pk=self.b.pk).update(reviewed=True)
        Product.objects.filter(pk=self.a.pk).update(reviewed=False)
        self.assertEqual(partner_feed.refresh_feed(), 2)
        from .models import PartnerFeedItem
        self.assertFalse(PartnerFeedItem.objects.get(product_uuid=str(self.a.uuid)).active)

    def test_pull_api_needs_key_and_hides_buy_price(self):
        from . import partner_feed
        partner_feed.refresh_feed()
        self.assertEqual(self.client.get('/api/partner/v1/products/', HTTP_HOST='localhost').status_code, 401)
        self.assertEqual(self._get('/api/partner/v1/products/', key='wrong').status_code, 401)
        data = self._get('/api/partner/v1/products/', since_version=0).json()
        self.assertEqual(data['count'], 1)
        p = data['products'][0]
        self.assertEqual((p['id'], p['price'], p['partner_price'], p['active']), (str(self.a.uuid), 8000, 8000, True))
        self.assertNotIn('buy_price', p)
        self.assertEqual(p['url'], f'https://itcenterstore.com/product/{self.a.pk}/')
        again = self._get('/api/partner/v1/products/', since_version=data['latest_version']).json()
        self.assertEqual(again['products'], [])
        self.assertEqual(self._get('/api/partner/v1/status/').json()['products_published'], 1)
        self.partner.discount_pct = 10
        self.partner.save()
        p = self._get(f'/api/partner/v1/products/{self.a.uuid}/').json()['product']
        self.assertEqual(p['partner_price'], 7250)                # 7200 مقرّباً لأعلى 250

    def test_webhook_is_signed_and_retried(self):
        from unittest import mock

        from . import partner_feed
        partner_feed.refresh_feed()
        sent = {}

        def ok_post(url, data=None, headers=None, timeout=None):
            sent.update(url=url, body=data, headers=headers)
            return mock.Mock(status_code=200, text='ok')
        with mock.patch('requests.post', side_effect=ok_post):
            n, err = partner_feed.deliver(self.partner)
        self.assertEqual((n, err), (1, ''))
        ts = sent['headers']['X-ITC-Timestamp']
        expected = partner_feed.sign(self.partner.webhook_secret, ts, sent['body'])
        self.assertEqual(sent['headers']['X-ITC-Signature'], 'sha256=' + expected)
        body = json.loads(sent['body'])
        self.assertEqual(body['products'][0]['id'], str(self.a.uuid))
        self.partner.refresh_from_db()
        self.assertEqual(self.partner.last_delivered_version, partner_feed.latest_version())
        # تغيير جديد + موقع الشريك معطّل → يُحفظ الخطأ ولا يتقدّم الإصدار
        Product.objects.filter(pk=self.a.pk).update(quantity=0)
        partner_feed.refresh_feed()
        with mock.patch('requests.post', return_value=mock.Mock(status_code=500, text='down')):
            n, err = partner_feed.deliver(self.partner)
        self.assertEqual(n, 0)
        self.partner.refresh_from_db()
        self.assertEqual(self.partner.fail_count, 1)
        self.assertLess(self.partner.last_delivered_version, partner_feed.latest_version())
        # قبل انتهاء مهلة التباطؤ لا نعيد المحاولة
        with mock.patch('requests.post') as post:
            partner_feed.deliver(self.partner)
            post.assert_not_called()

    def test_admin_board_and_command(self):
        from unittest import mock

        from django.contrib.auth.models import User
        from django.core.management import call_command
        with mock.patch('requests.post', return_value=mock.Mock(status_code=200, text='ok')):
            call_command('partner_sync')
        self.partner.refresh_from_db()
        self.assertGreater(self.partner.last_delivered_version, 0)
        self.client.force_login(User.objects.create_superuser('pt', 'p@x.com', 'pw-12345678'))
        r = self.client.get(reverse('admin:store_partnerstore_changelist'))
        self.assertContains(r, 'شمس العراق')
        self.assertContains(r, '✓ متزامن')
        self.assertEqual(self.client.get('/api/partner/v1/docs/', HTTP_HOST='localhost').status_code, 200)


@override_settings(PILOT_CHAT_ENABLED=True, PILOT_CHAT_WEB_PUSH=False, PILOT_SEARCH_ENABLED=False)
class BotHandoffTests(TestCase):
    """البوت والموظف: الزر، الرجوع التلقائي بعد مدة، والمحادثة المغلقة."""

    def setUp(self):
        Product.objects.create(name='DHT11 Temperature Sensor | حساس حرارة ورطوبة DHT11', sku='40',
                               sell_price=3000, quantity=5, reviewed=True)

    def _send(self, text):
        return self.client.post('/chat/send/', data=json.dumps({'text': text, 'page': '/'}),
                                content_type='application/json', HTTP_HOST='localhost').json()

    def _mode(self, mode):
        return self.client.post('/chat/mode/', data=json.dumps({'mode': mode}),
                                content_type='application/json', HTTP_HOST='localhost').json()

    def _thread(self):
        from .models import ChatThread
        return ChatThread.objects.get()

    def test_button_switches_and_bot_stays_quiet_until_timeout(self):
        from datetime import timedelta

        from django.utils import timezone

        from .models import ChatThread
        r = self._send('السلام عليكم')
        self.assertEqual(r['mode'], 'bot')
        self.assertEqual(len(r['messages']), 2)
        r = self._mode('human')
        self.assertEqual(r['mode'], 'human')
        self.assertEqual(self._thread().support_state, 'waiting')
        r = self._send('هلا')                                   # الموظف لم يرد بعد، والمدة لم تنتهِ
        self.assertEqual(len(r['messages']), 1)
        ChatThread.objects.update(handoff_at=timezone.now() - timedelta(minutes=11))
        r = self._send('هلا')                                   # مرّت 10 دقائق بلا رد → يعود البوت
        self.assertEqual(len(r['messages']), 2)
        self.assertIn('موظف الدعم ما رد بعد', r['messages'][1]['text'])
        self.assertEqual(self._thread().support_state, 'waiting')   # يبقى مُعلَّماً للموظف
        r = self._mode('bot')
        self.assertEqual(r['mode'], 'bot')
        self.assertEqual(self._thread().support_state, 'bot')

    def test_bot_keeps_helping_when_it_was_the_one_that_handed_off(self):
        self._send('عندي مشكلة بالطلب')                         # تحويل من البوت (شكوى)
        t = self._thread()
        self.assertEqual((t.support_state, t.handoff_by), ('waiting', 'bot'))
        r = self._send('هلا')
        self.assertEqual(len(r['messages']), 2)                # البوت يبقى يجيب
        self.assertEqual(r['mode'], 'bot')

    def test_staff_reply_silences_bot_then_it_returns_after_idle(self):
        from datetime import timedelta

        from django.contrib.auth.models import User
        from django.utils import timezone

        from .models import ChatMessage, ChatThread
        self._send('هلا')
        t = self._thread()
        boss = User.objects.create_superuser('sup', 's@x.com', 'pw-12345678')
        staff = Client()
        staff.force_login(boss)
        staff.post(reverse('admin:store_chat_reply', args=[t.pk]), data=json.dumps({'text': 'أهلاً، كيف أساعدك؟'}),
                   content_type='application/json')
        self.assertEqual(self._thread().support_state, 'human')
        self.assertEqual(len(self._send('شكراً')['messages']), 1)   # الموظف حاضر → البوت ساكت
        ChatMessage.objects.filter(admin_user__isnull=False).update(created_at=timezone.now() - timedelta(minutes=31))
        self.assertEqual(len(self._send('هلا')['messages']), 2)     # مرّت 30 دقيقة → يعود البوت
        # الموظف يعيدها للبوت من صندوق المحادثات
        ChatThread.objects.update(support_state='human')
        staff.post(reverse('admin:store_chat_reply', args=[t.pk]), data=json.dumps({'action': 'to_bot'}),
                   content_type='application/json')
        self.assertEqual(self._thread().support_state, 'bot')

    def test_closed_thread_restarts_with_the_bot_and_hash_requests_staff(self):
        from .models import ChatThread
        self._send('هلا')
        ChatThread.objects.update(is_closed=True, support_state='human')
        r = self._send('هلا')
        self.assertEqual(len(r['messages']), 2)
        self.assertEqual(self._thread().support_state, 'bot')
        r = self._send('#')
        self.assertEqual(r['mode'], 'human')
        self.assertIn('حوّلتك لموظف الدعم', r['messages'][1]['text'])


@override_settings(PILOT_CHAT_ENABLED=True, PILOT_CHAT_WEB_PUSH=False, PILOT_SEARCH_ENABLED=False)
class BotUnderstandingTests(TestCase):
    """البحث بالكلمات والمرادفات والأخطاء الإملائية، والقائمة المرقّمة، والسؤال الفني."""

    def setUp(self):
        mk = lambda name, sku, price, qty=5, desc='': Product.objects.create(
            name=name, sku=sku, sell_price=price, quantity=qty, reviewed=True, description=desc)
        self.dht = mk('DHT11 Temperature Sensor | حساس حرارة ورطوبة DHT11', '40', 3500)
        self.servo = mk('SG90 Servo Motor | محرك سيرفو صغير SG90', '41', 2250,
                        desc='محرك سيرفو بزاوية 180 درجة ويعمل بجهد 4.8–6V')
        self.lcd = mk('LCD 16×2 Green 5V | شاشة LCD ‏16×2 خضراء 5V', '42', 2750)
        self.pump = mk('Mini Submersible Pump | مضخة ماء غاطسة صغيرة', '43', 3750)
        self.box = mk('Arduino Uno case | علبة اردوينو اونو', '44', 2000)
        self.uno = mk('arduino uno | اردوينو اونو', '45', 11750)

    def _ask(self, text):
        return self.client.post('/chat/send/', data=json.dumps({'text': text, 'page': '/'}),
                                content_type='application/json', HTTP_HOST='localhost').json()['messages'][-1]['text']

    def test_synonyms_typos_and_iraqi_names(self):
        self.assertIn('DHT11', self._ask('عندكم حساس حرارة؟'))
        self.assertIn('DHT11', self._ask('حساص حراره'))
        self.assertIn('SG90', self._ask('ابي سيرفو'))
        self.assertIn('16×2', self._ask('عندكم شاشة 16x2'))
        self.assertIn('مضخة', self._ask('اريد ماطور ماي'))

    def test_main_product_before_accessory_and_pick_by_number(self):
        reply = self._ask('شكد سعر الاردوينو اونو')
        self.assertIn('اردوينو اونو:', reply)
        self.assertNotIn('علبة', reply)                       # الملحق لا يُقدَّم على البورد
        reply = self._ask('الفرق بين سيرفو و مضخة')
        self.assertIn('1)', reply)
        first = reply.split('1)')[1].split('\n')[0]
        self.assertIn(first.split(':')[0].strip(), self._ask('1'))

    def test_technical_question_answers_from_product_data(self):
        from .models import ChatThread
        reply = self._ask('هل يصلح سيرفو SG90 مع اردوينو')
        self.assertIn('4.8–6V', reply)
        self.assertEqual(ChatThread.objects.get().support_state, 'bot')

    def test_project_request_reaches_the_team(self):
        from .models import ChatThread
        self.assertIn('/graduation-projects/', self._ask('احتاج مساعدة بمشروع تخرج'))
        t = ChatThread.objects.get()
        self.assertEqual((t.support_state, t.handoff_by), ('waiting', 'bot'))


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class GreyListTests(TestCase):
    """القائمة الرمادية: تأجيل منتج للتأكيد بالمحل دون تغييره، ثم حسمه لاحقاً."""

    def setUp(self):
        from .models import StockCheckLink
        self.link = StockCheckLink.objects.create(name='مهند')
        self.p = Product.objects.create(name='حساس مجهول', sku='7', sell_price=4000, quantity=2, reviewed=False)
        self.q = Product.objects.create(name='قطعة أخرى', sku='8', sell_price=1000, quantity=1, reviewed=False)

    def _act(self, **data):
        return self.client.post(f'/check/{self.link.token}/act/', data=json.dumps(data),
                                content_type='application/json', HTTP_HOST='localhost').json()

    def test_grey_keeps_product_and_moves_it_to_the_grey_list(self):
        from . import stock_check
        r = self._act(id=self.p.pk, action='grey', note='تأكيد السعر', sell='4,500')
        self.assertEqual(r['grey'], 1)
        self.p.refresh_from_db()
        self.assertEqual((self.p.reviewed, self.p.sell_price, self.p.price_locked), (False, 4000, False))
        # خرج من البطاقات العادية، وصار في القائمة الرمادية مع سببه والسعر المقترح
        self.assertNotIn(self.p.pk, [x.pk for x in stock_check._pending(self.link)])
        cards, _ = stock_check._batch(self.link, 'grey', '', [])
        self.assertEqual([c['id'] for c in cards], [self.p.pk])
        self.assertEqual(cards[0]['grey']['note'], 'تأكيد السعر')
        self.assertEqual(cards[0]['grey']['proposed'], 4500)
        # تأكيده لاحقاً بالمحل (يمين) يخرجه من القائمة الرمادية
        r = self._act(id=self.p.pk, action='ok', sell=4500)
        self.assertEqual(r['grey'], 0)
        self.p.refresh_from_db()
        self.assertTrue(self.p.reviewed)
        self.assertEqual(self.p.sell_price, 4500)

    def test_undo_grey_returns_the_card(self):
        from . import stock_check
        cid = self._act(id=self.q.pk, action='grey', note='')['cid']
        r = self.client.post(f'/check/{self.link.token}/undo/', data=json.dumps({'cid': cid}),
                             content_type='application/json', HTTP_HOST='localhost').json()
        self.assertTrue(r['ok'])
        self.assertEqual(r['grey'], 0)
        self.assertIn(self.q.pk, [x.pk for x in stock_check._pending(self.link)])

    def test_admin_sees_the_grey_list(self):
        from django.contrib.auth.models import User
        self._act(id=self.p.pk, action='grey', note='تأكيد وجودها بالحافظة')
        self.client.force_login(User.objects.create_superuser('gr', 'g@x.com', 'pw-12345678'))
        r = self.client.get(reverse('admin:store_stockchecklink_changelist'))
        self.assertContains(r, 'تأكيد وجودها بالحافظة')
        self.assertContains(r, '?mode=grey')
        r = self.client.get(reverse('admin:store_productreview_changelist'), {'f': 'grey'})
        self.assertEqual([row['id'] for row in r.context['rows']], [self.p.pk])
        self.assertContains(self.client.get(reverse('admin:index')), 'منتجات بانتظار التأكيد بالمحل')


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class OfflinePushTests(TestCase):
    """تعديلات الموقع (التقليب/الإدارة/إعادة التسعير) تصل حاسبات الأوفلاين كحدث «product»."""

    def setUp(self):
        from .models import PosEvent, StockCheckLink
        self.link = StockCheckLink.objects.create(name='انور')
        self.p = Product.objects.create(name='Sweep-hands SW v2.0', sku='129', buy_price=2000, sell_price=0,
                                        quantity=3, reviewed=False)
        PosEvent.objects.create(uuid='e1', entity='product', entity_uuid=str(self.p.uuid), op='insert',
                                device_id='pc-1', created_at='2026-10-01T10:00:00.000Z',
                                payload={'uuid': str(self.p.uuid), 'name': 'Sweep-hands SW v2.0', 'sku': '129',
                                         'buy_price': 2000, 'sell_price': 0, 'min_stock': 7,
                                         'updated_at': '2026-10-01T10:00:00.000Z', 'deleted_at': None})

    def _events(self):
        from .models import PosEvent
        return list(PosEvent.objects.filter(device_id='website', entity='product').order_by('seq'))

    def _act(self, **data):
        return self.client.post(f'/check/{self.link.token}/act/', data=json.dumps(data),
                                content_type='application/json', HTTP_HOST='localhost').json()

    def test_card_confirm_pushes_name_and_price_keeping_min_stock(self):
        r = self._act(id=self.p.pk, action='ok', sell=5000, name='Hand Sweep Sensor Module')
        ev = self._events()
        self.assertEqual(len(ev), 1)
        pl = ev[0].payload
        self.assertEqual((pl['name'], pl['sell_price'], pl['buy_price'], pl['sku'], pl['min_stock']),
                         ('Hand Sweep Sensor Module', 5000.0, 2000.0, '129', 7))
        self.assertNotIn('quantity', pl)
        self.assertEqual(ev[0].user_name, 'انور')
        self.p.refresh_from_db()
        self.assertEqual(self.p.pos_updated_at, pl['updated_at'])
        # التراجع يعيد القيم القديمة للأوفلاين أيضاً
        self.client.post(f'/check/{self.link.token}/undo/', data=json.dumps({'cid': r['cid']}),
                         content_type='application/json', HTTP_HOST='localhost')
        ev = self._events()
        self.assertEqual(len(ev), 2)
        self.assertEqual((ev[1].payload['name'], ev[1].payload['sell_price']), ('Sweep-hands SW v2.0', 0.0))

    def test_nothing_sent_when_offline_already_matches_or_product_unknown(self):
        from .pos_sync import push_products_to_offline
        self.assertEqual(push_products_to_offline([self.p]), 0)
        other = Product.objects.create(name='موقع فقط', sku='9', sell_price=1000, quantity=1)
        self.assertEqual(push_products_to_offline([other]), 0)
        self.assertEqual(self._events(), [])

    def test_reprice_keeps_offline_name(self):
        from .models import SiteSettings
        Product.objects.filter(pk=self.p.pk).update(name='اسم محسّن آلياً', price_usd=2, price_locked=False)
        SiteSettings.load().save()          # يعيد التسعير
        ev = self._events()
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0].payload['name'], 'Sweep-hands SW v2.0')
        self.assertGreater(ev[0].payload['sell_price'], 0)

    def test_command_preview_then_apply(self):
        from django.core.management import call_command
        Product.objects.filter(pk=self.p.pk).update(name='Hand Sweep Sensor', sell_price=5000, verified_by='مهند')
        out = io.StringIO()
        call_command('push_offline_products', stdout=out)
        self.assertIn('تختلف عن الأوفلاين: 1', out.getvalue())
        self.assertEqual(self._events(), [])
        call_command('push_offline_products', '--apply', stdout=io.StringIO())
        self.assertEqual(self._events()[0].payload['name'], 'Hand Sweep Sensor')
        # تشغيل ثانٍ لا يكرر
        call_command('push_offline_products', '--apply', stdout=io.StringIO())
        self.assertEqual(len(self._events()), 1)


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class MobilePosQuoteEditTests(MobilePosTests):
    """الهاتف كالبرنامج: عرض سعر بلا مخزون، تعديل وصل بالفرق، إلغاؤه، ورابط الزبون العام."""

    def _sell(self, **extra):
        body = {'buyer': 'زبون', 'phone': '07701234567', 'items': [
            {'u': str(self.p1.uuid), 'q': 2, 'p': 1500}, {'u': str(self.p2.uuid), 'q': 1, 'p': 250}]}
        body.update(extra)
        d = self._post('/pos/api/sale/', body).json()
        self.assertTrue(d['ok'], d)
        return d['uuid']

    def _qty(self):
        self.p1.refresh_from_db(); self.p2.refresh_from_db()
        return self.p1.quantity, self.p2.quantity

    def test_quote_moves_no_stock_and_is_not_a_sale(self):
        from .models import PosEvent
        # عرض السعر يقبل كمية أكبر من المخزون، ولا حركات
        uuid = self._sell(quote=True, items=[{'u': str(self.p1.uuid), 'q': 50, 'p': 1500}])
        self.assertEqual(self._qty(), (3, 10))
        self.assertFalse(PosEvent.objects.filter(entity='stock_move', payload__ref_uuid=uuid).exists())
        self.assertTrue(PosEvent.objects.get(entity='sale').payload['is_quote'])
        rows = self.client.get('/pos/api/sales/').json()
        self.assertTrue(rows['sales'][0]['quote'])
        self.assertEqual(rows['today_total'], 0)
        page = self.client.get(f'/pos/receipt/{uuid}/')
        self.assertContains(page, 'عرض سعر')
        self.assertContains(page, 'class="wm"')

    def test_edit_moves_only_the_difference_and_converts_quote(self):
        from .models import PosEvent
        uuid = self._sell()
        self.assertEqual(self._qty(), (1, 9))
        got = self.client.get(f'/pos/api/sale/{uuid}/').json()['sale']
        self.assertEqual(sorted(l['q'] for l in got['lines']), [1, 2])
        # p1: 2 → 3 (يخصم 1)، p2 يُحذف (يرجع 1)، مع تغيير المشتري والخصم
        d = self._post('/pos/api/sale/edit/', {'uuid': uuid, 'buyer': 'أحمد', 'phone': '', 'discount': 100,
                                                'date': '2026-12-15T10:30',
                                                'items': [{'u': str(self.p1.uuid), 'q': 3, 'p': 1400}]}).json()
        self.assertTrue(d['ok'], d)
        self.assertEqual(self._qty(), (0, 10))
        last = PosEvent.objects.filter(entity='sale').order_by('-seq').first()
        self.assertEqual((last.op, last.payload['buyer'], last.payload['total'], last.payload['date'],
                          last.payload['receipt_no']), ('update', 'أحمد', 4200.0, '2026-12-15 10:30', 'AP-1'))
        # زيادة أكبر من المخزون تُرفض
        d = self._post('/pos/api/sale/edit/', {'uuid': uuid, 'items': [{'u': str(self.p1.uuid), 'q': 4, 'p': 1}]}).json()
        self.assertFalse(d['ok'])
        # بيع ← عرض سعر يرجع كل الكميات، والعكس يخصمها
        self._post('/pos/api/sale/edit/', {'uuid': uuid, 'quote': True, 'items': [{'u': str(self.p1.uuid), 'q': 3, 'p': 1400}]})
        self.assertEqual(self._qty(), (3, 10))
        self._post('/pos/api/sale/edit/', {'uuid': uuid, 'quote': False, 'items': [{'u': str(self.p1.uuid), 'q': 1, 'p': 1400}]})
        self.assertEqual(self._qty(), (2, 10))

    def test_void_returns_stock_and_hides_receipt(self):
        uuid = self._sell()
        self.assertTrue(self._post('/pos/api/sale/void/', {'uuid': uuid}).json()['ok'])
        self.assertEqual(self._qty(), (3, 10))
        self.assertEqual(self.client.get(f'/pos/receipt/{uuid}/').status_code, 404)
        self.assertFalse(self._post('/pos/api/sale/void/', {'uuid': uuid}).json()['ok'])

    def test_public_receipt_link_hides_staff_details(self):
        uuid = self._sell()
        self.client.logout()
        page = self.client.get(f'/r/{uuid}/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'AP-1')
        self.assertNotContains(page, '07701234567')
        self.assertNotContains(page, 'voidSale')
        self.assertEqual(page['X-Robots-Tag'], 'noindex, nofollow')
        import uuid as u
        self.assertEqual(self.client.get(f'/r/{u.uuid4()}/').status_code, 404)

    def test_pos_page_has_multi_cart_controls(self):
        page = self.client.get('/pos/')
        self.assertContains(page, 'id="carts"')
        self.assertContains(page, 'id="quote"')
        self.assertContains(page, 'undo()')


class AdminPushRoutingTests(TestCase):
    """كل جهاز مُفعَّل يستلم الطلبات والرسائل حسب صلاحية صاحبه، مع وسم يدمج المكرر."""

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import PushSubscription
        self.boss = User.objects.create_superuser('07815453320', 'b@x.com', 'pw-12345678')
        self.clerk = User.objects.create_user('clerk', password='pw-12345678', is_staff=True)
        apple = 'https://web.push.apple.com/'
        self.s_boss_orders = PushSubscription.objects.create(endpoint=apple + 'a', p256dh='k', auth='a', label='07815453320')
        self.s_boss_support = PushSubscription.objects.create(endpoint=apple + 'b', p256dh='k', auth='a',
                                                              label=f'itcenter-support:{self.boss.pk}')
        self.s_clerk = PushSubscription.objects.create(endpoint=apple + 'c', p256dh='k', auth='a', label='clerk')

    def _send(self, **kw):
        from unittest import mock
        from . import views
        sent = []
        fake_vapid = mock.MagicMock()
        with override_settings(VAPID_PRIVATE_PEM='x'), \
                mock.patch('py_vapid.Vapid.from_pem', return_value=fake_vapid), \
                mock.patch('pywebpush.webpush', side_effect=lambda **a: sent.append(
                    (a['subscription_info']['endpoint'][-1], json.loads(a['data'])))):
            views.send_admin_push('t', 'b', **kw)
        return sent

    def test_orders_reach_every_staff_device(self):
        sent = self._send(tag='order-5')
        self.assertEqual(sorted(e for e, _ in sent), ['a', 'b', 'c'])
        self.assertEqual(sent[0][1]['tag'], 'order-5')

    def test_chat_reaches_only_devices_of_users_with_inbox_permission(self):
        sent = self._send(support_only=True, tag='chat-1')
        self.assertEqual(sorted(e for e, _ in sent), ['a', 'b'])

    @override_settings(PILOT_CHAT_ENABLED=True, PILOT_CHAT_WEB_PUSH=True)
    def test_new_conversation_notifies_even_when_the_bot_answers(self):
        from unittest import mock
        from . import pilot_chat
        from .models import ChatThread
        thread = ChatThread.objects.create(name='سارة')
        calls = []
        with mock.patch.object(pilot_chat, '_notify_message', side_effect=lambda *a: calls.append(a)), \
                mock.patch.object(pilot_chat, '_signal'):
            with self.captureOnCommitCallbacks(execute=True):
                pilot_chat.record_message(thread.pk, 'السلام عليكم')
            with self.captureOnCommitCallbacks(execute=True):
                pilot_chat.record_message(thread.pk, 'عندكم اردوينو؟')
        self.assertEqual(len(calls), 1)          # المحادثة الجديدة مرة واحدة فقط
        self.assertIn('سارة', calls[0][1])


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage', SHOW_OTP=False)
class OtpSendTests(TestCase):
    """مزوّد الرسائل البطيء والضغط المزدوج: صفحة إدخال الرمز تفتح ولا تعلق على صفحة الرقم."""

    def test_double_submit_opens_code_page_without_second_sms(self):
        from unittest import mock
        from .models import PhoneOTP
        with mock.patch('store.views._send_otp_sms', return_value=(True, '')) as send:
            r1 = self.client.post('/account/?next=/iot/app/', {'phone': '07701234567'})
            self.assertRedirects(r1, '/checkout/otp/', fetch_redirect_response=False)
            other = Client()                                  # الضغطة الثانية (جلسة لم تُحفظ بعد)
            r2 = other.post('/account/?next=/iot/app/', {'phone': '07701234567'})
            self.assertRedirects(r2, '/checkout/otp/', fetch_redirect_response=False)
            self.assertEqual(send.call_count, 1)               # رسالة واحدة فقط
        self.assertEqual(PhoneOTP.objects.filter(is_used=False).count(), 1)
        code = PhoneOTP.objects.get(is_used=False).code
        r3 = other.post('/checkout/otp/', {'code': code})
        self.assertRedirects(r3, '/iot/app/', fetch_redirect_response=False)

    def test_slow_provider_still_opens_code_page(self):
        import threading
        from unittest import mock
        from . import views
        from .models import PhoneOTP
        release = threading.Event()

        def slow(phone, code):
            release.wait(5)
            return (True, '')
        with mock.patch.object(views, 'OTP_SEND_WAIT', 0.2), mock.patch('store.views._send_otp_sms', side_effect=slow):
            r = self.client.post('/account/', {'phone': '07701234568'})
            self.assertRedirects(r, '/checkout/otp/', fetch_redirect_response=False)
            release.set()
        self.assertTrue(PhoneOTP.objects.filter(phone='9647701234568', is_used=False).exists())

    def test_failed_send_shows_error(self):
        from unittest import mock
        with mock.patch('store.views._send_otp_sms', return_value=(False, 'otpiq 500')):
            r = self.client.post('/account/', {'phone': '07701234569'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'تعذر إرسال رمز التحقق')
        self.assertContains(r, 'جارٍ إرسال الرمز')                # زر يتعطّل بعد أول ضغطة


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class AiVisibilityTests(TestCase):
    """منع أدوات المنافسين فقط، ودعم الظهور في محركات البحث ومساعدات الذكاء الاصطناعي."""

    def setUp(self):
        from .models import SiteSettings
        site = SiteSettings.load()
        site.phone, site.phone2, site.address = '07815453320', '07807468016', 'نجف-شارع الجنسية'
        site.save()
        self.product = Product.objects.create(name='ESP32 Dev Board', sell_price=11000, quantity=5, reviewed=True)

    def test_robots_blocks_only_competitor_tools(self):
        text = self.client.get('/robots.txt').content.decode()
        self.assertIn('User-agent: AhrefsBot', text)
        self.assertIn('User-agent: SemrushBot', text)
        for friendly in ('GPTBot', 'ClaudeBot', 'PerplexityBot', 'Googlebot', 'bingbot', 'OAI-SearchBot'):
            self.assertNotIn(friendly, text)
        self.assertIn('/llms.txt', text)
        self.assertIn('Sitemap: https://', text)

    def test_llms_txt_describes_store_without_prices(self):
        r = self.client.get('/llms.txt')
        self.assertEqual(r['Content-Type'], 'text/markdown; charset=utf-8')
        text = r.content.decode()
        self.assertIn('07815453320', text)
        self.assertIn(f'/product/{self.product.pk}/', text)
        self.assertIn('/iot/llms.txt', text)
        self.assertNotIn('11,000', text)
        self.assertNotIn('11000', text)

    def test_structured_data_is_valid_json(self):
        import re as _re
        for url in ('/', self.product.get_absolute_url()):
            html = self.client.get(url).content.decode()
            blocks = _re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, _re.S)
            self.assertTrue(blocks)
            for block in blocks:
                data = json.loads(block)
                if data.get('@type') == 'Store':
                    self.assertEqual(data['address']['addressCountry'], 'IQ')
                    self.assertEqual(len(data['contactPoint']), 2)
                if data.get('@type') == 'Product':
                    self.assertEqual(data['offers']['priceCurrency'], 'IQD')

    def test_sitemap_includes_courses_and_iot(self):
        from .models import Course
        Course.objects.create(title='دورة أردوينو')
        text = self.client.get('/sitemap.xml').content.decode()
        self.assertIn('/courses/', text)
        self.assertIn('/iot/', text)
        self.assertIn('/graduation-projects/', text)

    def test_indexnow_key_and_submit(self):
        from unittest import mock
        from django.core.management import call_command
        key = 'a' * 32
        self.assertEqual(self.client.get(f'/{key}.txt').status_code, 404)        # معطّل بلا مفتاح
        with override_settings(INDEXNOW_KEY=key):
            r = self.client.get(f'/{key}.txt')
            self.assertEqual((r.status_code, r.content.decode()), (200, key))
            self.assertEqual(self.client.get(f'/{"b" * 32}.txt').status_code, 404)
            with mock.patch('requests.post') as post:
                post.return_value.status_code = 200
                out = io.StringIO()
                call_command('indexnow_ping', '--all', stdout=out)
                body = post.call_args.kwargs['json']
                self.assertEqual(body['host'], 'itcenterstore.com')
                self.assertIn(f'https://itcenterstore.com/product/{self.product.pk}/', body['urlList'])
                self.assertTrue(all(u.startswith('https://itcenterstore.com/') for u in body['urlList']))


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class PartsAssistantTests(TestCase):
    """مساعد القطع في الإدارة: سؤال/وصف ← اقتراحات، وقائمة مواد ← متوفر/غير متوفر مسعّرة مع بدائل."""

    def setUp(self):
        from django.contrib.auth.models import User
        from django.utils import timezone
        self.boss = User.objects.create_superuser('pa-boss', 'pa@x.com', 'pw-12345678')
        self.client.force_login(self.boss)

        def mk(name, qty, price, sku='', reviewed=True, **kw):
            return Product.objects.create(name=name, sku=sku, quantity=qty, sell_price=price, reviewed=reviewed, **kw)
        self.uno = mk('arduino uno اردوينو اونو', 20, 11750, '1')
        self.case = mk('Transparent Acrylic Case for Arduino Uno R3 | علبة أكريليك شفّافة لأردوينو Uno R3', 5, 2000, '185')
        self.dht11 = mk('DHT11 Temperature & Humidity Sensor | حساس حرارة ورطوبة DHT11', 30, 3500, '16')
        self.r220 = mk('1/4W Carbon Film Resistor 220R | مقاومة كربونية 1/4 واط — 220 أوم', 5000, 100, '394')
        self.r10k = mk('1/4W Carbon Film Resistor 10K | مقاومة كربونية 1/4 واط — 10 كيلو أوم', 5000, 100, '390')
        self.relay = mk('2-Channel 5V Relay Module | مديول ريلي قناتين 5V', 10, 3000, '355')
        self.led = mk('LED 5mm Red | ليد 5مم احمر', 6, 200, '64')
        self.nano_out = mk('Arduino nano CH340 اردوينو نانو', 0, 7500, '3')
        self.nano_ft = mk('Arduino Nano FT232', 9, 10000, '3')
        self.cap = mk('متسعة 104', 100, 0, '504', reviewed=False)
        self.gone = mk('HC-05 Bluetooth Module', 4, 8500, '158', deleted_at=timezone.now())

    def test_parse_line_quantities(self):
        from .parts_assistant import parse_line
        self.assertEqual(parse_line('2 x Arduino Uno'), ('Arduino Uno', 2))
        self.assertEqual(parse_line('Arduino Uno R3 x1'), ('Arduino Uno R3', 1))
        self.assertEqual(parse_line('HC-SR04 Ultrasonic sensor - 2'), ('HC-SR04 Ultrasonic sensor', 2))
        self.assertEqual(parse_line('3. SG90 Servo Motor ×2'), ('SG90 Servo Motor', 2))
        self.assertEqual(parse_line('١٠ ليد احمر'), ('ليد احمر', 10))
        self.assertEqual(parse_line('حساس DHT11 عدد 3'), ('حساس DHT11', 3))
        self.assertEqual(parse_line('5\tاردوينو نانو\t2'), ('اردوينو نانو', 2))
        # رقم القيمة ليس عدداً
        self.assertEqual(parse_line('220 ohm resistor'), ('220 ohm resistor', 1))
        self.assertEqual(parse_line('Breadboard 830 points'), ('Breadboard 830 points', 1))

    def test_material_list_statuses_prices_and_alternatives(self):
        from .parts_assistant import match_list
        text = ('ت\tالمادة\tالعدد\n'
                'Arduino Uno R3 x1\nDHT22 sensor\nResistor 220Ω x10\nLED red 5mm - 10\n'
                'اردوينو نانو 2 قطعة\nCapacitor 100nF\nHC-05 bluetooth\nRaspberry Pi 4 Model B')
        res = match_list(text)
        self.assertEqual(res['skipped'], 1)            # سطر العناوين
        rows = {r['name']: r for r in res['lines']}
        uno = rows['Arduino Uno R3']
        self.assertEqual((uno['status'], uno['match']['id']), ('ok', self.uno.pk))   # البورد لا علبته
        dht = rows['DHT22 sensor']
        self.assertEqual(dht['status'], 'missing')
        self.assertEqual(dht['alternatives'][0]['id'], self.dht11.pk)                 # نفس العائلة
        r = rows['Resistor 220Ω']
        self.assertEqual((r['qty'], r['match']['id']), (10, self.r220.pk))          # 220 لا 10K
        led = rows['LED red 5mm']
        self.assertEqual((led['status'], led['qty'], led['match']['stock']), ('partial', 10, 6))
        nano = rows['اردوينو نانو']
        self.assertEqual(nano['qty'], 2)
        self.assertEqual(nano['match']['id'], self.nano_ft.pk)   # المتوفرة تتقدّم على النافدة عند التساوي
        cap = rows['Capacitor 100nF']
        self.assertEqual(cap['match']['id'], self.cap.pk)         # 100nF = 104
        self.assertTrue(cap['match']['hidden'])
        self.assertEqual(rows['HC-05 bluetooth']['status'], 'missing')   # المحذوف لا يظهر
        self.assertEqual(rows['Raspberry Pi 4 Model B']['status'], 'missing')

    def test_out_of_stock_match_offers_in_stock_alternative(self):
        from .parts_assistant import match_list
        res = match_list('Arduino nano CH340\nLED 5mm')
        nano = res['lines'][0]
        self.assertEqual((nano['status'], nano['match']['id']), ('out', self.nano_out.pk))
        self.assertIn(self.nano_ft.pk, [a['id'] for a in nano['alternatives']])

    def test_questions_by_name_description_and_sku(self):
        from .parts_assistant import answer
        self.assertEqual(answer('قطعة تشغل جهاز 220 من الاردوينو')['items'][0]['id'], self.relay.pk)
        self.assertEqual(answer('حساس حرارة ورطوبة')['items'][0]['id'], self.dht11.pk)
        self.assertEqual(answer('مقاومة 10 كيلو')['items'][0]['id'], self.r10k.pk)
        res = answer('عندكم DHT22؟')
        self.assertIn('DHT22', res['note'])
        self.assertEqual(res['items'][0]['id'], self.dht11.pk)
        self.assertEqual([i['id'] for i in answer('394')['items']], [self.r220.pk])

    def test_page_api_and_permissions(self):
        from django.contrib.auth.models import User
        page = reverse('parts_assistant')
        api = reverse('parts_assistant_api')
        r = self.client.get(page)
        self.assertContains(r, 'مساعد القطع')
        self.assertContains(self.client.get(reverse('admin:index')), page)
        r = self.client.post(api, data=json.dumps({'text': 'Arduino Uno\nDHT11', 'mode': 'auto'}),
                             content_type='application/json')
        self.assertEqual(r.json()['type'], 'list')
        r = self.client.post(api, data=json.dumps({'text': 'Arduino Uno', 'mode': 'auto'}),
                             content_type='application/json')
        self.assertEqual(r.json()['type'], 'search')
        self.assertEqual(self.client.post(api, data='{}', content_type='application/json').status_code, 400)
        # موظف بلا صلاحية المنتجات، وزائر
        clerk = User.objects.create_user('pa-clerk', password='pw-12345678', is_staff=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(page).status_code, 403)
        self.assertEqual(self.client.post(api, data=json.dumps({'text': 'x'}), content_type='application/json').status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(page).status_code, 302)

    def test_channel_count_is_part_of_the_model(self):
        from .parts_assistant import answer, match_list
        one = Product.objects.create(name='1-Channel 5V Relay Module', sku='362', quantity=8, sell_price=2000, reviewed=True)
        self.assertEqual(answer('relay module 1 channel')['items'][0]['id'], one.pk)
        line = match_list('4 channel relay\nRelay 2 channel')['lines']
        self.assertEqual(line[0]['status'], 'missing')            # لا نبيع 4 قنوات على أنها قناتين
        self.assertEqual(line[1]['match']['id'], self.relay.pk)


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')
class AssistantSaleHarmonyTests(TestCase):
    """المساعد الطافي ↔ البيع المباشر: علامة التأكيد بالبطاقات، الإضافة للسلة، رابط القائمة، ونسخ معلومات الطلب."""

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import MobilePosProfile, StockCheck, StockCheckLink
        self.boss = User.objects.create_superuser('h-boss', 'h@x.com', 'pw-12345678')
        MobilePosProfile.objects.create(user=self.boss, pos_username='انور', receipt_prefix='AP')
        self.client.force_login(self.boss)
        self.link = StockCheckLink.objects.create(name='مهند')
        mk = lambda name, sku: Product.objects.create(name=name, sku=sku, quantity=5, sell_price=3000, reviewed=True)
        self.ok = mk('DHT11 Temperature & Humidity Sensor | حساس حرارة ورطوبة DHT11', '16')
        self.grey = mk('DHT22 Temperature & Humidity Sensor | حساس حرارة ورطوبة DHT22', '16')
        self.undone = mk('HC-SR04 Ultrasonic Sensor | حساس مسافة الترا سونك HC-SR04', '14')
        self.never = mk('SG90 Micro Servo | ماطور سيرفو صغير SG90', '383')
        chk = lambda p, a, **kw: StockCheck.objects.create(link=self.link, product=p, action=a, **kw)
        chk(self.ok, 'grey'); chk(self.ok, 'ok')                 # الأحدث هو المهم
        chk(self.grey, 'ok'); chk(self.grey, 'grey')             # أُعيد للتأكيد بالمحل ← غير مؤكَّد
        chk(self.undone, 'ok', undone=True)

    def test_card_verified_ids(self):
        from .stock_check import card_verified_ids
        self.assertEqual(card_verified_ids(), {self.ok.pk})

    def test_pos_products_carry_check_mark_and_edit_id(self):
        rows = {p['u']: p for p in self.client.get('/pos/api/products/').json()['products']}
        self.assertEqual(rows[str(self.ok.uuid)]['v'], 1)
        self.assertEqual(rows[str(self.grey.uuid)]['v'], 0)
        self.assertEqual(rows[str(self.never.uuid)]['v'], 0)
        self.assertEqual(rows[str(self.ok.uuid)]['id'], self.ok.pk)

    def test_assistant_items_have_uuid_for_the_sale_cart(self):
        r = self.client.post(reverse('parts_assistant_api'), data=json.dumps({'text': 'DHT11'}),
                             content_type='application/json').json()
        top = r['items'][0]
        self.assertEqual(top['uuid'], str(self.ok.uuid))
        self.assertTrue(top['checked'])
        self.assertEqual(top['full'], self.ok.name)

    def test_floating_widget_on_admin_and_pos_pages(self):
        r = self.client.get(reverse('admin:index'))
        self.assertContains(r, 'panel/assistant.js')
        self.assertContains(r, 'data-pos="1"')
        self.assertContains(r, 'data-ctx="admin"')
        r = self.client.get('/pos/')
        self.assertContains(r, 'data-ctx="pos"')
        self.assertContains(r, 'pawAddToSale')
        # الصفحة الكاملة: بلا زر طافي، لكن بأزرار «أضف للبيع»
        r = self.client.get(reverse('parts_assistant'))
        self.assertNotContains(r, 'data-ctx="admin"')
        self.assertContains(r, 'data-nofab="1"')

    def test_phone_sale_link_in_sales_group_only_with_profile(self):
        from django.contrib.auth.models import User
        r = self.client.get(reverse('admin:index'))
        groups = {g['name']: [m['object_name'] for m in g['models']] for g in r.context['available_apps']}
        self.assertEqual(groups['المبيعات والزبائن'][0], 'MobilePos')
        self.assertContains(r, 'href="/pos/"')
        clerk = User.objects.create_user('h-clerk', password='pw-12345678', is_staff=True)
        self.client.force_login(clerk)
        r = self.client.get(reverse('admin:index'))
        names = [m['object_name'] for g in r.context['available_apps'] for m in g['models']]
        self.assertNotIn('MobilePos', names)
        self.assertNotContains(r, 'panel/assistant.js')      # بلا صلاحية المنتجات لا مساعد

    def test_order_page_copy_buttons(self):
        from .models import Order
        o = Order.objects.create(full_name='علي حسن', phone='+9647801234567', province='النجف', district='الكوفة',
                                 address='حي ميسان شارع 20', landmark='قرب جامع الكوفة', total=45000)
        r = self.client.get(reverse('admin:store_order_change', args=[o.pk]))
        html = unescape(r.content.decode())
        self.assertIn('data-pn-copy="07801234567"', html)
        self.assertIn('data-pn-copy="قرب جامع الكوفة"', html)
        self.assertIn('data-pn-copy="النجف — الكوفة — حي ميسان شارع 20"', html)
        self.assertIn('أقرب نقطة دالة: قرب جامع الكوفة\nالمبلغ: 45,000 د.ع', html)
        r = self.client.get(reverse('admin:store_order_changelist'))
        self.assertIn('الاسم: علي حسن', unescape(r.content.decode()))


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage',
                   PILOT_CHAT_ENABLED=True, PILOT_CHAT_WEB_PUSH=False, PILOT_SEARCH_ENABLED=False)
class UnifiedBrainTests(TestCase):
    """العقل الموحّد: نفس الفهم لبوت الزبائن ومساعد الإدارة، ويتعلّم من الموظف والزبائن."""

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import MobilePosProfile, SiteSettings
        from . import brain
        brain.forget_cache()
        self.boss = User.objects.create_superuser('br-boss', 'br@x.com', 'pw-12345678')
        MobilePosProfile.objects.create(user=self.boss, pos_username='انور', receipt_prefix='AP')
        mk = lambda name, sku='', qty=5, price=3000, reviewed=True: Product.objects.create(
            name=name, sku=sku, quantity=qty, sell_price=price, reviewed=reviewed)
        self.fg = mk('DDS Function Signal Generator Module (up to 8MHz) | مديول مولد اشارة وظيفي DDS', '94')
        self.osc = mk('DSO138 2.4" TFT Digital Oscilloscope DIY Kit | طقم اوسلوسكوب رقمي DSO138', '560')
        self.buck2 = mk('Mini360 DC-DC 2A Step-Down Buck Converter | خافض جهد صغير Mini360 2A', '300')
        self.buck5 = mk('XL4015 DC-DC 5A 75W Adjustable Step-Down Module | خافض جهد XL4015 5A', '299')
        self.boost = mk('MT3608 DC-DC Step-Up Boost Converter (Max 28V 2A) | رافع جهد MT3608', '285')
        self.mlx = mk('MLX90614 Infrared Temperature Sensor | حساس حرارة بالأشعة تحت الحمراء MLX90614', '62')
        self.dht = mk('DHT11 Temperature & Humidity Sensor | حساس حرارة ورطوبة DHT11', '16')
        self.jumper = mk('Male-to-Female Jumper Wires | اسلاك جمبر ذكر-انثى', '7')
        self.hidden = mk('Soldering Iron 60W | كاوية لحيم', '900', reviewed=False)
        self.pi5 = mk('Raspberry Pi 5 — 8GB RAM | راسبيري باي 5 — رام 8 غيغابايت', '548', qty=0)
        conf = SiteSettings.load()
        conf.work_hours, conf.delivery_time = 'مساءً من 6 إلى 10', 'عادةً يوصل الطلب ثاني يوم'
        conf.save()

    def _ask(self, text, page='/'):
        return self.client.post('/chat/send/', data=json.dumps({'text': text, 'page': page}),
                                content_type='application/json', HTTP_HOST='localhost').json()['messages'][-1]['text']

    def test_same_understanding_for_customer_and_admin(self):
        from . import brain
        for q, want in (('اريد فكشن جنريتر', self.fg), ('اوسلسكوب', self.osc),
                        ('حساس حرارة لا تلامسي', self.mlx), ('اسلاك توصيل ذكر انثى', self.jumper)):
            self.assertEqual(brain.find(q, 'public')[0].pk, want.pk, q)
            self.assertEqual(brain.find(q, 'admin')[0].pk, want.pk, q)
        # المخفي عن الموقع: للموظف فقط
        self.assertEqual(brain.find('كاويه لحام', 'admin')[0].pk, self.hidden.pk)
        self.assertNotIn(self.hidden.pk, [e.pk for e in brain.find('كاويه لحام', 'public')])

    def test_current_rating_and_two_parts_in_one_request(self):
        from . import brain
        self.assertEqual(brain.find('خافض فولتية اكثر من 3 امبير', 'public')[0].pk, self.buck5.pk)
        found = brain.search('رافع فولتية وخافض بنفس الوقت', 'public')
        ids = [s.entry.pk for s in found.matches[:3]]
        self.assertTrue(found.split)
        self.assertIn(self.boost.pk, ids)
        self.assertTrue({self.buck2.pk, self.buck5.pk} & set(ids))

    def test_chat_follow_up_faq_and_pinned_greeting(self):
        self._ask('اريد خافض فولتية')
        self.assertIn('XL4015', self._ask('اريده تيار اكثر من 3 امبير'))        # تكملة للسؤال السابق
        self.assertIn('ثاني يوم', self._ask('شوكت يوصل الطلب الرجاء غدا'))
        self.assertIn('6 إلى 10', self._ask('اوقات الدوام'))
        self.assertIn('اسلاك جمبر', self._ask('اسلاك توصيل ذكر انثى'))            # قطعة لا سؤال عن التوصيل
        self.assertIn('لأي محافظة', self._ask('كم أجور التوصيل؟'))
        reply = self._ask('📌 استفسار عن: ' + self.pi5.name + '\nسلام', page=f'/product/{self.pi5.pk}/')
        self.assertIn('راسبيري باي 5', reply)
        self.assertIn('هلا', reply)
        reply = self._ask('اريد زنر دايود')
        self.assertIn('ما لگيت', reply)

    def test_staff_choice_and_taught_word_reach_the_customer_bot(self):
        from . import brain
        from .models import BotLesson
        self.client.force_login(self.boss)
        learn = reverse('parts_assistant_learn')
        self.assertEqual(brain.find('حساس حرارة', 'public')[0].pk, self.dht.pk)
        r = self.client.post(learn, data=json.dumps({'q': 'حساس حرارة', 'id': self.mlx.pk}), content_type='application/json')
        self.assertTrue(r.json()['ok'])
        self.assertEqual(brain.find('عندكم حساس حرارة؟', 'public')[0].pk, self.mlx.pk)   # نفس السؤال بصيغة ثانية
        self.assertEqual(BotLesson.objects.get().source, 'staff')
        # كلمة جديدة يعلّمها الموظف
        self.assertEqual(brain.find('بلبلة', 'public'), [])
        r = self.client.post(reverse('parts_assistant_teach'), data=json.dumps({'word': 'بلبلة', 'meaning': 'oscilloscope'}),
                             content_type='application/json')
        self.assertEqual(r.json()['words'][0]['word'], 'بلبلة')
        self.assertEqual(brain.find('عندكم بلبلة', 'public')[0].pk, self.osc.pk)
        self.client.logout()
        self.assertIn('اوسلوسكوب', self._ask('اريد بلبلة'))
        # بلا صلاحية
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_user('br-clerk', password='pw-12345678', is_staff=True))
        self.assertEqual(self.client.post(learn, data='{"q":"x","id":1}', content_type='application/json').status_code, 403)

    def test_customer_picks_are_counted(self):
        from .models import BotLesson
        self._ask('الفرق بين رافع و خافض')
        self._ask('1')
        lesson = BotLesson.objects.get()
        self.assertEqual((lesson.source, lesson.hits), ('customer', 1))

    def test_prepare_button_and_pos_opens_cart(self):
        self.client.force_login(self.boss)
        r = self.client.get(reverse('parts_assistant'))
        self.assertContains(r, 'data-act="prep"')
        self.assertContains(r, 'pa-teach-form')
        r = self.client.get('/pos/')
        self.assertContains(r, 'window.pawPrepareSale')
        self.assertContains(r, "OPEN === 'cart'")
        r = self.client.get(reverse('admin:index'))
        self.assertContains(r, 'data-learn="' + reverse('parts_assistant_learn') + '"')


@override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage',
                   PILOT_CHAT_ENABLED=True, PILOT_CHAT_WEB_PUSH=False, PILOT_SEARCH_ENABLED=False)
class StudentListAndLocalLLMTests(TestCase):
    """رسالة زبون منسوخة كما هي (تحية + مقدمة + قائمة مرقّمة + «مع التوصيل») والنموذج اللغوي الاحتياطي."""

    MESSAGE = ('السلام عليكم،\n'
               'إحنا طلاب مرحلة أولى من قسم هندسة تقنيات الحاسوب، وهذا أول مشروع عدنا (نظام تسجيل الحضور الذكي بالبطاقات RFID).\n'
               'محتاجين تجهيز هاي القطع كاملة مع التوصيل داخل النجف:\n'
               '1. Arduino Uno (مع الكيبل)\n'
               '2. قارئ بطاقات RFID-RC522 (ملحوم جاهز + 5 بطاقات)\n'
               '3. شاشة LCD 16x2 مع قطعة I2C (ملحومة جاهزة)\n'
               '4. Buzzer للتنبيه\n'
               '5. شي نحط بيه البطاريات\n'
               'وشكراً')

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import SiteSettings
        from . import brain
        brain.forget_cache()
        self.boss = User.objects.create_superuser('st-boss', 'st@x.com', 'pw-12345678')
        mk = lambda name, sku='', qty=5, price=3000, reviewed=True: Product.objects.create(
            name=name, sku=sku, quantity=qty, sell_price=price, reviewed=reviewed)
        self.uno = mk('Arduino Uno R3 | اردوينو اونو', '1', price=11750)
        self.rfid = mk('13.56MHz MFRC-522 RFID Reader Kit | قارئ بطاقات RFID-RC522', '165', price=5500)
        self.lcd = mk('LCD 16x2 Blue with I2C | شاشة LCD 16x2 مع I2C', '19', price=3250)
        self.buzzer = mk('Active Buzzer 5V | بزر صوتي', '40', price=500)
        self.holder = mk('18650 Battery Holder 2 Slots | حاضنة بطاريات 18650', '77', price=1000)
        self.ship = mk('اجور توصيل', '10000', qty=997, price=6000, reviewed=False)
        conf = SiteSettings.load()
        conf.delivery_fee, conf.delivery_fees_by_province = 6000, 'النجف=4000'
        conf.save()

    def test_greeting_intro_and_delivery_are_not_parts(self):
        from . import parts_assistant as pa
        res = pa.match_list(self.MESSAGE)
        names = [l['name'] for l in res['lines']]
        self.assertEqual(len(res['context']), 4, res['context'])            # التحية والمقدمة والطلب والشكر
        self.assertFalse(any('السلام' in n or 'طلاب' in n or 'شكر' in n for n in names), names)
        by_name = {l['name']: l for l in res['lines']}
        self.assertEqual(by_name['Arduino Uno (مع الكيبل)']['match']['id'], self.uno.pk)
        self.assertEqual(res['lines'][1]['match']['id'], self.rfid.pk)
        self.assertEqual(res['delivery'], {'province': 'النجف', 'fee': 4000})
        ship = res['lines'][-1]
        self.assertEqual((ship['extra'], ship['match']['id'], ship['match']['price']), ('delivery', self.ship.pk, 4000))
        self.assertNotIn('rethink', res)                                     # النموذج غير مفعّل بالاختبار

    def test_unstructured_lines_still_work(self):
        from . import parts_assistant as pa
        self.assertEqual(pa._line_role('اريد اردوينو اونو', False), 'item')
        self.assertEqual(pa._line_role('حساس حرارة ورطوبة DHT11 مع مقاومة سحب 10 كيلو', False), 'item')
        self.assertEqual(pa._line_role('التوصيل داخل النجف', False), 'context')
        self.assertEqual(pa._line_role('شكد المجموع الكلي؟', False), 'context')
        self.assertEqual(pa._line_role('السلام عليكم ورحمة الله وبركاته', False), 'greeting')

    def test_llm_grammar_and_parse(self):
        from . import llm
        g = llm._grammar(2)
        self.assertIn('root ::= "1: " body "\\n" "2: " body "\\n"', g)
        self.assertEqual(llm._parse('1: Battery Holder | battery box\n2: -\n', 2), [['battery holder', 'battery box'], []])

    def test_think_finds_missing_lines_with_local_model(self):
        from unittest import mock
        from . import llm
        from . import parts_assistant as pa
        res = pa.match_list(self.MESSAGE)
        missing = [l for l in res['lines'] if l['status'] == 'missing']
        self.assertTrue(missing, res['lines'])
        with mock.patch.object(llm, 'available', return_value=True), \
                mock.patch.object(llm, 'ask', return_value=[['battery holder']] * len(missing)) as ask:
            self.assertIn('rethink', pa.match_list(self.MESSAGE))
            lines = pa.think_lines([{'raw': l['raw'], 'name': l['name'], 'qty': l['qty']} for l in missing])
            self.assertEqual(lines[-1]['match']['id'], self.holder.pk)
            self.assertEqual(lines[-1]['ai'], 'battery holder')
            # محفوظ: نفس السطر مرة ثانية لا يسأل النموذج
            calls = ask.call_count
            pa.think_lines([{'raw': missing[-1]['raw'], 'name': missing[-1]['name'], 'qty': 1}])
            self.assertEqual(ask.call_count, calls)
        from .models import BotThought
        self.assertTrue(BotThought.objects.filter(parts__contains='battery holder').exists())

    def test_several_parts_in_one_line_are_split(self):
        from . import parts_assistant as pa
        mk = lambda name, sku, price=500: Product.objects.create(name=name, sku=sku, quantity=20, sell_price=price, reviewed=True)
        bb = mk('830 Points Breadboard | بريد بورد 830 نقطة', '60', 3500)
        mm = mk('Male-to-Male Jumper Wires 40pcs | اسلاك جمبر ذكر-ذكر', '8', 2500)
        mf = mk('Male-to-Female Jumper Wires 40pcs | اسلاك جمبر ذكر-انثى', '9', 2500)
        green = mk('LED 5mm Green | ليد 5مم اخضر', '52', 100)
        red = mk('LED 5mm Red | ليد 5مم احمر', '51', 100)
        res220 = mk('Resistor 220 Ohm 1/4W | مقاومة 220 اوم', '70', 50)
        dht = mk('DHT11 Temperature & Humidity Sensor | حساس حرارة ورطوبة DHT11', '16', 3500)
        text = ('1. لوحة تجارب Breadboard + أسلاك توصيل Jumper Wires (ربطة Male-Male وربطة Male-Female)\n'
                '2. جرس Buzzer + ضوء LED أخضر وأحمر + مقاومتين 220 أوم\n'
                '3. حساس حرارة ورطوبة\n'
                '4. قارئ بطاقات RFID-RC522 (ملحوم جاهز + 5 بطاقات)')
        res = pa.match_list(text)
        got = [(l['match'] or {}).get('id') for l in res['lines']]
        self.assertEqual(got, [bb.pk, mm.pk, mf.pk, self.buzzer.pk, green.pk, red.pk, res220.pk, dht.pk, self.rfid.pk],
                         [(l['name'], (l['match'] or {}).get('name')) for l in res['lines']])
        self.assertEqual(res['lines'][6]['qty'], 2)                          # «مقاومتين» ← 2
        self.assertEqual(res['lines'][0]['part_of'], res['lines'][2]['part_of'])
        self.assertNotIn('part_of', res['lines'][7])

    def test_invented_model_code_does_not_win(self):
        from unittest import mock
        from . import brain, llm
        rain = Product.objects.create(name='Rain Drop Sensor Module | حساس مطر', sku='88', quantity=4, sell_price=1500, reviewed=True)
        Product.objects.create(name='DHT11 Temperature & Humidity Sensor | حساس حرارة ورطوبة DHT11', sku='16', quantity=4,
                               sell_price=3500, reviewed=True)
        with mock.patch.object(llm, 'available', return_value=True), \
                mock.patch.object(llm, 'ask', return_value=[['rain sensor dht11']]):
            (phrase, found), = brain.rescue(['شي يحس اذا اكو مطر'], 'public')[0]
        self.assertEqual(found.matches[0].entry.pk, rain.pk)

    def test_admin_think_endpoint_and_query(self):
        from unittest import mock
        from . import llm
        self.client.force_login(self.boss)
        with mock.patch.object(llm, 'available', return_value=True):
            res = self.client.post('/admin/parts-assistant/api/', data=json.dumps({'text': 'شي نحط بيه البطاريات'}),
                                   content_type='application/json').json()
            self.assertTrue(res.get('think'))
            with mock.patch.object(llm, 'ask', return_value=[['battery holder']]):
                res = self.client.post('/admin/parts-assistant/think/', data=json.dumps({'q': 'شي نحط بيه البطاريات'}),
                                       content_type='application/json').json()
        self.assertTrue(res['ok'])
        self.assertEqual(res['items'][0]['id'], self.holder.pk)
        self.assertIn('🤖', res['note'])
        # الموظف العادي بلا صلاحية: ممنوع
        from django.contrib.auth.models import User
        clerk = User.objects.create_user('st-clerk', password='pw-12345678', is_staff=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.post('/admin/parts-assistant/think/', data='{}', content_type='application/json').status_code, 403)

    def test_customer_gets_follow_up_message_from_local_model(self):
        from unittest import mock
        from . import llm, pilot_chat
        from .models import ChatMessage, ChatThread
        ask = lambda text: self.client.post('/chat/send/', data=json.dumps({'text': text, 'page': '/'}),
                                            content_type='application/json', HTTP_HOST='localhost').json()
        scheduled = []
        with mock.patch.object(llm, 'available', return_value=True), \
                mock.patch.object(llm, 'in_background', side_effect=lambda fn, *a: scheduled.append((fn, a))), \
                self.captureOnCommitCallbacks(execute=True):
            reply = ask('شي نحط بيه البطاريات')
        self.assertEqual(len(scheduled), 1, reply)
        fn, args = scheduled[0]
        with mock.patch.object(llm, 'available', return_value=True), mock.patch.object(llm, 'ask', return_value=[['battery holder']]):
            msg = fn(*args)
        self.assertIsNotNone(msg)
        self.assertIn('🤖 فكّرت بطلبك أكثر', msg.text)
        self.assertIn('حاضنة بطاريات', msg.text)
        thread = ChatThread.objects.get(pk=args[0])
        self.assertEqual(thread.customer_unread, 1)
        # الزبون كتب بعدها ← لا نقاطعه برسالة متأخرة
        ChatMessage.objects.create(thread=thread, sender='customer', text='اوكي')
        with mock.patch.object(llm, 'available', return_value=True):
            self.assertIsNone(pilot_chat._llm_followup(args[0], args[1], 'شي نحط بيه البطاريات', []))


class DirectSaleTests(MobilePosTests):
    """البيع المباشر (هاتف أو حاسبة): تفاصيل الوصل، فلاتر الوصولات، الزبائن، وتجهيز طلبات الموقع."""

    def test_page_renamed_and_has_desktop_layout(self):
        html = self.client.get('/pos/').content.decode()
        self.assertIn('البيع المباشر', html)
        self.assertNotIn('بيع المحل', html)
        for marker in ('id="t-orders"', 'class="sheet dock" id="cart"', 'id="rdock"', 'addMore()', 'receiptPdf(this)'):
            self.assertIn(marker, html)
        receipt = self._post('/pos/api/sale/', {'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]}).json()
        page = self.client.get(f"/pos/receipt/{receipt['uuid']}/").content.decode()
        self.assertIn('window.makePdf', page)
        self.assertIn('jspdf', page)

    def test_receipt_print_pages_keep_full_frame(self):
        """الطباعة و PDF من صفحات A5 جاهزة (لا قصّ صورة طويلة): صفحة واحدة بتصغير خفيف أو إطار كامل لكل صفحة."""
        receipt = self._post('/pos/api/sale/', {'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]}).json()
        for url in (f"/pos/receipt/{receipt['uuid']}/", f"/r/{receipt['uuid']}/"):
            page = self.client.get(url).content.decode()
            self.assertIn('id="pages"', page)
            self.assertIn("receiptPages(document.getElementById('receipt')", page)
            self.assertIn("querySelectorAll('#pages .sheet')", page)     # PDF صفحة بصفحة
            self.assertIn('.sheet.c2', page)                               # درجات التصغير لصفحة واحدة
            self.assertIn('#receipt { display:none !important; }', page)   # الطباعة من الصفحات لا من الوصل الطويل
            self.assertNotIn('drawImage(canvas, 0, y', page)               # لا تقطيع صورة الوصل بعد الآن

    def test_receipt_detail_filters_and_customers(self):
        a = self._post('/pos/api/sale/', {'buyer': 'علي', 'phone': '07701112222', 'discount': 50,
                                          'items': [{'u': str(self.p2.uuid), 'q': 2, 'p': 250}]}).json()
        self._post('/pos/api/sale/', {'buyer': 'علي حسن', 'phone': '07701112222', 'quote': True,
                                      'items': [{'u': str(self.p1.uuid), 'q': 1, 'p': 1500}]})
        self._post('/pos/api/sale/', {'buyer': 'قديم', 'phone': '07800000000', 'date': '2026-01-05T10:00',
                                      'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]})
        sale = self.client.get(f"/pos/api/sale/{a['uuid']}/").json()['sale']
        self.assertEqual((sale['total'], sale['discount'], sale['net']), (500, 50, 450))
        self.assertIn('/r/', sale['link'])
        self.assertEqual(sale['wa_phone'], '9647701112222')
        today = self.client.get('/pos/api/sales/?day=today').json()
        self.assertEqual((today['count'], today['sold'], today['sum']), (2, 1, 450))
        self.assertEqual(self.client.get('/pos/api/sales/?day=all').json()['count'], 3)
        self.assertEqual(self.client.get('/pos/api/sales/?day=all&kind=quote').json()['count'], 1)
        people = {c['phone']: c for c in self.client.get('/pos/api/customers/').json()['customers']}
        self.assertEqual(people['07701112222']['count'], 1)                 # عرض السعر لا يُعدّ شراءً
        self.assertEqual(people['07701112222']['name'], 'علي حسن')            # آخر اسم
        self.assertEqual(people['07800000000']['spent'], 250)

    def _order(self, qty=3):
        from .models import Order, OrderItem
        from .pos_sync import record_online_order_moves
        order = Order.objects.create(full_name='زبون الموقع', phone='0770 333 4444', province='النجف',
                                     address='حي السعد', status='pending', subtotal=qty * 250, total=qty * 250 + 4000,
                                     delivery_fee=4000)
        OrderItem.objects.create(order=order, product=self.p2, product_sku='55', product_name='Visible part',
                                 price=250, quantity=qty, line_total=qty * 250)
        record_online_order_moves(order)
        return order

    def test_prepare_website_order_moves_only_the_difference(self):
        order = self._order(3)
        self.p2.refresh_from_db()
        self.assertEqual(self.p2.quantity, 7)                                  # خُصم لحظة الطلب
        orders = self.client.get('/pos/api/orders/').json()['orders']
        self.assertEqual([o['id'] for o in orders], [order.id])
        self.assertEqual(orders[0]['items'][0]['u'], str(self.p2.uuid))
        # الزبون أخذ 2 فقط ← يرجع 1 للمخزن، ولا خصم ثانٍ
        r = self._post('/pos/api/sale/', {'order_uuid': str(order.uuid), 'buyer': 'زبون الموقع',
                                          'items': [{'u': str(self.p2.uuid), 'q': 2, 'p': 250}]}).json()
        self.assertTrue(r['ok'], r)
        self.p2.refresh_from_db()
        self.assertEqual(self.p2.quantity, 8)
        order.refresh_from_db()
        self.assertEqual((order.status, order.pos_receipt_no), ('prepared', r['receipt_no']))
        self.assertEqual(self.client.get('/pos/api/orders/').json()['orders'], [])
        sale = self.client.get(f"/pos/api/sale/{r['uuid']}/").json()['sale']
        self.assertEqual(sale['online'], order.id)
        # مرة ثانية: الطلب جُهّز
        again = self._post('/pos/api/sale/', {'order_uuid': str(order.uuid),
                                              'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 250}]})
        self.assertEqual(again.status_code, 400)

    def test_prepare_order_with_more_than_reserved_checks_stock(self):
        order = self._order(3)                                                 # المتوفر بعد الحجز 7
        r = self._post('/pos/api/sale/', {'order_uuid': str(order.uuid),
                                          'items': [{'u': str(self.p2.uuid), 'q': 11, 'p': 250}]})
        self.assertEqual(r.status_code, 400)                                   # الزيادة 8 > 7
        ok = self._post('/pos/api/sale/', {'order_uuid': str(order.uuid),
                                           'items': [{'u': str(self.p2.uuid), 'q': 10, 'p': 250}]}).json()
        self.assertTrue(ok['ok'])
        self.p2.refresh_from_db()
        self.assertEqual(self.p2.quantity, 0)
        self.assertEqual(self._post('/pos/api/sale/', {'order_uuid': str(order.uuid), 'quote': True,
                                                       'items': [{'u': str(self.p2.uuid), 'q': 1, 'p': 1}]}).status_code, 400)
