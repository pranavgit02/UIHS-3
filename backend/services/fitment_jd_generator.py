"""One-time GPT-OSS conversion of arbitrary HR JDs into strict fitment JDs.

The normal HR-authored ``job_description`` remains the source of truth.
This service is called lazily only when fitment is requested for a role that
has no stored ``fitment_jd``. The generated JD is stored once and reused.
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from typing import Any

from services.fitment_api_clients import (
    FITMENT_GROQ_REQUEST_SAFETY_LIMIT,
    call_fitment_structured_llm,
    estimate_prompt_tokens,
)
from services.fitment_jd_parser import parse_standardized_jd
from services.skill_matcher import INDEX
from services.skill_normalizer import clean_extracted_text, normalize_term


GENERATION_MAX_TOKENS = int(os.getenv("FITMENT_JD_GENERATION_MAX_TOKENS", "2600"))
AUDIT_MAX_TOKENS = int(os.getenv("FITMENT_JD_AUDIT_MAX_TOKENS", "2600"))
MIN_RESPONSE_TOKENS = 900


class FitmentJDGenerationError(ValueError):
    """Raised when GPT-OSS output cannot be converted into a safe fitment JD."""


_SYSTEM_PROMPT = """You convert a human-written job description into a strict technical fitment specification.
The original HR job description is the ONLY source of truth.

NON-NEGOTIABLE RULES
- Evaluate technical capability only. Ignore years of experience, education, location, salary, notice period, seniority and hiring suitability.
- Do not invent technologies, tools, frameworks, platforms, responsibilities or requirements that are absent from the original JD.
- Mandatory / Required / Must Have / Essential items are REQUIRED.
- Preferred / Good to Have / Nice to Have / Bonus items are PREFERRED.
- If the JD has no explicit priority headings, conservatively infer only direct technical necessities as REQUIRED. Do not invent PREFERRED items.
- Responsibilities are context. Do not blindly convert every responsibility into a scored skill.
- Convert true alternatives such as "Django and/or Flask", "AWS/GCP/Azure" or "Linux or Windows" into a GROUP with Minimum Matches 1.
- Do NOT convert ordinary conjunctions where both capabilities are required into alternative groups. "OOP and Data Structures" means two skills, not alternatives.
- "such as" examples may support an alternative technology group only when the wording clearly accepts those technologies as examples/options.
- Never duplicate the same technical requirement in both required and preferred sections. Required wins.
- Never duplicate the same requirement more than once within a priority.
- Preserve meaningful distinctions. For example, required C++ and preferred C++17 are not automatically duplicates.
- A generic category and a specific technology may both be kept only when the original JD clearly asks for them as separate requirements.
- Main responsibilities are retained only for traceability and are NOT scored by the fitment parser.

Return JSON only with exactly these keys:
{
  "role_summary": "short source-grounded summary",
  "main_responsibilities": ["source-grounded technical responsibility"],
  "required_skills": ["skill"],
  "required_skill_groups": [
    {"name": "group name", "minimum_matches": 1, "accepted_technologies": ["technology"]}
  ],
  "preferred_skills": ["skill"],
  "preferred_skill_groups": [
    {"name": "group name", "minimum_matches": 1, "accepted_technologies": ["technology"]}
  ]
}
Use empty arrays when a section has no items.
"""


_AUDIT_SYSTEM_PROMPT = """You are the independent second-pass auditor for an automatically generated technical fitment JD.
The original HR job description is the only authority.

Audit and CORRECT the proposed specification. Return a complete corrected JSON specification using exactly the same schema.

Check all of these:
- no requirement or technology was invented beyond the original JD;
- no explicit mandatory technical requirement was omitted;
- no explicit preferred technical requirement was incorrectly made required, or vice versa;
- true alternatives are represented as groups instead of several independent mandatory skills;
- normal conjunctions where both skills are required are NOT incorrectly made alternatives;
- the same technical capability is not repeated in required and preferred;
- exact/equivalent duplicates are not repeated within a priority;
- years, education, location, salary, seniority and other non-technical criteria are excluded from scored requirements;
- responsibilities did not create unrelated scored requirements;
- at least one REQUIRED technical requirement exists when the original JD contains any technical requirement.

Do not add reasonable-looking technologies from general knowledge. Correct only from evidence in the original JD.
Return JSON only.
"""


def _safe_max_tokens(system_prompt: str, user_prompt: str, desired: int) -> int:
    prompt_estimate = estimate_prompt_tokens(
        f"SYSTEM:\n{system_prompt}\n\nUSER:\n{user_prompt}"
    )
    available = FITMENT_GROQ_REQUEST_SAFETY_LIMIT - prompt_estimate
    if available < MIN_RESPONSE_TOKENS:
        raise FitmentJDGenerationError(
            "The job description is too large for safe one-pass fitment-JD generation. "
            "Shorten the JD and retry fitment."
        )
    return max(MIN_RESPONSE_TOKENS, min(desired, available))


def _parse_json_object(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FitmentJDGenerationError(
            f"Fitment-JD generator returned invalid JSON: {exc}"
        ) from exc
    if not isinstance(value, dict):
        raise FitmentJDGenerationError("Fitment-JD generator must return a JSON object.")
    return value


def _clean_string(value: Any) -> str:
    if value is None:
        return ""
    return clean_extracted_text(str(value)).strip()


def _clean_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        text = _clean_string(item)
        if text:
            output.append(text)
    return output


def _clean_groups(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    output: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        name = _clean_string(item.get("name"))
        alternatives = _clean_string_list(item.get("accepted_technologies"))
        try:
            minimum = int(item.get("minimum_matches", 1))
        except (TypeError, ValueError):
            minimum = 1
        if not name or not alternatives:
            continue
        minimum = max(1, min(minimum, len(alternatives)))
        output.append(
            {
                "name": name,
                "minimum_matches": minimum,
                "accepted_technologies": alternatives,
            }
        )
    return output


def _canonical(value: str) -> str:
    return INDEX.canonicalize(value) or normalize_term(value)


def _dedupe_strings(items: list[str], blocked: set[str] | None = None) -> tuple[list[str], set[str]]:
    blocked = set(blocked or set())
    seen: set[str] = set()
    output: list[str] = []
    for item in items:
        key = _canonical(item)
        if not key or key in blocked or key in seen:
            continue
        seen.add(key)
        output.append(item)
    return output, seen


def _dedupe_groups(
    groups: list[dict[str, Any]],
    *,
    blocked_names: set[str] | None = None,
    blocked_alternatives: set[str] | None = None,
) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    blocked_names = set(blocked_names or set())
    blocked_alternatives = set(blocked_alternatives or set())
    seen_names: set[str] = set()
    claimed_alternatives: set[str] = set()
    output: list[dict[str, Any]] = []

    for raw_group in groups:
        name_key = _canonical(raw_group["name"])
        if not name_key or name_key in blocked_names or name_key in seen_names:
            continue

        alternatives: list[str] = []
        alt_seen: set[str] = set()
        for alternative in raw_group["accepted_technologies"]:
            key = _canonical(alternative)
            if not key or key in blocked_alternatives or key in alt_seen:
                continue
            alt_seen.add(key)
            alternatives.append(alternative)

        minimum = int(raw_group.get("minimum_matches", 1))
        if not alternatives or minimum > len(alternatives):
            continue

        seen_names.add(name_key)
        claimed_alternatives.update(alt_seen)
        output.append(
            {
                "name": raw_group["name"],
                "minimum_matches": minimum,
                "accepted_technologies": alternatives,
            }
        )

    return output, seen_names, claimed_alternatives


def _sanitize_spec(raw: dict[str, Any]) -> dict[str, Any]:
    spec = {
        "role_summary": _clean_string(raw.get("role_summary")),
        "main_responsibilities": _clean_string_list(raw.get("main_responsibilities")),
        "required_skills": _clean_string_list(raw.get("required_skills")),
        "required_skill_groups": _clean_groups(raw.get("required_skill_groups")),
        "preferred_skills": _clean_string_list(raw.get("preferred_skills")),
        "preferred_skill_groups": _clean_groups(raw.get("preferred_skill_groups")),
    }

    # De-duplicate each bucket first without changing group semantics. In
    # particular, never "fix" Django-or-Flask by deleting one alternative and
    # turning the group into a different requirement.
    required_skills, _ = _dedupe_strings(spec["required_skills"])
    required_groups, _, _ = _dedupe_groups(spec["required_skill_groups"])
    preferred_skills, _ = _dedupe_strings(spec["preferred_skills"])
    preferred_groups, _, _ = _dedupe_groups(spec["preferred_skill_groups"])

    # If an LLM accidentally emits both an atomic skill and a true alternative
    # group containing that same skill at the SAME priority, keep the group.
    # The group preserves the source meaning (for example Django and/or Flask),
    # whereas keeping the atomic skill would incorrectly make Django mandatory.
    required_group_alternatives = {
        _canonical(alt)
        for group in required_groups
        if len(group["accepted_technologies"]) >= 2
        for alt in group["accepted_technologies"]
    }
    required_skills = [
        skill for skill in required_skills
        if _canonical(skill) not in required_group_alternatives
    ]

    required_skill_keys = {_canonical(item) for item in required_skills}
    required_group_names = {_canonical(group["name"]) for group in required_groups}

    # Remove cross-priority duplicate GROUPS before using preferred groups to
    # de-duplicate preferred atomic skills. Otherwise a duplicate preferred
    # Cloud Platform group could wrongly delete a legitimate "AWS preferred"
    # distinction and then be dropped itself.
    candidate_preferred_groups: list[dict[str, Any]] = []
    seen_preferred_group_names: set[str] = set()
    for group in preferred_groups:
        group_name = _canonical(group["name"])
        if (
            not group_name
            or group_name in required_group_names
            or group_name in required_skill_keys
            or group_name in seen_preferred_group_names
        ):
            continue
        seen_preferred_group_names.add(group_name)
        candidate_preferred_groups.append(group)

    preferred_group_alternatives = {
        _canonical(alt)
        for group in candidate_preferred_groups
        if len(group["accepted_technologies"]) >= 2
        for alt in group["accepted_technologies"]
    }
    preferred_skills = [
        skill for skill in preferred_skills
        if _canonical(skill) not in preferred_group_alternatives
    ]

    # Cross-priority exact/equivalent duplicates: REQUIRED wins. A technology
    # that is merely one ALTERNATIVE of a required group is NOT automatically
    # removed from preferred; "any cloud required, AWS preferred" is a valid
    # distinction and must be preserved.
    required_atomic_claims = required_skill_keys | required_group_names
    preferred_skills = [
        skill for skill in preferred_skills
        if _canonical(skill) not in required_atomic_claims
    ]

    cleaned_preferred_groups: list[dict[str, Any]] = []
    for group in candidate_preferred_groups:
        alt_keys = {_canonical(alt) for alt in group["accepted_technologies"]}
        # If a preferred min-1 group contains a skill that is already an
        # explicit REQUIRED atomic requirement, the preferred group would be
        # automatically satisfied for every valid required match. Drop the
        # entire redundant group instead of deleting that alternative and
        # silently changing the group meaning.
        if int(group.get("minimum_matches", 1)) == 1 and alt_keys & required_skill_keys:
            continue
        cleaned_preferred_groups.append(group)

    spec["required_skills"] = required_skills
    spec["required_skill_groups"] = required_groups
    spec["preferred_skills"] = preferred_skills
    spec["preferred_skill_groups"] = cleaned_preferred_groups

    # De-duplicate responsibilities as plain normalized text. They never enter
    # the score denominator, but keeping them clean makes the generated JD easy
    # to inspect in MongoDB if needed.
    responsibilities: list[str] = []
    seen_resp: set[str] = set()
    for item in spec["main_responsibilities"]:
        key = normalize_term(item)
        if key and key not in seen_resp:
            seen_resp.add(key)
            responsibilities.append(item)
    spec["main_responsibilities"] = responsibilities

    return spec


def _render_standardized_jd(role_name: str, spec: dict[str, Any]) -> str:
    title = _clean_string(role_name) or "ROLE"
    lines: list[str] = [f"{title.upper()} — STANDARDIZED JOB DESCRIPTION"]

    if spec.get("role_summary"):
        lines.extend(["", "ROLE SUMMARY", "", spec["role_summary"]])

    responsibilities = spec.get("main_responsibilities") or []
    if responsibilities:
        lines.extend(["", "MAIN RESPONSIBILITIES", ""])
        lines.extend(f"* {item}" for item in responsibilities)

    required_skills = spec.get("required_skills") or []
    if required_skills:
        lines.extend(["", "REQUIRED SKILLS", ""])
        lines.extend(f"{index}. {skill}" for index, skill in enumerate(required_skills, start=1))

    required_groups = spec.get("required_skill_groups") or []
    if required_groups:
        lines.extend(["", "REQUIRED SKILL GROUPS", ""])
        for group_index, group in enumerate(required_groups):
            if group_index:
                lines.append("")
            lines.extend(
                [
                    f"GROUP: {group['name']}",
                    f"Minimum Matches: {group['minimum_matches']}",
                    "",
                    "Accepted Technologies:",
                    "",
                ]
            )
            lines.extend(f"* {item}" for item in group["accepted_technologies"])

    preferred_skills = spec.get("preferred_skills") or []
    if preferred_skills:
        lines.extend(["", "PREFERRED SKILLS", ""])
        lines.extend(f"{index}. {skill}" for index, skill in enumerate(preferred_skills, start=1))

    preferred_groups = spec.get("preferred_skill_groups") or []
    if preferred_groups:
        lines.extend(["", "PREFERRED SKILL GROUPS", ""])
        for group_index, group in enumerate(preferred_groups):
            if group_index:
                lines.append("")
            lines.extend(
                [
                    f"GROUP: {group['name']}",
                    f"Minimum Matches: {group['minimum_matches']}",
                    "",
                    "Accepted Technologies:",
                    "",
                ]
            )
            lines.extend(f"* {item}" for item in group["accepted_technologies"])

    return "\n".join(lines).strip() + "\n"


def _python_validation_issue(jd_text: str) -> str:
    try:
        parse_standardized_jd(jd_text)
        return "none"
    except ValueError as exc:
        return str(exc)


def generate_fitment_jd(role_name: str, job_description: str) -> str:
    """Generate, audit, validate and return one strict fitment JD.

    No MongoDB write happens in this function. The caller stores the returned JD
    only after this complete two-pass pipeline succeeds.
    """
    original_jd = clean_extracted_text(job_description or "")
    if not original_jd:
        raise FitmentJDGenerationError("The role has no usable job description.")

    first_user_prompt = f"""ROLE NAME\n{role_name}\n\nORIGINAL HR JOB DESCRIPTION\n{original_jd}\n\nCreate the initial fitment specification now."""
    first_max_tokens = _safe_max_tokens(
        _SYSTEM_PROMPT, first_user_prompt, GENERATION_MAX_TOKENS
    )
    first_raw = call_fitment_structured_llm(
        _SYSTEM_PROMPT,
        first_user_prompt,
        first_max_tokens,
    )
    first_spec = _sanitize_spec(_parse_json_object(first_raw))
    first_jd = _render_standardized_jd(role_name, first_spec)
    first_issue = _python_validation_issue(first_jd)

    audit_payload = json.dumps(first_spec, ensure_ascii=False, indent=2)
    audit_user_prompt = f"""ROLE NAME\n{role_name}\n\nORIGINAL HR JOB DESCRIPTION\n{original_jd}\n\nPROPOSED FITMENT SPECIFICATION\n{audit_payload}\n\nPYTHON STRUCTURAL VALIDATION RESULT\n{first_issue}\n\nAudit and return the complete corrected specification."""
    audit_max_tokens = _safe_max_tokens(
        _AUDIT_SYSTEM_PROMPT, audit_user_prompt, AUDIT_MAX_TOKENS
    )
    audited_raw = call_fitment_structured_llm(
        _AUDIT_SYSTEM_PROMPT,
        audit_user_prompt,
        audit_max_tokens,
    )
    final_spec = _sanitize_spec(_parse_json_object(audited_raw))
    final_jd = _render_standardized_jd(role_name, final_spec)

    # Strict parser is the final gate. It verifies the exact format, duplicate
    # requirement IDs/names, group syntax/minimums and presence of required
    # scored requirements.
    try:
        parse_standardized_jd(final_jd)
    except ValueError as exc:
        raise FitmentJDGenerationError(
            f"Generated fitment JD failed final Python validation: {exc}"
        ) from exc

    return final_jd


__all__ = [
    "FitmentJDGenerationError",
    "generate_fitment_jd",
]
