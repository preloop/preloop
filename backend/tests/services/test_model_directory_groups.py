"""Provider groups state their price source and how they are reached."""

from preloop.models import models
from preloop.schemas.ai_model_pricing import AIModelPricingResponse
from preloop.services.model_directory import DirectoryRow, _groups, _price_source


def _row(name: str, connection: str, price: str, route: str = "") -> DirectoryRow:
    return DirectoryRow(
        id=name,
        name=name,
        provider="OpenAI",
        connection=connection,
        ownership="Account",
        price=price,
        route=route,
    )


def test_group_price_follows_its_models() -> None:
    """A group whose models all use the provider catalog says so."""
    [group] = _groups([_row("a", "c1", "catalog"), _row("b", "c1", "catalog")])
    assert group.price == "catalog"


def test_a_local_model_is_not_priced_by_a_person() -> None:
    """The zero of a local model is its own source; a set price stays one."""
    rate = AIModelPricingResponse(ai_model_id="m", source="model_config")
    local = models.AIModel(name="m", provider_name="ollama", meta_data={})
    assert _price_source(local, rate) == "local"
    local.meta_data = {"pricing": {"input_price_per_1k": 0.1}}
    assert _price_source(local, rate) == "model_config"


def test_group_price_is_mixed_when_models_differ() -> None:
    """Different sources across a group's models read as mixed."""
    [group] = _groups([_row("a", "c1", "catalog"), _row("b", "c1", "override")])
    assert group.price == "mixed"


def test_same_named_groups_carry_their_route() -> None:
    """Two connections of one provider differ by how they are reached."""
    groups = _groups(
        [
            _row("a", "c1", "catalog", "Provider address"),
            _row("b", "c2", "catalog", "Custom address"),
        ]
    )
    assert [g.route for g in groups] == ["Provider address", "Custom address"]
