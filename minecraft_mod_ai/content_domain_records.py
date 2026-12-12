"""Normalize the bounded content-domain response at the host boundary."""
from typing import Any

from .template_errors import TemplateBlocked

def _normalize_content_domain_records(
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for record in records:
        raw = record.get("domains")
        if not isinstance(raw, list):
            raise TemplateBlocked("TEMPLATE_CONTENT_DOMAINS_REQUIRED")
        domains = list(
            dict.fromkeys(
                value
                for value in raw
                if isinstance(value, str) and value.strip()
            )
        )
        if not domains:
            raise TemplateBlocked("TEMPLATE_CONTENT_DOMAINS_REQUIRED")
        normalized.append({**record, "domains": domains})
    return normalized


