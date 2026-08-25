from dataclasses import dataclass

from sqlalchemy import and_, bindparam, cast, exists, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import UserDefinedType

from app.models.product_spec import SupplierProductOffering
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.supplier_place import SupplierPlace
from app.models.user import Supplier, User


MAX_SERVICE_RADIUS_KM = 500.0
MAX_ACTIVE_ROUTES = 3
WGS84_SRID = literal_column("4326")
ACTIVE_ROUTE_STATUSES = (
    InquirySupplierRouteStatus.queued,
    InquirySupplierRouteStatus.sent,
    InquirySupplierRouteStatus.failed,
    InquirySupplierRouteStatus.no_response,
)


class Geography(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **_kw) -> str:
        return "extensions.geography"


@dataclass(frozen=True)
class NearbySupplierRow:
    supplier: Supplier
    user: User
    distance_km: float
    service_radius_km: float
    active_route_count: int


def nearby_supplier_statement(
    *,
    catalog_product_id: str | None,
    product_key: str | None,
):
    """Build the indexed spatial query used before detailed capability matching."""
    buyer_point = cast(
        func.extensions.ST_SetSRID(
            func.extensions.ST_MakePoint(
                bindparam("buyer_longitude"),
                bindparam("buyer_latitude"),
            ),
            WGS84_SRID,
        ),
        Geography(),
    )
    supplier_point = cast(
        func.extensions.ST_SetSRID(
            func.extensions.ST_MakePoint(SupplierPlace.longitude, SupplierPlace.latitude),
            WGS84_SRID,
        ),
        Geography(),
    )
    distance_km = (func.extensions.ST_Distance(supplier_point, buyer_point) / 1000.0).label(
        "distance_km"
    )

    active_routes = (
        select(
            InquirySupplierRoute.supplier_id.label("supplier_id"),
            func.count(InquirySupplierRoute.id).label("active_route_count"),
        )
        .where(InquirySupplierRoute.status.in_(ACTIVE_ROUTE_STATUSES))
        .group_by(InquirySupplierRoute.supplier_id)
        .subquery()
    )
    active_route_count = func.coalesce(active_routes.c.active_route_count, 0).label(
        "active_route_count"
    )

    offering_filters = [
        SupplierProductOffering.supplier_id == Supplier.id,
        SupplierProductOffering.is_active.is_(True),
    ]
    if catalog_product_id:
        offering_filters.append(
            SupplierProductOffering.catalog_product_id == catalog_product_id
        )
    elif product_key:
        offering_filters.append(SupplierProductOffering.product_key == product_key)

    stmt = (
        select(
            Supplier,
            User,
            distance_km,
            SupplierPlace.service_radius_km,
            active_route_count,
        )
        .join(User, User.id == Supplier.user_id)
        .join(
            SupplierPlace,
            and_(
                SupplierPlace.supplier_id == Supplier.id,
                SupplierPlace.is_active.is_(True),
            ),
        )
        .outerjoin(active_routes, active_routes.c.supplier_id == Supplier.id)
        .where(
            Supplier.is_active.is_(True),
            active_route_count < MAX_ACTIVE_ROUTES,
            exists(select(1).where(*offering_filters)),
            # Constant coarse radius lets PostgreSQL use the GiST expression index.
            func.extensions.ST_DWithin(
                supplier_point,
                buyer_point,
                MAX_SERVICE_RADIUS_KM * 1000.0,
            ),
            # The exact check respects each supplier's configured service radius.
            func.extensions.ST_DWithin(
                supplier_point,
                buyer_point,
                SupplierPlace.service_radius_km * 1000.0,
            ),
        )
        .order_by(distance_km.asc())
    )
    return stmt


async def load_nearby_supplier_rows(
    session: AsyncSession,
    *,
    buyer_latitude: float,
    buyer_longitude: float,
    catalog_product_id: str | None,
    product_key: str | None,
    buyer_user_id: str | None = None,
) -> list[NearbySupplierRow]:
    stmt = nearby_supplier_statement(
        catalog_product_id=catalog_product_id,
        product_key=product_key,
    )
    if buyer_user_id:
        stmt = stmt.where(Supplier.user_id != buyer_user_id)

    rows = (
        await session.execute(
            stmt,
            {
                "buyer_latitude": buyer_latitude,
                "buyer_longitude": buyer_longitude,
            },
        )
    ).all()
    return [
        NearbySupplierRow(
            supplier=supplier,
            user=user,
            distance_km=float(distance_km),
            service_radius_km=float(service_radius_km),
            active_route_count=int(active_route_count),
        )
        for supplier, user, distance_km, service_radius_km, active_route_count in rows
    ]


async def supplier_within_delivery_radius(
    session: AsyncSession,
    *,
    supplier_id: str,
    buyer_latitude: float,
    buyer_longitude: float,
) -> bool:
    buyer_point = cast(
        func.extensions.ST_SetSRID(
            func.extensions.ST_MakePoint(buyer_longitude, buyer_latitude),
            WGS84_SRID,
        ),
        Geography(),
    )
    supplier_point = cast(
        func.extensions.ST_SetSRID(
            func.extensions.ST_MakePoint(SupplierPlace.longitude, SupplierPlace.latitude),
            WGS84_SRID,
        ),
        Geography(),
    )
    stmt = select(
        exists(
            select(1).where(
                SupplierPlace.supplier_id == supplier_id,
                SupplierPlace.is_active.is_(True),
                func.extensions.ST_DWithin(
                    supplier_point,
                    buyer_point,
                    SupplierPlace.service_radius_km * 1000.0,
                ),
            )
        )
    )
    return bool((await session.execute(stmt)).scalar_one())
