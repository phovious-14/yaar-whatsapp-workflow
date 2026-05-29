from pydantic import BaseModel


class SupplierCreate(BaseModel):
    phone_e164: str
    business_name: str
    location: str | None = None
    categories: list[str] = []
    materials: list[str] = []


class SupplierRead(BaseModel):
    id: str
    business_name: str
    location: str | None
    rating: float
    fulfillment_score: float
    is_verified: bool

    model_config = {"from_attributes": True}

