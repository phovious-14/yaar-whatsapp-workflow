import json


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


def test_required_template_fields_have_questions() -> None:
    path = "app/data/product_spec_templates.json"
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)

    for category in data["categories"].values():
        for product in category["products"].values():
            fields = {field["key"]: field for field in product["fields"]}
            for required_field in product["required_fields"]:
                assert required_field in fields
                assert fields[required_field]["question"]
