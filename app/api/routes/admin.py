from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.models.inquiry import Inquiry
from app.models.quote import Quote

router = APIRouter()


@router.get("/metrics")
async def metrics(session: AsyncSession = Depends(get_session)) -> dict:
    # Minimal local dashboard metrics; expand this before adding a real admin UI.
    inquiry_count = (await session.execute(select(func.count(Inquiry.id)))).scalar_one()
    quote_count = (await session.execute(select(func.count(Quote.id)))).scalar_one()
    open_inquiries = (
        await session.execute(select(func.count(Inquiry.id)).where(Inquiry.status.in_(["routed", "collecting_quotes"])))
    ).scalar_one()
    return {
        "inquiries_total": inquiry_count,
        "quotes_total": quote_count,
        "open_inquiries": open_inquiries,
    }
