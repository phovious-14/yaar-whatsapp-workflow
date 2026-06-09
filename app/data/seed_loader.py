import asyncio
import csv
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionLocal
from app.models.user import Supplier, User, UserRole


DATA_DIR = Path(__file__).resolve().parent
DEFAULT_SUPPLIER_CSV = DATA_DIR / "seed_suppliers.csv"


def split_list(value: str | None) -> list[str]:
    # CSV keeps list fields pipe-separated so commas stay available in names/notes.
    if not value:
        return []
    return [part.strip() for part in value.split("|") if part.strip()]


def parse_bool(value: str | None) -> bool:
    # Keep seed files easy to edit by hand.
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def parse_supplier_rows(csv_path: Path = DEFAULT_SUPPLIER_CSV) -> list[dict]:
    # Parse and normalize CSV rows before the database loader sees them.
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = []
        for row in csv.DictReader(handle):
            rows.append(
                {
                    "phone": row["phone"].strip(),
                    "name": row["name"].strip(),
                    "shop_name": row["shop_name"].strip(),
                    "location": row["location"].strip(),
                    "categories": split_list(row.get("categories")),
                    "products": split_list(row.get("products")),
                    "materials": split_list(row.get("materials")),
                    "minimum_order_qty": int(row["minimum_order_qty"]) if row.get("minimum_order_qty") else None,
                    "delivery_available": parse_bool(row.get("delivery_available")),
                    "cities_served": split_list(row.get("cities_served")),
                    "response_score": float(row.get("response_score") or 0),
                    "quote_quality_score": float(row.get("quote_quality_score") or 0),
                    "conversion_score": float(row.get("conversion_score") or 0),
                    "is_active": parse_bool(row.get("is_active")),
                    "notes": row.get("notes") or None,
                }
            )
        return rows


async def load_seed_suppliers(session: AsyncSession, csv_path: Path = DEFAULT_SUPPLIER_CSV) -> int:
    # Idempotently upsert local demo suppliers by phone number.
    count = 0
    for row in parse_supplier_rows(csv_path):
        user = (await session.execute(select(User).where(User.phone == row["phone"]))).scalar_one_or_none()
        if not user:
            user = User(phone=row["phone"], name=row["name"], role=UserRole.supplier, language="en")
            session.add(user)
            await session.flush()
        else:
            user.name = row["name"]
            user.role = UserRole.supplier if user.role == UserRole.unknown else user.role

        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            supplier = Supplier(user_id=user.id, shop_name=row["shop_name"])
            session.add(supplier)

        supplier.shop_name = row["shop_name"]
        supplier.location = row["location"]
        supplier.categories = row["categories"]
        supplier.products = row["products"]
        supplier.materials = row["materials"]
        supplier.minimum_order_qty = row["minimum_order_qty"]
        supplier.delivery_available = row["delivery_available"]
        supplier.cities_served = row["cities_served"]
        supplier.response_score = row["response_score"]
        supplier.quote_quality_score = row["quote_quality_score"]
        supplier.conversion_score = row["conversion_score"]
        supplier.is_active = row["is_active"]
        supplier.notes = row["notes"]
        count += 1

    await session.commit()
    return count


async def main() -> None:
    # Run with: python -m app.data.seed_loader
    async with SessionLocal() as session:
        count = await load_seed_suppliers(session)
    print(f"Loaded {count} seed suppliers.")


if __name__ == "__main__":
    asyncio.run(main())
