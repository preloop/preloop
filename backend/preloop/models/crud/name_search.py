"""Literal name matching for the console's permitted object lists."""

from typing import Any

from sqlalchemy import func, literal_column
from sqlalchemy.sql import ColumnExpressionArgument


class NameSearch:
    """Keep the count, first page and later pages on the same display names."""

    def __init__(self, column: ColumnExpressionArgument[Any], text: str) -> None:
        """Match the Unicode form and whitespace normalization used by Find.

        Args:
            column: Display name or title on the already scoped query.
            text: Normalized search text from the launcher.
        """
        normalized = func.normalize(column, literal_column("NFKC"))
        name = func.btrim(func.regexp_replace(normalized, r"\s+", " ", "g"))
        self.matches = name.icontains(text, autoescape=True)
        self.exact_first = (func.lower(name) == func.lower(text)).desc()
