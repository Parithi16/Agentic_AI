import sqlite3

c = sqlite3.connect("D:/orders.db")

result = c.execute("""
    SELECT order_id, company, status, order_date, ship_date
    FROM orders
    WHERE LOWER(company) LIKE ?
""", ("%apex%",)).fetchall()

print(result)
c.close()
