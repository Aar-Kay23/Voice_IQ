from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Any, Iterator

import mysql.connector
from mysql.connector.connection import MySQLConnection

from voiceiq.config import Settings

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_identifier(identifier: str) -> str:
    if not IDENTIFIER_RE.match(identifier):
        raise ValueError(f"Unsafe SQL identifier configured: {identifier!r}")
    return f"`{identifier}`"


def normalize_phone(phone_number: str) -> str:
    digits = re.sub(r"\D", "", phone_number)
    if len(digits) > 10 and digits.startswith("91"):
        digits = digits[-10:]
    return digits


@contextmanager
def mysql_connection(settings: Settings) -> Iterator[MySQLConnection]:
    conn = mysql.connector.connect(
        host=settings.nothing_db_host,
        port=settings.nothing_db_port,
        database=settings.nothing_db_name,
        user=settings.nothing_db_user,
        password=settings.nothing_db_password,
        connection_timeout=5,
    )
    try:
        conn.start_transaction(readonly=True)
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


class NothingRepository:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def identify_customer_by_phone(self, phone_number: str) -> dict[str, Any] | None:
        phone = normalize_phone(phone_number)
        if len(phone) < 7:
            return None

        customer_table = quote_identifier(self.settings.nothing_customer_table)
        id_col = quote_identifier(self.settings.nothing_customer_id_column)
        name_col = quote_identifier(self.settings.nothing_customer_name_column)
        phone_cols = [quote_identifier(col) for col in self.settings.phone_columns]
        product_cols = [quote_identifier(col) for col in self.settings.product_columns]

        select_cols = [f"{id_col} AS customer_id", f"{name_col} AS name"]
        select_cols.extend(f"{col} AS {col.strip('`')}" for col in product_cols)

        predicates = [f"RIGHT(REGEXP_REPLACE({col}, '[^0-9]', ''), 10) = %s" for col in phone_cols]
        sql = f"""
            SELECT {", ".join(select_cols)}
            FROM {customer_table}
            WHERE {" OR ".join(predicates)}
            LIMIT 3
        """
        params = [phone[-10:]] * len(phone_cols)

        with mysql_connection(self.settings) as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(sql, params)
            rows = cursor.fetchall()

        if not rows:
            return None

        row = rows[0]
        product_info = {
            col: row.get(col)
            for col in self.settings.product_columns
            if row.get(col) not in (None, "")
        }
        return {
            "customer_id": row["customer_id"],
            "name": row.get("name"),
            "product_info": product_info,
            "match_count": len(rows),
        }

    def get_customer_history(self, customer_id: str) -> list[dict[str, Any]]:
        jobsheet_table = quote_identifier(self.settings.nothing_jobsheet_table)
        customer_col = quote_identifier(self.settings.nothing_jobsheet_customer_id_column)
        date_col = quote_identifier(self.settings.nothing_jobsheet_date_column)
        jobsheet_cols = [quote_identifier(col) for col in self.settings.jobsheet_columns]

        select_cols = [f"{col} AS {col.strip('`')}" for col in jobsheet_cols]
        sql = f"""
            SELECT {", ".join(select_cols)}
            FROM {jobsheet_table}
            WHERE {customer_col} = %s
            ORDER BY {date_col} DESC
            LIMIT %s
        """

        with mysql_connection(self.settings) as conn:
            cursor = conn.cursor(dictionary=True)
            cursor.execute(sql, [customer_id, self.settings.nothing_history_limit])
            rows = cursor.fetchall()

        return [dict(row) for row in rows]

