from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from voiceiq.config import get_settings
from voiceiq.db import NothingRepository

mcp = FastMCP("nothing-readonly")


@mcp.tool()
def identify_customer_by_phone(phone_number: str) -> dict:
    """Find a customer by registered phone number using read-only parameterized SQL."""
    repo = NothingRepository(get_settings())
    customer = repo.identify_customer_by_phone(phone_number)
    return {"found": customer is not None, "customer": customer}


@mcp.tool()
def get_customer_history(customer_id: str) -> dict:
    """Return past jobsheet records for context only, not live ticket status."""
    repo = NothingRepository(get_settings())
    return {"customer_id": customer_id, "history": repo.get_customer_history(customer_id)}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

