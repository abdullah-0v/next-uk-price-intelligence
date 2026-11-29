import sqlite3
from pathlib import Path
import pandas as pd
from models import NextProduct


class PriceDatabase:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                sku_key TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                option_code TEXT NOT NULL,
                title TEXT NOT NULL,
                brand TEXT,
                department TEXT,
                category TEXT,
                url TEXT,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                last_price REAL,
                all_time_low REAL,
                all_time_high REAL,
                price_drop_count INTEGER DEFAULT 0,
                stock_status TEXT
            );

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sku_key TEXT NOT NULL,
                run_id TEXT NOT NULL,
                scraped_at TEXT NOT NULL,
                effective_price REAL,
                was_price REAL,
                price_type TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_history_sku ON price_history(sku_key);

            CREATE TABLE IF NOT EXISTS crawl_checkpoints (
                run_id TEXT NOT NULL,
                query_label TEXT NOT NULL,
                last_completed_page INTEGER NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (run_id, query_label)
            );
            """
        )
        self.conn.commit()

    def get_latest_incomplete_run(self) -> str | None:
        cur = self.conn.execute(
            "SELECT run_id FROM crawl_checkpoints WHERE completed = 0 ORDER BY updated_at DESC LIMIT 1"
        )
        row = cur.fetchone()
        return row[0] if row else None

    def get_checkpoint(self, run_id: str, query_label: str) -> tuple[int, bool]:
        cur = self.conn.execute(
            "SELECT last_completed_page, completed FROM crawl_checkpoints WHERE run_id = ? AND query_label = ?",
            (run_id, query_label),
        )
        row = cur.fetchone()
        return (int(row[0]), bool(row[1])) if row else (0, False)

    def save_checkpoint(self, run_id: str, query_label: str, page: int, completed: bool, updated_at: str) -> None:
        self.conn.execute(
            """
            INSERT INTO crawl_checkpoints (run_id, query_label, last_completed_page, completed, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(run_id, query_label) DO UPDATE SET
                last_completed_page = excluded.last_completed_page,
                completed = excluded.completed,
                updated_at = excluded.updated_at
            """,
            (run_id, query_label, page, int(completed), updated_at),
        )
        self.conn.commit()

    def process_and_compare(self, items: list[NextProduct], run_id: str, scraped_at: str) -> pd.DataFrame:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT sku_key, last_price, all_time_low, all_time_high, price_drop_count FROM products"
        )
        existing_map = {
            row[0]: {
                "last_price": row[1],
                "all_time_low": row[2],
                "all_time_high": row[3],
                "price_drop_count": row[4] or 0,
            }
            for row in cur.fetchall()
        }

        enriched_rows: list[dict] = []
        upsert_products: list[tuple] = []
        insert_history: list[tuple] = []

        for p in items:
            prev = existing_map.get(p.sku_key)
            curr_price = p.effective_price

            if prev is None:
                status = "New Arrival"
                prev_price = None
                change_gbp = 0.0
                change_pct = 0.0
                atl = curr_price
                ath = curr_price
                drop_count = 0
            else:
                prev_price = prev["last_price"]
                atl = prev["all_time_low"]
                ath = prev["all_time_high"]
                drop_count = prev["price_drop_count"]

                if curr_price is None:
                    status = "Price Unavailable"
                    change_gbp = 0.0
                    change_pct = 0.0
                elif prev_price is None:
                    status = "Price Restored"
                    change_gbp = 0.0
                    change_pct = 0.0
                    atl = curr_price
                    ath = curr_price
                else:
                    diff = round(curr_price - prev_price, 2)
                    if diff < -0.009:
                        status = "Price Drop"
                        change_gbp = diff
                        change_pct = round((diff / prev_price) * 100, 2) if prev_price > 0 else 0.0
                        drop_count += 1
                    elif diff > 0.009:
                        status = "Price Increase"
                        change_gbp = diff
                        change_pct = round((diff / prev_price) * 100, 2) if prev_price > 0 else 0.0
                    else:
                        status = "Unchanged"
                        change_gbp = 0.0
                        change_pct = 0.0

                    if atl is None or curr_price < atl:
                        atl = curr_price
                    if ath is None or curr_price > ath:
                        ath = curr_price

            discount_vs_was = 0.0
            if curr_price and p.was_price and p.was_price > curr_price:
                discount_vs_was = round(((p.was_price - curr_price) / p.was_price) * 100, 2)

            upsert_products.append(
                (
                    p.sku_key,
                    p.item_id,
                    p.option_code,
                    p.title,
                    p.brand,
                    p.department,
                    p.category,
                    p.url,
                    scraped_at,
                    scraped_at,
                    curr_price,
                    atl,
                    ath,
                    drop_count,
                    p.stock_status,
                )
            )

            insert_history.append(
                (p.sku_key, run_id, scraped_at, curr_price, p.was_price, p.price_type)
            )

            enriched_rows.append(
                {
                    "sku_key": p.sku_key,
                    "item_id": p.item_id,
                    "option_code": p.option_code,
                    "status": status,
                    "title": p.title,
                    "brand": p.brand,
                    "department": p.department,
                    "category": p.category,
                    "effective_price_gbp": curr_price,
                    "previous_price_gbp": prev_price,
                    "price_change_gbp": change_gbp,
                    "price_change_pct": change_pct,
                    "was_price_gbp": p.was_price,
                    "discount_vs_was_pct": discount_vs_was,
                    "all_time_low_gbp": atl,
                    "all_time_high_gbp": ath,
                    "price_drop_count": drop_count,
                    "price_type": p.price_type,
                    "stock_status": p.stock_status,
                    "matched_queries": p.matched_queries,
                    "url": p.url,
                    "scraped_at": scraped_at,
                }
            )

        cur.executemany(
            """
            INSERT INTO products (
                sku_key, item_id, option_code, title, brand, department, category,
                url, first_seen, last_seen, last_price, all_time_low, all_time_high,
                price_drop_count, stock_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sku_key) DO UPDATE SET
                title = excluded.title,
                brand = excluded.brand,
                department = excluded.department,
                category = excluded.category,
                url = excluded.url,
                last_seen = excluded.last_seen,
                last_price = COALESCE(excluded.last_price, products.last_price),
                all_time_low = COALESCE(excluded.all_time_low, products.all_time_low),
                all_time_high = COALESCE(excluded.all_time_high, products.all_time_high),
                price_drop_count = excluded.price_drop_count,
                stock_status = excluded.stock_status
            """,
            upsert_products,
        )
        cur.executemany(
            """
            INSERT INTO price_history (sku_key, run_id, scraped_at, effective_price, was_price, price_type)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            insert_history,
        )
        self.conn.commit()
        return pd.DataFrame(enriched_rows)

    def close(self) -> None:
        self.conn.close()