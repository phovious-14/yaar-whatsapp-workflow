from app.models.inquiry import Inquiry
from app.services.messages import build_supplier_inquiry_message


def test_build_supplier_inquiry_message() -> None:
    inquiry = Inquiry(
        buyer_id="buyer-id",
        raw_text="Need M8 stainless steel bolts 500 qty urgent",
        product_type="bolts",
        specification="M8",
        material="stainless steel",
        quantity=500,
        unit="pcs",
        urgency="immediate",
        location="Ahmedabad",
    )

    message = build_supplier_inquiry_message(inquiry)

    assert "bolts" in message
    assert "M8" in message
    assert "Reply with price" in message

