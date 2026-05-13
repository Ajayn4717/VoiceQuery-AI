-- ============================================================
--  VoiceSQL AI  –  Sample Business Intelligence Database
--  Run once to seed the database before starting the backend
-- ============================================================

CREATE DATABASE IF NOT EXISTS voicesql_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE voicesql_db;

-- ---------------------------------
-- Customers
-- ---------------------------------
CREATE TABLE IF NOT EXISTS customers (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(120) NOT NULL,
    email       VARCHAR(180) UNIQUE NOT NULL,
    city        VARCHAR(80),
    country     VARCHAR(60) DEFAULT 'India',
    segment     ENUM('Consumer','Corporate','Enterprise') DEFAULT 'Consumer',
    joined_at   DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------
-- Products
-- ---------------------------------
CREATE TABLE IF NOT EXISTS products (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    name         VARCHAR(160) NOT NULL,
    category     VARCHAR(80),
    sub_category VARCHAR(80),
    price        DECIMAL(10,2) NOT NULL,
    stock        INT DEFAULT 0,
    created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------
-- Orders
-- ---------------------------------
CREATE TABLE IF NOT EXISTS orders (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    customer_id  INT,
    order_date   DATETIME DEFAULT CURRENT_TIMESTAMP,
    status       ENUM('Pending','Processing','Shipped','Delivered','Cancelled') DEFAULT 'Pending',
    total        DECIMAL(12,2),
    region       VARCHAR(60),
    FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE SET NULL
);

-- ---------------------------------
-- Order Line Items
-- ---------------------------------
CREATE TABLE IF NOT EXISTS order_items (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    order_id    INT,
    product_id  INT,
    quantity    INT DEFAULT 1,
    unit_price  DECIMAL(10,2),
    discount    DECIMAL(5,2) DEFAULT 0,
    FOREIGN KEY (order_id)   REFERENCES orders(id)   ON DELETE CASCADE,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL
);

-- ---------------------------------
-- Sales (denormalised monthly rollup)
-- ---------------------------------
CREATE TABLE IF NOT EXISTS sales (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    product_id  INT,
    region      VARCHAR(60),
    month       DATE,
    revenue     DECIMAL(14,2),
    units_sold  INT,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE SET NULL
);

-- ---------------------------------
-- Query History (audit trail)
-- ---------------------------------
CREATE TABLE IF NOT EXISTS query_history (
    id            INT AUTO_INCREMENT PRIMARY KEY,
    voice_text    TEXT,
    sql_generated TEXT,
    executed_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
    status        ENUM('success','error') DEFAULT 'success',
    rows_affected INT DEFAULT 0
);

-- ============================================================
-- Seed Data
-- ============================================================

INSERT IGNORE INTO customers (name,email,city,segment) VALUES
  ('Aarav Sharma','aarav@example.com','Mumbai','Enterprise'),
  ('Priya Nair','priya@example.com','Chennai','Corporate'),
  ('Rohan Gupta','rohan@example.com','Delhi','Consumer'),
  ('Sneha Patel','sneha@example.com','Ahmedabad','Consumer'),
  ('Kiran Rao','kiran@example.com','Bangalore','Corporate'),
  ('Divya Menon','divya@example.com','Hyderabad','Enterprise'),
  ('Arjun Singh','arjun@example.com','Pune','Consumer'),
  ('Meera Iyer','meera@example.com','Kolkata','Corporate');

INSERT IGNORE INTO products (name,category,sub_category,price,stock) VALUES
  ('Wireless Headphones Pro','Electronics','Audio',4999,120),
  ('Mechanical Keyboard RGB','Electronics','Peripherals',3499,80),
  ('4K Monitor 27"','Electronics','Display',28999,45),
  ('Laptop Stand Aluminium','Accessories','Desk',1299,200),
  ('USB-C Hub 7-in-1','Accessories','Connectivity',2199,160),
  ('Noise Cancelling Earbuds','Electronics','Audio',6999,95),
  ('Ergonomic Mouse','Peripherals','Input',1899,140),
  ('Portable SSD 1TB','Storage','SSD',7499,70),
  ('Webcam 4K','Electronics','Video',5499,55),
  ('Smart Desk Lamp','Accessories','Lighting',999,300);

INSERT IGNORE INTO orders (customer_id,status,total,region) VALUES
  (1,'Delivered',28999,'West'),
  (2,'Shipped',6499,'South'),
  (3,'Processing',4999,'North'),
  (4,'Pending',1299,'West'),
  (5,'Delivered',14998,'South'),
  (6,'Delivered',7499,'South'),
  (7,'Cancelled',3499,'West'),
  (8,'Delivered',5499,'East'),
  (1,'Delivered',2199,'West'),
  (3,'Shipped',6999,'North');

INSERT IGNORE INTO order_items (order_id,product_id,quantity,unit_price) VALUES
  (1,3,1,28999),(2,6,1,6999),(2,7,1,1899),(3,1,1,4999),
  (4,4,1,1299),(5,2,1,3499),(5,1,1,4999),(5,8,1,7499),
  (6,8,1,7499),(7,2,1,3499),(8,9,1,5499),(9,5,1,2199),(10,6,1,6999);

INSERT IGNORE INTO sales (product_id,region,month,revenue,units_sold) VALUES
  (1,'North','2025-01-01',49990,10),(1,'South','2025-01-01',34993,7),
  (2,'West','2025-01-01',17495,5),(3,'East','2025-01-01',57998,2),
  (1,'North','2025-02-01',74985,15),(2,'South','2025-02-01',31491,9),
  (4,'West','2025-02-01',12990,10),(5,'North','2025-02-01',21990,10),
  (6,'South','2025-03-01',69990,10),(7,'West','2025-03-01',18990,10),
  (8,'East','2025-03-01',74990,10),(9,'North','2025-03-01',54990,10),
  (1,'South','2025-04-01',99980,20),(3,'West','2025-04-01',115996,4),
  (6,'East','2025-04-01',34995,5),(2,'North','2025-04-01',34990,10),
  (1,'North','2025-05-01',124975,25),(5,'South','2025-05-01',43980,20),
  (8,'West','2025-05-01',149980,20),(10,'East','2025-05-01',9990,10),
  (3,'South','2025-06-01',144995,5),(6,'North','2025-06-01',104985,15),
  (2,'West','2025-06-01',52485,15),(9,'East','2025-06-01',54990,10);
