"""Search partners through a governed read. Requires a live Odoo to do more than print.

Run: ``uv run python examples/search_partners.py``

Environment: ``ODOO_URL``, ``ODOO_DB``, ``ODOO_USER``, and ``ODOO_API_KEY``
(or ``ODOO_API_KEY_FILE``).
"""

import asyncio
import os
from datetime import timedelta

from id42_work import (
    ActorAuthority,
    AutonomyLevel,
    CapabilityRegistry,
    ExecutionContext,
    MemoryStorage,
    Policy,
    StaticPolicyResolver,
    Work,
    WorkRegistry,
    WorkRunner,
)
from pydantic import BaseModel

from id42_work_odoo import SEARCH_READ, OdooConfig, OdooProvider


class Query(BaseModel):
    name: str


class Found(BaseModel):
    count: int


class SearchPartners:
    async def execute(self, input_data: Query, context: ExecutionContext) -> Found:
        payload = await context.invoke(
            SEARCH_READ,
            action_id="read-partners",
            params={
                "model": "res.partner",
                "domain": [["name", "ilike", input_data.name]],
                "fields": ["name"],
                "limit": 20,
            },
        )
        assert isinstance(payload, dict)
        records = payload["records"]
        assert isinstance(records, list)
        return Found(count=len(records))


async def main() -> None:
    if not os.environ.get("ODOO_URL"):
        print("Set ODOO_URL, ODOO_DB, ODOO_USER and ODOO_API_KEY to query Odoo.")
        return
    provider = OdooProvider(
        OdooConfig.from_env(),
        read_models=["res.partner"],
        write_models=[],
        read_fields={"res.partner": ["name"]},
    )
    work = Work(
        id="odoo_partner_search",
        version="1.0.0",
        name="Search partners",
        input_schema=Query,
        output_schema=Found,
        required_capabilities=frozenset({SEARCH_READ}),
    )
    registry = WorkRegistry()
    registry.register(work, executor=SearchPartners())
    policy = Policy(
        id="partner_search",
        version="1.0.0",
        autonomy=AutonomyLevel.AUTONOMOUS,
        allowed_capabilities=frozenset({SEARCH_READ}),
    )
    capabilities = CapabilityRegistry()
    capabilities.add(provider)
    authority = ActorAuthority("odoo-example")
    runner = WorkRunner(
        registry=registry,
        policies=StaticPolicyResolver({("odoo_partner_search", "1.0.0"): policy}),
        capabilities=capabilities,
        actor_authority=authority,
        storage=MemoryStorage(),
    )
    actor = authority.issue(actor_id="user:ada", grants={SEARCH_READ}, ttl=timedelta(minutes=5))
    execution = await runner.run(
        work_id="odoo_partner_search",
        version="1.0.0",
        input_data={"name": "Acme"},
        actor=actor,
    )
    outcome = execution.raise_for_status()
    print(f"status: {execution.status.value}")
    print(f"output: {outcome.output.model_dump()}")


if __name__ == "__main__":
    asyncio.run(main())
