import sqlite3
from datetime import datetime

conn = sqlite3.connect("data/crosspost.db")
conn.row_factory = sqlite3.Row

rows = conn.execute("""
    SELECT
        p.id,
        p.vk_post_id,
        p.post_date,
        d.id AS delivery_id,
        d.status
    FROM posts AS p
    JOIN deliveries AS d ON d.post_id = p.id
    WHERE d.platform = 'telegram'
    ORDER BY p.post_date ASC, d.id ASC
""").fetchall()

for row in rows:
    item = dict(row)
    item["post_time"] = datetime.fromtimestamp(item["post_date"]).strftime("%Y-%m-%d %H:%M:%S")
    print(item)

conn.close()
