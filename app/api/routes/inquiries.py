from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.models.inquiry import Inquiry
from app.models.quote import Quote
from app.schemas.inquiry import InquiryRead

router = APIRouter()


@router.get("", response_model=list[InquiryRead])
async def list_inquiries(session: AsyncSession = Depends(get_session)) -> list[Inquiry]:
    # Local admin view for recent inquiries.
    result = await session.execute(select(Inquiry).order_by(Inquiry.created_at.desc()).limit(100))
    return list(result.scalars().all())


@router.get("/{inquiry_id}")
async def get_inquiry(inquiry_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    # Return inquiry plus parsed quote JSON for quick debugging.
    inquiry = (await session.execute(select(Inquiry).where(Inquiry.id == inquiry_id))).scalar_one_or_none()
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    quotes = (await session.execute(select(Quote).where(Quote.inquiry_id == inquiry.id))).scalars().all()
    return {"inquiry": InquiryRead.model_validate(inquiry).model_dump(), "quotes": [quote.parsed_json for quote in quotes]}
