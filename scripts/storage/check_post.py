import sqlite3

conn = sqlite3.connect("data/crosspost.db")
conn.row_factory = sqlite3.Row

try:
    post = conn.execute(
        """
        SELECT
            p.id,
            p.vk_post_id,
            length(p.text) AS text_length,
            p.text,
            COUNT(m.id) AS media_count
        FROM posts p
        LEFT JOIN media m ON m.post_id = p.id
        WHERE p.vk_post_id = 3398
        GROUP BY p.id
        """
    ).fetchone()

    print("POST:")
    print(dict(post) if post else "Not found")

    if post:
        media = conn.execute(
            """
            SELECT position, media_type, original_url
            FROM media
            WHERE post_id = ?
            ORDER BY position
            """,
            (post["id"],),
        ).fetchall()

        print("\nMEDIA:")
        for item in media:
            print(dict(item))

finally:
    conn.close()
