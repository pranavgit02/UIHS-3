"""Strict parser for standardized fitment JDs."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from services.skill_normalizer import clean_extracted_text, normalize_term


@dataclass(frozen=True)
class Requirement:
    requirement_id: str
    name: str
    priority: str  # required | preferred
    kind: str  # skill | group
    alternatives: tuple[str, ...] = ()
    minimum_matches: int = 1

    @property
    def canonical_name(self) -> str:
        return normalize_term(self.name)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ParsedJD:
    title: str
    requirements: tuple[Requirement, ...]

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "requirements": [item.to_dict() for item in self.requirements],
        }


_SECTION_HEADERS = {
    "REQUIRED SKILLS": ("required", "skills"),
    "PREFERRED SKILLS": ("preferred", "skills"),
    "REQUIRED SKILL GROUPS": ("required", "groups"),
    "PREFERRED SKILL GROUPS": ("preferred", "groups"),
}


def _strip_list_marker(line: str) -> str:
    return re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()


def _slug(value: str) -> str:
    slug = normalize_term(value).replace(" ", "_")
    return slug or "requirement"


def parse_standardized_jd(jd_text: str) -> ParsedJD:
    text = clean_extracted_text(jd_text)
    if not text:
        raise ValueError("JD text is empty.")

    lines = [line.strip() for line in text.splitlines()]
    title = next((line for line in lines if line), "Standardized Job Description")

    section: tuple[str, str] | None = None
    requirements: list[Requirement] = []
    current_group: dict | None = None
    accepting_alternatives = False

    def commit_group() -> None:
        nonlocal current_group, accepting_alternatives
        if current_group is None:
            return
        alternatives = tuple(current_group["alternatives"])
        minimum = int(current_group["minimum_matches"])
        if not alternatives:
            raise ValueError(f"Skill group '{current_group['name']}' has no alternatives.")
        if minimum < 1 or minimum > len(alternatives):
            raise ValueError(
                f"Skill group '{current_group['name']}' has invalid Minimum Matches: {minimum}."
            )
        requirements.append(
            Requirement(
                requirement_id=f"{current_group['priority']}_group_{_slug(current_group['name'])}",
                name=current_group["name"],
                priority=current_group["priority"],
                kind="group",
                alternatives=alternatives,
                minimum_matches=minimum,
            )
        )
        current_group = None
        accepting_alternatives = False

    for raw_line in lines:
        if not raw_line:
            continue

        upper = raw_line.upper().rstrip(":").strip()
        if upper in _SECTION_HEADERS:
            commit_group()
            section = _SECTION_HEADERS[upper]
            continue

        if section is None:
            continue

        priority, section_kind = section

        if section_kind == "skills":
            skill = _strip_list_marker(raw_line)
            if not skill or skill.upper() in _SECTION_HEADERS:
                continue
            if raw_line.upper().startswith(("GROUP:", "MINIMUM MATCHES:", "ACCEPTED TECHNOLOGIES:")):
                raise ValueError(f"Group syntax found inside {upper}.")
            requirements.append(
                Requirement(
                    requirement_id=f"{priority}_skill_{_slug(skill)}",
                    name=skill,
                    priority=priority,
                    kind="skill",
                )
            )
            continue

        if raw_line.upper().startswith("GROUP:"):
            commit_group()
            name = raw_line.split(":", 1)[1].strip()
            if not name:
                raise ValueError("A GROUP line is missing its group name.")
            current_group = {
                "name": name,
                "priority": priority,
                "minimum_matches": 1,
                "alternatives": [],
            }
            continue

        if current_group is None:
            # Ignore explanatory prose in group sections, but reject bullet items
            # because they probably indicate a malformed group.
            if re.match(r"^\s*(?:[-*•]|\d+[.)])", raw_line):
                raise ValueError(f"Alternative listed before GROUP: {raw_line}")
            continue

        if raw_line.upper().startswith("MINIMUM MATCHES:"):
            value = raw_line.split(":", 1)[1].strip()
            if not value.isdigit():
                raise ValueError(f"Invalid Minimum Matches value: {value}")
            current_group["minimum_matches"] = int(value)
            continue

        if raw_line.upper().startswith("ACCEPTED TECHNOLOGIES:"):
            accepting_alternatives = True
            continue

        if accepting_alternatives:
            alternative = _strip_list_marker(raw_line)
            if alternative:
                current_group["alternatives"].append(alternative)

    commit_group()

    if not requirements:
        raise ValueError(
            "No scored requirements were found. Use REQUIRED SKILLS, PREFERRED SKILLS, "
            "REQUIRED SKILL GROUPS, or PREFERRED SKILL GROUPS headings."
        )

    ids = [item.requirement_id for item in requirements]
    if len(ids) != len(set(ids)):
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        raise ValueError(f"Duplicate JD requirements: {duplicates}")

    canonical_names: dict[str, str] = {}
    for item in requirements:
        key = item.canonical_name
        if key in canonical_names:
            raise ValueError(
                f"Requirement '{item.name}' duplicates '{canonical_names[key]}'. "
                "Every scored requirement must appear once."
            )
        canonical_names[key] = item.name

    if not any(item.priority == "required" for item in requirements):
        raise ValueError("The standardized JD must contain at least one required requirement.")

    return ParsedJD(title=title, requirements=tuple(requirements))
