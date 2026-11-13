# api/graphql_schema.py
"""Typed read API for the frontend and analytics: wells with nested production."""

from datetime import date

import strawberry
from sqlalchemy import text
from strawberry.fastapi import GraphQLRouter

from ingest.db import engine_from_env

MAX_WELLS = 200
MAX_MONTHS = 120


def clamp(n: int, hi: int) -> int:
    return max(1, min(n, hi))  # LIMIT 0/negative is useless or an SQL error


@strawberry.type
class Production:
    production_month: date
    oil_bbl: float | None
    gas_mcf: float | None
    water_bbl: float | None
    days_on: int | None


def fetch_production(api_number: str, months: int) -> list[Production]:
    with engine_from_env().connect() as c:
        rows = c.execute(
            text("""
            SELECT production_month, oil_bbl, gas_mcf, water_bbl, days_on
            FROM production_monthly WHERE api_number = :a
            ORDER BY production_month DESC LIMIT :m
        """),
            {"a": api_number, "m": clamp(months, MAX_MONTHS)},
        ).mappings()
        return [Production(**r) for r in rows]


@strawberry.type
class Well:
    api_number: str
    well_name: str | None
    county_code: str
    operator: str | None
    spud_date: date | None
    status: str | None
    field_name: str | None
    formation: str | None
    total_depth_ft: int | None
    tvd_ft: int | None
    latitude: float | None
    longitude: float | None

    @strawberry.field
    def production(self, months: int = 12) -> list[Production]:
        # ponytail: one query per well (N+1), fine at <=200 wells; DataLoader if it gets slow
        return fetch_production(self.api_number, months)


WELL_SQL = """
    SELECT w.api_number, w.well_name, w.county_code, o.canonical_name AS operator,
           w.spud_date, w.status, w.field_name, w.formation, w.total_depth_ft, w.tvd_ft,
           w.latitude, w.longitude
    FROM wells w LEFT JOIN operators o ON o.id = w.operator_id
"""


@strawberry.type
class Query:
    @strawberry.field
    def wells(self, county: str, limit: int = 50) -> list[Well]:
        with engine_from_env().connect() as c:
            rows = c.execute(
                text(WELL_SQL + " WHERE w.county_code = :c ORDER BY w.api_number LIMIT :l"),
                {"c": county, "l": clamp(limit, MAX_WELLS)},
            ).mappings()
            return [Well(**r) for r in rows]

    @strawberry.field
    def well(self, api_number: str) -> Well | None:
        with engine_from_env().connect() as c:
            r = c.execute(text(WELL_SQL + " WHERE w.api_number = :a"), {"a": api_number})
            row = r.mappings().first()
        return Well(**row) if row else None

    @strawberry.field
    def production(self, api_number: str, months: int = 12) -> list[Production]:
        return fetch_production(api_number, months)


schema = strawberry.Schema(query=Query)
graphql_app = GraphQLRouter(schema)
