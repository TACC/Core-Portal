"""Keyword normalization shared by schema.org `keywords`, the keywords meta tag and DataCite `subjects`.

Stored as a comma-separated string (free-text field) or a list (DPMP's "tags" field, whose entries may have stray
whitespace).
"""


def normalize_keywords(keywords: str | list[str] | None) -> list[str]:
    """Keywords as trimmed, non-empty strings; strings are split on ","."""

    keywords = keywords or []
    if isinstance(keywords, str):
        keywords = keywords.split(",")
    return [keyword.strip() for keyword in keywords if keyword.strip()]
