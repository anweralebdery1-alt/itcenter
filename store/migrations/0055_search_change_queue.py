from django.db import migrations

FORWARD = """
SET LOCAL lock_timeout = '4s';
CREATE TABLE store_search_change_queue (txid bigint PRIMARY KEY);
CREATE FUNCTION store_mark_search_dirty() RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO store_search_change_queue VALUES (txid_current()) ON CONFLICT DO NOTHING;
    IF FOUND THEN
        PERFORM pg_notify('itcenter_search_dirty', '');
    END IF;
END;
$$;
CREATE FUNCTION store_product_search_changed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE old_visible boolean; new_visible boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.reviewed AND NEW.deleted_at IS NULL THEN PERFORM store_mark_search_dirty(); END IF;
    ELSIF TG_OP = 'DELETE' THEN
        IF OLD.reviewed AND OLD.deleted_at IS NULL THEN PERFORM store_mark_search_dirty(); END IF;
    ELSE
        old_visible := OLD.reviewed AND OLD.deleted_at IS NULL;
        new_visible := NEW.reviewed AND NEW.deleted_at IS NULL;
        IF old_visible IS DISTINCT FROM new_visible OR
           (new_visible AND ROW(OLD.name, OLD.sku, OLD.description, OLD.specifications, OLD.category_id)
                     IS DISTINCT FROM ROW(NEW.name, NEW.sku, NEW.description, NEW.specifications, NEW.category_id)) THEN
            PERFORM store_mark_search_dirty();
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE FUNCTION store_category_search_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.name IS DISTINCT FROM NEW.name AND EXISTS (
        SELECT 1 FROM store_product WHERE category_id=NEW.id AND reviewed AND deleted_at IS NULL
    ) THEN PERFORM store_mark_search_dirty(); END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER itcenter_product_index_invalidation
AFTER INSERT OR DELETE OR UPDATE OF name, sku, description, specifications, category_id, reviewed, deleted_at
ON store_product FOR EACH ROW EXECUTE FUNCTION store_product_search_changed();
CREATE TRIGGER itcenter_category_index_invalidation
AFTER UPDATE OF name ON store_category FOR EACH ROW EXECUTE FUNCTION store_category_search_changed();
"""
REVERSE = """
DROP TRIGGER itcenter_category_index_invalidation ON store_category;
DROP TRIGGER itcenter_product_index_invalidation ON store_product;
DROP FUNCTION store_category_search_changed();
DROP FUNCTION store_product_search_changed();
DROP FUNCTION store_mark_search_dirty();
DROP TABLE store_search_change_queue;
"""

def pg_forward(apps, editor):
    if editor.connection.vendor == 'postgresql':
        editor.execute(FORWARD)

def pg_reverse(apps, editor):
    if editor.connection.vendor == 'postgresql':
        editor.execute(REVERSE)

class Migration(migrations.Migration):
    dependencies = [('store', '0054_pilot_chat_handoff')]
    operations = [migrations.RunPython(pg_forward, pg_reverse)]

