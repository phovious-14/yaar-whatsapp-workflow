from app.api.routes.admin import router


def test_admin_route_registrations_are_unique() -> None:
    identities = [
        (tuple(sorted(route.methods or [])), route.path)
        for route in router.routes
    ]
    assert len(identities) == len(set(identities))


def test_extracted_admin_domains_keep_their_public_paths() -> None:
    endpoint_modules = {
        route.path: route.endpoint.__module__
        for route in router.routes
    }
    assert endpoint_modules["/admin/api/settings/credit-system"] == (
        "app.api.admin_routes.credits"
    )
    assert endpoint_modules["/admin/api/product-specifications"] == (
        "app.api.admin_routes.product_specifications"
    )
    assert endpoint_modules["/admin/api/settings/whatsapp-routing"] == (
        "app.api.admin_routes.whatsapp_routing"
    )
