"""FADNA Phase 1: pure shared product mapping resolver (NO database/network I/O).

Use AFTER ERP raw validation, BEFORE product-wise reporting. This module deliberately
never drops records and never guesses on ambiguous matches. Integrate into import
and admin APIs only after schema/source-key review and dry-run reconciliation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping


def normalize(value: Any) -> str:
    """Token-safe normalization: uppercase, remove punctuation, normalize spaces."""
    return " ".join(re.findall(r"[A-Z0-9]+", str(value or "").upper()))


def phrase_in_name(name: str, phrase: str) -> bool:
    """Match complete word sequences; 'TEA' does not match 'STEAM'."""
    words = normalize(name).split()
    sought = normalize(phrase).split()
    return bool(sought) and any(words[i:i + len(sought)] == sought for i in range(len(words) - len(sought) + 1))


@dataclass(frozen=True)
class Rule:
    id: str
    product_key: str
    rule_type: str                 # CODE / TAGS / OVERRIDE
    source_system: str = "*"
    product_code: str = ""
    product_name: str = ""
    tag_groups: tuple[tuple[str, ...], ...] = ()  # AND of OR groups
    excluded_tags: tuple[str, ...] = ()
    priority: int = 100
    version: int = 1
    active: bool = True

    @classmethod
    def from_dict(cls, entry: Mapping[str, Any]) -> "Rule":
        groups = entry.get("tag_groups") or []
        excluded = entry.get("excluded_tags") or []
        if not isinstance(groups, (tuple, list)) or not isinstance(excluded, (tuple, list)):
            raise ValueError("tag_groups/excluded_tags must be arrays")
        tag_groups = tuple(tuple(str(s) for s in group) for group in groups)
        if any(not group or any(not normalize(s) for s in group) for group in tag_groups):
            raise ValueError("Each OR tag group must contain nonempty phrases")
        excludes = tuple(str(s) for s in excluded)
        if any(not normalize(s) for s in excludes):
            raise ValueError("Excluded tags must be nonempty")
        result = cls(
            id=str(entry.get("id", "")),
            product_key=str(entry.get("product_key", entry.get("target_category", ""))),
            rule_type=str(entry.get("rule_type", "TAGS")).upper(),
            source_system=str(entry.get("source_system", "*")),
            product_code=str(entry.get("erp_product_code", entry.get("product_code", "")) or ""),
            product_name=str(entry.get("erp_product_name", entry.get("product_name", "")) or ""),
            tag_groups=tag_groups,
            excluded_tags=excludes,
            priority=int(entry.get("priority", 100)),
            version=int(entry.get("version", 1)),
            active=bool(entry.get("is_active", entry.get("active", True))),
        )
        if not result.id or not result.product_key or result.rule_type not in {"CODE", "TAGS", "OVERRIDE"}:
            raise ValueError("Invalid rule ID/product/rule type")
        if result.rule_type == "CODE" and not normalize(result.product_code):
            raise ValueError("CODE rule missing code")
        if result.rule_type == "TAGS" and not tag_groups:
            raise ValueError("TAGS rule missing tag_groups")
        if result.rule_type == "OVERRIDE" and not normalize(result.product_name):
            raise ValueError("OVERRIDE rule missing product name")
        return result


@dataclass(frozen=True)
class Resolution:
    status: str                    # MAPPED / UNMAPPED / REVIEW_REQUIRED
    product_key: str | None = None
    rule_id: str | None = None
    rule_version: int | None = None
    reason: str = ""
    matched_rule_ids: tuple[str, ...] = ()


def _matches(rule: Rule, source: str, code: str, name: str) -> bool:
    if rule.source_system.strip() != "*" and normalize(rule.source_system) != normalize(source):
        return False
    if any(phrase_in_name(name, x) for x in rule.excluded_tags):
        return False
    if rule.rule_type == "CODE":
        return bool(normalize(code)) and normalize(code) == normalize(rule.product_code)
    if rule.rule_type == "OVERRIDE":
        # Specific identity; optionally scope by code as well.
        return normalize(name) == normalize(rule.product_name) and (
            not rule.product_code or normalize(code) == normalize(rule.product_code)
        )
    return all(any(phrase_in_name(name, alias) for alias in group) for group in rule.tag_groups)


def resolve_product(source_system: str, product_code: str | None, product_name: str | None,
                    rules: Iterable[Rule]) -> Resolution:
    """Fail-closed: top precedence matching rules must agree on one product.

    Order: explicit OVERRIDE -> CODE -> TAGS. Priority breaks ties only among
    rules mapping to the SAME product. Conflicting matches are flagged for review.
    A CODE and TAG rule pointing to different products also triggers review.
    """
    source, code, name = source_system or "", product_code or "", product_name or ""
    if not normalize(code) and not normalize(name):
        return Resolution("UNMAPPED", reason="No product code or name")
    matches = [rule for rule in rules if rule.active and _matches(rule, source, code, name)]
    if not matches:
        return Resolution("UNMAPPED", reason="No approved rule matched")
    products = {m.product_key for m in matches}
    if len(products) > 1:
        return Resolution("REVIEW_REQUIRED", reason="Conflicting approved product rules",
                          matched_rule_ids=tuple(sorted(m.id for m in matches)))
    precedence = {"OVERRIDE": 0, "CODE": 1, "TAGS": 2}
    chosen = min(matches, key=lambda x: (precedence[x.rule_type], x.priority, x.id))
    return Resolution("MAPPED", product_key=chosen.product_key, rule_id=chosen.id,
                      rule_version=chosen.version,
                      matched_rule_ids=tuple(sorted(m.id for m in matches)))


def legacy_rules_to_draft(config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Convert legacy AND keyword rules to drafts; NOT safe to auto-activate.

    Legacy 'excluded_product_names' are global exclusions requiring separate
    review, not silently transferred into each rule.
    """
    drafts = []
    for i, rule in enumerate(config.get("rules", []), start=1):
        drafts.append({
            "id": f"legacy-draft-{i}",
            "product_key": rule["target_category"],
            "rule_type": "TAGS",
            "tag_groups": [[tag] for tag in rule["keywords"]],
            "excluded_tags": [],
            "priority": 100,
            "is_active": False,
        })
    return drafts
