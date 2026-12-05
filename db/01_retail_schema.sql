-- Бизнес-схема учебной базы торговой сети для PostgreSQL 17.
-- Создаёт 11 таблиц и связи, описанные в плане курсовой работы. Проверка
-- ограничений выполняется сценарием db/tests/01_retail_schema_test.sql;
-- инструкция по запуску находится в README.md. Таблицы изолированы в
-- пространстве имён retail, чтобы не смешивать их с будущим мониторингом.
-- Скрипт рассчитан на первое развёртывание: существующие таблицы не меняются.

BEGIN;

CREATE SCHEMA retail;

-- Справочники и участники торговой сети используются документами ниже.
CREATE TABLE retail.stores (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    address VARCHAR(200)
);

CREATE TABLE retail.employees (
    id SERIAL PRIMARY KEY,
    store_id INTEGER REFERENCES retail.stores(id),
    full_name VARCHAR(120) NOT NULL,
    role_code VARCHAR(24) NOT NULL,
    active BOOLEAN
);

CREATE TABLE retail.suppliers (
    id SERIAL PRIMARY KEY,
    name VARCHAR(150) NOT NULL,
    phone VARCHAR(30),
    email VARCHAR(120)
);

CREATE TABLE retail.categories (
    id SERIAL PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    parent_category_id INTEGER REFERENCES retail.categories(id)
);

CREATE TABLE retail.products (
    id SERIAL PRIMARY KEY,
    sku VARCHAR(32) UNIQUE,
    name VARCHAR(150) NOT NULL,
    category_id INTEGER REFERENCES retail.categories(id),
    price NUMERIC(12, 2) CHECK (price >= 0),
    unit VARCHAR(20),
    active BOOLEAN
);

-- Составной ключ задаёт связь многие-ко-многим и не допускает дублей пары.
CREATE TABLE retail.supplier_products (
    supplier_id INTEGER REFERENCES retail.suppliers(id),
    product_id INTEGER REFERENCES retail.products(id),
    purchase_price NUMERIC(12, 2) CHECK (purchase_price >= 0),
    lead_time_days INTEGER CHECK (lead_time_days >= 0),
    PRIMARY KEY (supplier_id, product_id)
);

-- Документы и их строки сохраняют цену на момент операции.
CREATE TABLE retail.deliveries (
    id BIGSERIAL PRIMARY KEY,
    supplier_id INTEGER REFERENCES retail.suppliers(id),
    store_id INTEGER REFERENCES retail.stores(id),
    employee_id INTEGER REFERENCES retail.employees(id),
    received_at TIMESTAMPTZ,
    status VARCHAR(20)
);

CREATE TABLE retail.delivery_items (
    id BIGSERIAL PRIMARY KEY,
    delivery_id BIGINT REFERENCES retail.deliveries(id),
    product_id INTEGER REFERENCES retail.products(id),
    quantity NUMERIC(12, 3) CHECK (quantity > 0),
    unit_cost NUMERIC(12, 2) CHECK (unit_cost >= 0)
);

CREATE TABLE retail.inventory (
    store_id INTEGER REFERENCES retail.stores(id),
    product_id INTEGER REFERENCES retail.products(id),
    quantity NUMERIC(12, 3),
    updated_at TIMESTAMPTZ,
    PRIMARY KEY (store_id, product_id)
);

CREATE TABLE retail.sales (
    id BIGSERIAL PRIMARY KEY,
    store_id INTEGER REFERENCES retail.stores(id),
    employee_id INTEGER REFERENCES retail.employees(id),
    sold_at TIMESTAMPTZ,
    total_amount NUMERIC(14, 2) CHECK (total_amount >= 0)
);

CREATE TABLE retail.sale_items (
    id BIGSERIAL PRIMARY KEY,
    sale_id BIGINT REFERENCES retail.sales(id),
    product_id INTEGER REFERENCES retail.products(id),
    quantity NUMERIC(12, 3) CHECK (quantity > 0),
    unit_price NUMERIC(12, 2) CHECK (unit_price >= 0)
);

-- При ошибке любой команды транзакция не оставляет частично созданную схему.
COMMIT;
