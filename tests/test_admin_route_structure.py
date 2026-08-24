from collections.abc import Iterator

from fastapi.routing import APIRoute

from app.api.routes.admin import router


def _registered_api_routes(router_like) -> Iterator[APIRoute]:
    """Walk routes across FastAPI's eager and lazy include strategies."""
    for route in router_like.routes:
        if isinstance(route, APIRoute):
            yield route
            continue

        included_router = getattr(route, "router", None)
        if included_router is not None:
            yield from _registered_api_routes(included_router)


def test_admin_route_registrations_are_unique() -> None:
    routes = list(_registered_api_routes(router))
    identities = [
        (tuple(sorted(route.methods or [])), route.path)
        for route in routes
    ]
    assert len(identities) == len(set(identities))


def test_extracted_admin_domains_keep_their_public_paths() -> None:
    endpoint_modules = {
        route.path: route.endpoint.__module__
        for route in _registered_api_routes(router)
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
