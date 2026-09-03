"""Versioned contract for supplier onboarding and product specifications."""

from __future__ import annotations

from typing import Any


ADMIN_SUPPLIER_EDITOR_CONTRACT_NAME = "admin_supplier_editor"
ADMIN_SUPPLIER_EDITOR_CONTRACT_VERSION = 2
ADMIN_SUPPLIER_EDITOR_CONTRACT_FEATURES = (
    "catalog_product_ids",
    "supplier_product_capabilities",
    "supplier_draft_resume",
    "product_specification_versions",
    "atomic_supplier_profile_save",
    "supplier_capability_variants",
)


def admin_supplier_editor_contract(environment: str) -> dict[str, Any]:
    """Return public, non-sensitive compatibility metadata for yaar-admin."""
    return {
        "name": ADMIN_SUPPLIER_EDITOR_CONTRACT_NAME,
        "version": ADMIN_SUPPLIER_EDITOR_CONTRACT_VERSION,
        "environment": environment,
        "features": list(ADMIN_SUPPLIER_EDITOR_CONTRACT_FEATURES),
    }

