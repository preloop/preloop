"""Provider groups state their price source and how they are reached."""

from preloop.services.model_directory import DirectoryRow, _groups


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
