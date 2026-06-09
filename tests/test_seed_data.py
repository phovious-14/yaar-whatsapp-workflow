import json

from app.data.seed_loader import DEFAULT_SUPPLIER_CSV, parse_supplier_rows


def test_product_spec_templates_include_sheet_derived_screws() -> None:
    path = "app/data/product_spec_templates.json"
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)

    screws = data["categories"]["fasteners"]["products"]["screws"]
    fields = {field["key"]: field for field in screws["fields"]}

    assert "subcategory" in screws["required_fields"]
    assert "Self Drilling Screw" in fields["subcategory"]["options"]
    assert "Hex Head" in fields["head_type"]["options"]
    assert "SS304" in fields["material"]["options"]
    assert "M6" in fields["diameter"]["options"]
    assert "25mm" in fields["length"]["options"]


def test_product_spec_templates_include_starter_categories() -> None:
    path = "app/data/product_spec_templates.json"
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)

    assert {"fasteners", "bearings", "tools", "pipes_and_fittings", "electrical", "raw_materials"} <= set(
        data["categories"]
    )
    assert "bolts" in data["categories"]["fasteners"]["products"]
    assert "sheets" in data["categories"]["raw_materials"]["products"]


def test_seed_supplier_csv_parses_list_fields() -> None:
    rows = parse_supplier_rows(DEFAULT_SUPPLIER_CSV)

    assert len(rows) >= 8
    assert rows[0]["phone"].startswith("91")
    assert "fasteners" in rows[0]["categories"]
    assert "screws" in rows[0]["products"]
    assert rows[0]["minimum_order_qty"] == 100
    assert rows[0]["is_active"] is True
