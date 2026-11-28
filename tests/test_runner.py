"""The provider is a CapabilityProvider the SDK can register and run."""

from datetime import timedelta

from id42_work import (
    ActorAuthority,
    AutonomyLevel,
    CapabilityRegistry,
    ExecutionContext,
    ExecutionStatus,
    MemoryStorage,
    Policy,
    StaticPolicyResolver,
    Work,
    WorkRegistry,
    WorkRunner,
)
from pydantic import BaseModel
from tests.fake_odoo import FakeOdoo

from id42_work_odoo import CREATE, SEARCH_READ, OdooConfig, OdooProvider


class Query(BaseModel):
    name: str


class Found(BaseModel):
    count: int


class Draft(BaseModel):
    name: str


class Created(BaseModel):
    partner_id: int


class Search:
    async def execute(self, input_data: Query, context: ExecutionContext) -> Found:
        payload = await context.invoke(
            SEARCH_READ,
            action_id="search",
            params={
                "model": "res.partner",
                "domain": [["name", "=", input_data.name]],
                "fields": ["name"],
            },
        )
        assert isinstance(payload, dict)
        records = payload["records"]
        assert isinstance(records, list)
        return Found(count=len(records))


class CreatePartner:
    async def execute(self, input_data: Draft, context: ExecutionContext) -> Created:
        payload = await context.invoke(
            CREATE,
            action_id="create",
            params={"model": "res.partner", "values": {"name": input_data.name}},
        )
        assert isinstance(payload, dict)
        ids = payload["ids"]
        assert isinstance(ids, list)
        first = ids[0]
        assert isinstance(first, int)
        return Created(partner_id=first)


def _runner(
    provider: OdooProvider, work: Work, executor: object, policy: Policy
) -> tuple[WorkRunner, ActorAuthority]:
    registry = WorkRegistry()
    registry.register(work, executor=executor)  # type: ignore[arg-type]
    capabilities = CapabilityRegistry()
    capabilities.add(provider)
    authority = ActorAuthority("odoo-tests")
    runner = WorkRunner(
        registry=registry,
        policies=StaticPolicyResolver({(work.id, work.version): policy}),
        capabilities=capabilities,
        actor_authority=authority,
        storage=MemoryStorage(),
    )
    return runner, authority


async def test_an_autonomous_read_runs_to_completion() -> None:
    fake = FakeOdoo()
    fake.records["res.partner"] = {1: {"id": 1, "name": "Acme"}}
    provider = OdooProvider(
        OdooConfig(url="https://odoo.example.com", database="acme", user="id42", api_key="k"),
        read_models=["res.partner"],
        write_models=[],
        read_fields={"res.partner": ["name"]},
        transport=fake,
    )
    work = Work(
        id="search_partners",
        version="1.0.0",
        name="Search partners",
        input_schema=Query,
        output_schema=Found,
        required_capabilities=frozenset({SEARCH_READ}),
    )
    policy = Policy(
        id="reads",
        version="1.0.0",
        autonomy=AutonomyLevel.AUTONOMOUS,
        allowed_capabilities=frozenset({SEARCH_READ}),
    )
    runner, authority = _runner(provider, work, Search(), policy)
    actor = authority.issue(actor_id="user:ada", grants={SEARCH_READ}, ttl=timedelta(minutes=5))
    execution = await runner.run(
        work_id=work.id, version=work.version, input_data={"name": "Acme"}, actor=actor
    )
    outcome = execution.raise_for_status()
    assert execution.status is ExecutionStatus.COMPLETED
    assert outcome.output.model_dump() == {"count": 1}


async def test_a_supervised_create_waits_before_calling_odoo() -> None:
    fake = FakeOdoo()
    provider = OdooProvider(
        OdooConfig(url="https://odoo.example.com", database="acme", user="id42", api_key="k"),
        read_models=[],
        write_models=["res.partner"],
        transport=fake,
    )
    work = Work(
        id="create_partner",
        version="1.0.0",
        name="Create a partner",
        input_schema=Draft,
        output_schema=Created,
        required_capabilities=frozenset({CREATE}),
    )
    policy = Policy(
        id="writes",
        version="1.0.0",
        autonomy=AutonomyLevel.SUPERVISED,
        allowed_capabilities=frozenset({CREATE}),
    )
    runner, authority = _runner(provider, work, CreatePartner(), policy)
    actor = authority.issue(actor_id="user:ada", grants={CREATE}, ttl=timedelta(minutes=5))
    execution = await runner.run(
        work_id=work.id,
        version=work.version,
        input_data={"name": "Acme"},
        actor=actor,
        idempotency_key="create-acme",
    )
    assert execution.status is ExecutionStatus.WAITING_APPROVAL
    assert fake.calls == []
    assert fake.authenticated is False
