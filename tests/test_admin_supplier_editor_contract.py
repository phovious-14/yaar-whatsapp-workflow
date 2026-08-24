from app.contracts.admin_supplier_editor import (
    ADMIN_SUPPLIER_EDITOR_CONTRACT_FEATURES,
    ADMIN_SUPPLIER_EDITOR_CONTRACT_NAME,
    ADMIN_SUPPLIER_EDITOR_CONTRACT_VERSION,
    admin_supplier_editor_contract,
)


def test_supplier_editor_contract_is_versioned() -> None:
    payload = admin_supplier_editor_contract("staging")
    assert payload["name"] == ADMIN_SUPPLIER_EDITOR_CONTRACT_NAME
    assert payload["version"] == ADMIN_SUPPLIER_EDITOR_CONTRACT_VERSION
    assert set(payload["features"]) == set(ADMIN_SUPPLIER_EDITOR_CONTRACT_FEATURES)
    assert payload["environment"] == "staging"
