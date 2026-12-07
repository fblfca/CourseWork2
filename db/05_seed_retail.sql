-- Заполнение пустой бизнес-схемы синтетическими данными торговой сети.
-- Выполняется вручную после db/01_retail_schema.sql; app/workload.py использует
-- полученные магазины, товары и продажи для контрольных запросов. Команды
-- запуска и ожидаемые объёмы описаны в README.md. Существующие записи не
-- удаляются и не перезаписываются: заполнение разрешено только пустой схеме.

BEGIN;

-- Блокировка предотвращает параллельную запись между проверкой и заполнением.
LOCK TABLE retail.stores, retail.employees, retail.suppliers, retail.categories,
    retail.products, retail.supplier_products, retail.deliveries, retail.delivery_items,
    retail.inventory, retail.sales, retail.sale_items IN SHARE ROW EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM retail.stores) OR EXISTS (SELECT 1 FROM retail.employees)
       OR EXISTS (SELECT 1 FROM retail.suppliers) OR EXISTS (SELECT 1 FROM retail.categories)
       OR EXISTS (SELECT 1 FROM retail.products) OR EXISTS (SELECT 1 FROM retail.supplier_products)
       OR EXISTS (SELECT 1 FROM retail.deliveries) OR EXISTS (SELECT 1 FROM retail.delivery_items)
       OR EXISTS (SELECT 1 FROM retail.inventory) OR EXISTS (SELECT 1 FROM retail.sales)
       OR EXISTS (SELECT 1 FROM retail.sale_items) THEN
        RAISE EXCEPTION 'Заполнение возможно только при пустых бизнес-таблицах retail';
    END IF;
END $$;

-- Номера в наименованиях и артикулах делают состав набора воспроизводимым.
INSERT INTO retail.stores (name, address)
SELECT 'Магазин ' || n, 'Учебный адрес ' || n FROM generate_series(1, 5) AS n;
INSERT INTO retail.employees (store_id, full_name, role_code, active)
SELECT s.id, 'Сотрудник ' || s.name || ' / ' || n, 'cashier', TRUE
FROM retail.stores s CROSS JOIN generate_series(1, 5) AS n;
INSERT INTO retail.suppliers (name, phone, email)
SELECT 'Поставщик ' || n, '+7-000-000-' || lpad(n::text, 4, '0'), 'supplier' || n || '@example.test'
FROM generate_series(1, 8) AS n;
INSERT INTO retail.categories (name)
SELECT 'Категория ' || n FROM generate_series(1, 8) AS n;
INSERT INTO retail.products (sku, name, category_id, price, unit, active)
SELECT 'DEMO-' || lpad(n::text, 4, '0'), 'Товар ' || n, c.id,
       (10 + (n % 150) * 2.5)::numeric(12,2), 'шт.', TRUE
FROM generate_series(1, 400) AS n
JOIN retail.categories c ON c.name = 'Категория ' || (1 + (n - 1) % 8);

-- Каждому товару назначается один поставщик; остаток есть в каждом магазине.
INSERT INTO retail.supplier_products (supplier_id, product_id, purchase_price, lead_time_days)
SELECT s.id, p.id, round(p.price * 0.7, 2), 1 + (p.id % 7)::integer
FROM retail.products p
JOIN retail.suppliers s ON s.name = 'Поставщик ' || (1 + (substring(p.sku FROM 6)::integer - 1) % 8);
INSERT INTO retail.inventory (store_id, product_id, quantity, updated_at)
SELECT s.id, p.id, 10 + (p.id % 40), now() FROM retail.stores s CROSS JOIN retail.products p;

-- Поставки ссылаются на сотрудников соответствующего магазина и ассортимент поставщика.
INSERT INTO retail.deliveries (supplier_id, store_id, employee_id, received_at, status)
SELECT supplier.id, store.id, employee.id, now() - (n * interval '1 day'), 'received'
FROM retail.stores store CROSS JOIN generate_series(1, 30) AS n
JOIN retail.suppliers supplier ON supplier.name = 'Поставщик ' || (1 + (n - 1) % 8)
CROSS JOIN LATERAL (SELECT id FROM retail.employees e WHERE e.store_id = store.id ORDER BY id LIMIT 1) employee;
INSERT INTO retail.delivery_items (delivery_id, product_id, quantity, unit_cost)
SELECT d.id, sp.product_id, 5 + (d.id % 10), sp.purchase_price
FROM retail.deliveries d
CROSS JOIN LATERAL (SELECT product_id, purchase_price FROM retail.supplier_products
                    WHERE supplier_id = d.supplier_id ORDER BY product_id LIMIT 2) sp;

-- В каждой продаже три строки; сумма документа равна сумме её строк.
INSERT INTO retail.sales (store_id, employee_id, sold_at, total_amount)
SELECT store.id, employee.id, now() - (n * interval '20 minutes'), 0
FROM retail.stores store CROSS JOIN generate_series(1, 400) AS n
CROSS JOIN LATERAL (SELECT id FROM retail.employees e WHERE e.store_id = store.id
                    ORDER BY id LIMIT 1 OFFSET ((n - 1) % 5)) employee;
INSERT INTO retail.sale_items (sale_id, product_id, quantity, unit_price)
SELECT s.id, p.id, 1 + ((s.id + item.n) % 3), p.price
FROM retail.sales s CROSS JOIN generate_series(1, 3) AS item(n)
JOIN retail.products p ON p.sku = 'DEMO-' || lpad((1 + ((s.id * 3 + item.n) % 400))::text, 4, '0');
UPDATE retail.sales s SET total_amount = totals.amount
FROM (SELECT sale_id, sum(quantity * unit_price) AS amount FROM retail.sale_items GROUP BY sale_id) totals
WHERE totals.sale_id = s.id;

-- Обновление статистики планировщика помогает контрольным запросам после загрузки.
ANALYZE retail.stores; ANALYZE retail.employees; ANALYZE retail.suppliers;
ANALYZE retail.categories; ANALYZE retail.products; ANALYZE retail.supplier_products;
ANALYZE retail.deliveries; ANALYZE retail.delivery_items; ANALYZE retail.inventory;
ANALYZE retail.sales; ANALYZE retail.sale_items;
COMMIT;
