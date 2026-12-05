-- Проверка бизнес-схемы PostgreSQL 18 на целостность и основные ограничения.
-- Запускается через psql после db/01_retail_schema.sql согласно README.md.
-- Тестовые записи создаются внутри транзакции и в конце откатываются.
-- Последовательности PostgreSQL при этом могут увеличить свои значения.

\set ON_ERROR_STOP on
BEGIN;

-- Одна связанная цепочка проверяет возможность представить реальные операции.
DO $$
DECLARE
    v_store INTEGER;
    v_employee INTEGER;
    v_supplier INTEGER;
    v_category INTEGER;
    v_product INTEGER;
    v_delivery BIGINT;
    v_sale BIGINT;
BEGIN
    INSERT INTO retail.stores (name) VALUES ('Тестовый магазин') RETURNING id INTO v_store;
    INSERT INTO retail.employees (store_id, full_name, role_code, active)
        VALUES (v_store, 'Тестовый сотрудник', 'cashier', TRUE) RETURNING id INTO v_employee;
    INSERT INTO retail.suppliers (name) VALUES ('Тестовый поставщик') RETURNING id INTO v_supplier;
    INSERT INTO retail.categories (name) VALUES ('Тестовая категория') RETURNING id INTO v_category;
    INSERT INTO retail.products (sku, name, category_id, price, unit, active)
        VALUES ('TEST-SKU', 'Тестовый товар', v_category, 100, 'шт.', TRUE) RETURNING id INTO v_product;
    INSERT INTO retail.supplier_products VALUES (v_supplier, v_product, 70, 2);
    INSERT INTO retail.deliveries (supplier_id, store_id, employee_id, received_at, status)
        VALUES (v_supplier, v_store, v_employee, now(), 'received') RETURNING id INTO v_delivery;
    INSERT INTO retail.delivery_items (delivery_id, product_id, quantity, unit_cost)
        VALUES (v_delivery, v_product, 10, 70);
    INSERT INTO retail.inventory VALUES (v_store, v_product, 9, now());
    INSERT INTO retail.sales (store_id, employee_id, sold_at, total_amount)
        VALUES (v_store, v_employee, now(), 100) RETURNING id INTO v_sale;
    INSERT INTO retail.sale_items (sale_id, product_id, quantity, unit_price)
        VALUES (v_sale, v_product, 1, 100);

    -- Каждая вложенная транзакция должна завершиться ожидаемой ошибкой.
    BEGIN
        INSERT INTO retail.products (name, price) VALUES ('Неверная цена', -1);
        RAISE EXCEPTION 'Отрицательная цена не была отклонена';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO retail.sale_items (sale_id, product_id, quantity) VALUES (v_sale, v_product, 0);
        RAISE EXCEPTION 'Нулевое количество не было отклонено';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO retail.inventory (store_id, product_id) VALUES (v_store, v_product);
        RAISE EXCEPTION 'Повтор остатка не был отклонён';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO retail.products (sku, name) VALUES ('TEST-SKU', 'Повтор артикула');
        RAISE EXCEPTION 'Повтор артикула не был отклонён';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    BEGIN
        DELETE FROM retail.stores WHERE id = v_store;
        RAISE EXCEPTION 'Удаление связанного магазина не было отклонено';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO retail.stores (name) VALUES (NULL);
        RAISE EXCEPTION 'Пустое название не было отклонено';
    EXCEPTION WHEN not_null_violation THEN NULL;
    END;
END $$;

-- Данные проверки не сохраняются; исходная структура базы остаётся доступной.
ROLLBACK;
\echo Проверка бизнес-схемы успешно завершена.
