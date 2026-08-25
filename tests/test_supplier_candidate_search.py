from sqlalchemy.dialects import postgresql

from app.services.supplier_candidate_search import nearby_supplier_statement


def _compiled_sql(*, catalog_product_id: str | None, product_key: str | None) -> str:
    stmt = nearby_supplier_statement(
        catalog_product_id=catalog_product_id,
        product_key=product_key,
    )
    return str(
        stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def test_spatial_candidate_query_uses_indexable_radius_and_batched_capacity() -> None:
    sql = _compiled_sql(catalog_product_id="hex-bolts", product_key="bolts")

    assert sql.count("extensions.ST_DWithin") == 2
    assert "extensions.ST_Distance" in sql
    assert "extensions.geography" in sql
    assert "supplier_places.service_radius_km" in sql
    assert "GROUP BY inquiry_supplier_routes.supplier_id" in sql
    assert "coalesce" in sql.lower()
    assert "ORDER BY distance_km ASC" in sql
    assert "<=>" not in sql


def test_exact_catalog_product_is_prefiltered_before_capability_matching() -> None:
    sql = _compiled_sql(catalog_product_id="hex-bolts", product_key="bolts")

    assert "supplier_product_offerings.catalog_product_id = 'hex-bolts'" in sql
    assert "supplier_product_offerings.is_active IS true" in sql


def test_generic_request_prefilters_by_product_family() -> None:
    sql = _compiled_sql(catalog_product_id=None, product_key="bolts")

    assert "supplier_product_offerings.product_key = 'bolts'" in sql
    assert "supplier_product_offerings.catalog_product_id =" not in sql
