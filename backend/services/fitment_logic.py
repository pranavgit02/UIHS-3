"""Requirement-first technical fitment scorer with multi-pass LLM verification."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from typing import Any

from services.fitment_api_clients import (
    build_final_resolution_prompt,
    build_first_pass_prompt,
    build_negative_audit_prompt,
    build_positive_validation_prompt,
    call_fitment_llm,
    get_llm_call_log,
    request_budget,
    reset_llm_call_log,
    verification_max_tokens,
)
from services.fitment_jd_parser import ParsedJD, parse_standardized_jd
from services.skill_matcher import DeterministicSkillMatcher, MatchDecision
from services.skill_normalizer import clean_extracted_text


REQUIRED_SECTION_WEIGHT = 0.80
PREFERRED_SECTION_WEIGHT = 0.20
MAX_FITMENT_SCORE = 94.0
SCORING_METHOD = "fixed_jd_requirement_coverage_multi_pass_v2"

MAX_RESUME_BLOCK_CHARACTERS = 600
MAX_EVIDENCE_BLOCKS_PER_MATCH = 4
UNRESOLVED_REQUIREMENT_BATCH_SIZE = int(
    os.getenv("FITMENT_UNRESOLVED_REQUIREMENT_BATCH_SIZE", "5")
)
LLM_OMISSION_RECOVERY_ATTEMPTS = int(
    os.getenv("FITMENT_LLM_OMISSION_RECOVERY_ATTEMPTS", "2")
)

if not 1 <= UNRESOLVED_REQUIREMENT_BATCH_SIZE <= 10:
    raise ValueError("FITMENT_UNRESOLVED_REQUIREMENT_BATCH_SIZE must be between 1 and 10.")
if not 1 <= LLM_OMISSION_RECOVERY_ATTEMPTS <= 3:
    raise ValueError("FITMENT_LLM_OMISSION_RECOVERY_ATTEMPTS must be between 1 and 3.")


class LLMVerificationError(RuntimeError):
    """Raised when an LLM response cannot be safely validated."""


def _split_long_line(
    line: str,
    max_characters: int = MAX_RESUME_BLOCK_CHARACTERS,
) -> list[str]:
    line = line.strip()
    if not line:
        return []
    if len(line) <= max_characters:
        return [line]

    words = line.split()
    parts: list[str] = []
    current_words: list[str] = []
    current_length = 0

    for word in words:
        added = len(word) if not current_words else len(word) + 1
        if current_words and current_length + added > max_characters:
            parts.append(" ".join(current_words))
            current_words = [word]
            current_length = len(word)
        else:
            current_words.append(word)
            current_length += added

    if current_words:
        parts.append(" ".join(current_words))
    return parts


def _number_complete_resume(resume_text: str) -> tuple[list[list[str]], dict[str, str]]:
    cleaned = clean_extracted_text(resume_text)
    numbered_rows: list[list[str]] = []
    block_map: dict[str, str] = {}

    for line in cleaned.splitlines():
        for part in _split_long_line(line):
            block_id = f"B{len(numbered_rows) + 1}"
            numbered_rows.append([block_id, part])
            block_map[block_id] = part

    if not numbered_rows:
        raise ValueError("Resume text contains no usable blocks after normalization.")
    return numbered_rows, block_map


def _batched(items: list[Any], size: int) -> Iterable[list[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _requirement_row(short_id: str, decision: MatchDecision) -> list[Any]:
    if decision.kind == "group":
        return [
            short_id,
            "G",
            decision.skill,
            decision.minimum_matches,
            list(decision.alternatives),
        ]
    return [short_id, "S", decision.skill]


def _build_unresolved_index(
    unresolved: list[MatchDecision],
) -> tuple[
    dict[str, MatchDecision],
    dict[str, list[Any]],
    dict[str, str],
]:
    by_short_id: dict[str, MatchDecision] = {}
    rows: dict[str, list[Any]] = {}
    short_to_requirement_id: dict[str, str] = {}

    for index, decision in enumerate(unresolved, start=1):
        short_id = f"Q{index}"
        by_short_id[short_id] = decision
        rows[short_id] = _requirement_row(short_id, decision)
        short_to_requirement_id[short_id] = decision.requirement_id

    return by_short_id, rows, short_to_requirement_id


def _parse_llm_json(raw_output: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw_output, dict):
        return raw_output
    try:
        parsed = json.loads(raw_output)
    except json.JSONDecodeError as exc:
        raise LLMVerificationError(f"LLM returned invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMVerificationError("LLM response must be a JSON object.")
    return parsed


def _validate_llm_results(
    parsed: dict[str, Any],
    expected_ids: list[str],
    block_map: dict[str, str],
    *,
    require_all: bool = True,
) -> dict[str, tuple[str, list[str]]]:
    results = parsed.get("r")
    if not isinstance(results, list):
        raise LLMVerificationError("LLM JSON must contain an 'r' list.")

    expected = set(expected_ids)
    validated: dict[str, tuple[str, list[str]]] = {}

    for result in results:
        if not isinstance(result, list) or len(result) != 3:
            raise LLMVerificationError(
                "Every result must be [Q-id, M-or-N, evidence-block-id-list]."
            )

        short_id = str(result[0]).strip()
        status = str(result[1]).strip().upper()
        raw_evidence_ids = result[2]

        if short_id not in expected:
            raise LLMVerificationError(f"LLM returned unknown Q-id: {short_id!r}")
        if short_id in validated:
            raise LLMVerificationError(f"LLM returned duplicate Q-id: {short_id}")
        if status not in {"M", "N"}:
            raise LLMVerificationError(
                f"Invalid decision for {short_id}: {status!r}"
            )
        if not isinstance(raw_evidence_ids, list):
            raise LLMVerificationError(
                f"Evidence for {short_id} must be a JSON list."
            )

        evidence_ids: list[str] = []
        for raw_block_id in raw_evidence_ids:
            block_id = str(raw_block_id).strip()
            if not block_id:
                raise LLMVerificationError(
                    f"Blank evidence block ID returned for {short_id}."
                )
            if block_id not in block_map:
                raise LLMVerificationError(
                    f"Unknown evidence block ID for {short_id}: {block_id}"
                )
            if block_id not in evidence_ids:
                evidence_ids.append(block_id)

        if status == "M":
            if not evidence_ids:
                raise LLMVerificationError(
                    f"Matched result has no evidence blocks: {short_id}"
                )
            if len(evidence_ids) > MAX_EVIDENCE_BLOCKS_PER_MATCH:
                raise LLMVerificationError(
                    f"Matched result returned more than {MAX_EVIDENCE_BLOCKS_PER_MATCH} "
                    f"evidence blocks: {short_id}"
                )
        elif evidence_ids:
            raise LLMVerificationError(
                f"Not-matched result contains evidence blocks: {short_id}"
            )

        validated[short_id] = (status, evidence_ids)

    missing = [short_id for short_id in expected_ids if short_id not in validated]
    if missing and require_all:
        raise LLMVerificationError(f"LLM omitted requirements: {missing}")
    return validated

def _invoke_llm(
    llm_caller: Callable[[str, int], str],
    prompt: str,
    max_tokens: int,
) -> str:
    try:
        return llm_caller(prompt, max_tokens)
    except TypeError:
        return llm_caller(prompt)  # type: ignore[misc]


def _record_pass_call(
    debug_calls: list[dict[str, Any]],
    *,
    pass_name: str,
    q_ids: list[str],
    prompt: str,
    max_tokens: int,
    parsed_response: dict[str, Any] | None,
    parse_error: str | None = None,
    recovery_attempt: int = 0,
) -> None:
    entry: dict[str, Any] = {
        "pass": pass_name,
        "q_ids": q_ids,
        "request_budget": request_budget(prompt, max_tokens),
        "response": parsed_response,
        "recovery_attempt": recovery_attempt,
    }
    if parse_error is not None:
        entry["parse_error"] = parse_error
    debug_calls.append(entry)


def _run_batch_with_omission_recovery(
    *,
    pass_name: str,
    batch_ids: list[str],
    prompt_factory: Callable[[list[str]], str],
    block_map: dict[str, str],
    llm_caller: Callable[[str, int], str],
    debug_calls: list[dict[str, Any]],
) -> dict[str, tuple[str, list[str]]]:
    """Run one batch and recover only omitted Q-ids.

    GPT-OSS may occasionally return valid but incomplete JSON when its completion
    budget is exhausted. Completed Q-ids are kept. Each omitted Q-id is retried
    individually, which also lets the key manager move the retry to the next key.
    Invalid JSON is treated as an incomplete response and recovered the same way.
    Unknown IDs, duplicate IDs, invalid evidence and invalid decisions still fail
    immediately because retrying those would hide a real validation problem.
    """

    prompt = prompt_factory(batch_ids)
    max_tokens = verification_max_tokens(len(batch_ids))
    raw = _invoke_llm(llm_caller, prompt, max_tokens)

    try:
        parsed = _parse_llm_json(raw)
        validated = _validate_llm_results(
            parsed,
            batch_ids,
            block_map,
            require_all=False,
        )
        parse_error = None
    except LLMVerificationError as exc:
        if not str(exc).startswith("LLM returned invalid JSON:"):
            raise
        parsed = None
        validated = {}
        parse_error = str(exc)

    _record_pass_call(
        debug_calls,
        pass_name=pass_name,
        q_ids=batch_ids,
        prompt=prompt,
        max_tokens=max_tokens,
        parsed_response=parsed,
        parse_error=parse_error,
    )

    missing_ids = [q_id for q_id in batch_ids if q_id not in validated]
    permanently_missing: list[str] = []

    for q_id in missing_ids:
        recovered = False

        for attempt in range(1, LLM_OMISSION_RECOVERY_ATTEMPTS + 1):
            recovery_prompt = prompt_factory([q_id])
            recovery_max_tokens = verification_max_tokens(1)
            recovery_raw = _invoke_llm(
                llm_caller,
                recovery_prompt,
                recovery_max_tokens,
            )

            try:
                recovery_parsed = _parse_llm_json(recovery_raw)
                recovery_validated = _validate_llm_results(
                    recovery_parsed,
                    [q_id],
                    block_map,
                    require_all=False,
                )
                recovery_error = None
            except LLMVerificationError as exc:
                if not str(exc).startswith("LLM returned invalid JSON:"):
                    raise
                recovery_parsed = None
                recovery_validated = {}
                recovery_error = str(exc)

            _record_pass_call(
                debug_calls,
                pass_name=f"{pass_name}_omission_recovery",
                q_ids=[q_id],
                prompt=recovery_prompt,
                max_tokens=recovery_max_tokens,
                parsed_response=recovery_parsed,
                parse_error=recovery_error,
                recovery_attempt=attempt,
            )

            if q_id in recovery_validated:
                validated[q_id] = recovery_validated[q_id]
                recovered = True
                break

        if not recovered:
            permanently_missing.append(q_id)

    if permanently_missing:
        raise LLMVerificationError(
            "LLM omitted requirements even after individual recovery attempts: "
            f"{permanently_missing}"
        )

    return validated

def _run_first_pass(
    *,
    q_ids: list[str],
    requirement_rows: dict[str, list[Any]],
    numbered_resume: list[list[str]],
    block_map: dict[str, str],
    llm_caller: Callable[[str, int], str],
    debug_calls: list[dict[str, Any]],
) -> dict[str, tuple[str, list[str]]]:
    all_results: dict[str, tuple[str, list[str]]] = {}

    for batch_ids in _batched(q_ids, UNRESOLVED_REQUIREMENT_BATCH_SIZE):
        def prompt_factory(ids: list[str]) -> str:
            return build_first_pass_prompt(
                numbered_resume_blocks=numbered_resume,
                unresolved_requirements=[requirement_rows[q_id] for q_id in ids],
            )

        validated = _run_batch_with_omission_recovery(
            pass_name="first_classification",
            batch_ids=batch_ids,
            prompt_factory=prompt_factory,
            block_map=block_map,
            llm_caller=llm_caller,
            debug_calls=debug_calls,
        )
        all_results.update(validated)

    return all_results

def _run_positive_validation(
    *,
    positive_ids: list[str],
    requirement_rows: dict[str, list[Any]],
    first_results: dict[str, tuple[str, list[str]]],
    block_map: dict[str, str],
    llm_caller: Callable[[str, int], str],
    debug_calls: list[dict[str, Any]],
) -> dict[str, tuple[str, list[str]]]:
    all_results: dict[str, tuple[str, list[str]]] = {}

    for batch_ids in _batched(positive_ids, UNRESOLVED_REQUIREMENT_BATCH_SIZE):
        def prompt_factory(ids: list[str]) -> str:
            candidates: list[dict[str, Any]] = []
            for q_id in ids:
                _, evidence_ids = first_results[q_id]
                candidates.append(
                    {
                        "q": requirement_rows[q_id],
                        "e": [
                            [block_id, block_map[block_id]]
                            for block_id in evidence_ids
                        ],
                    }
                )
            return build_positive_validation_prompt(candidates)

        validated = _run_batch_with_omission_recovery(
            pass_name="positive_validation",
            batch_ids=batch_ids,
            prompt_factory=prompt_factory,
            block_map=block_map,
            llm_caller=llm_caller,
            debug_calls=debug_calls,
        )

        supplied_by_q = {
            q_id: set(first_results[q_id][1])
            for q_id in batch_ids
        }
        for q_id, (status, evidence_ids) in validated.items():
            if status == "M" and not set(evidence_ids).issubset(supplied_by_q[q_id]):
                raise LLMVerificationError(
                    f"Positive validator returned evidence not supplied for {q_id}: "
                    f"{evidence_ids}"
                )

        all_results.update(validated)

    return all_results

def _run_negative_audit(
    *,
    negative_ids: list[str],
    requirement_rows: dict[str, list[Any]],
    numbered_resume: list[list[str]],
    block_map: dict[str, str],
    llm_caller: Callable[[str, int], str],
    debug_calls: list[dict[str, Any]],
) -> dict[str, tuple[str, list[str]]]:
    all_results: dict[str, tuple[str, list[str]]] = {}

    for batch_ids in _batched(negative_ids, UNRESOLVED_REQUIREMENT_BATCH_SIZE):
        def prompt_factory(ids: list[str]) -> str:
            return build_negative_audit_prompt(
                numbered_resume_blocks=numbered_resume,
                candidates=[requirement_rows[q_id] for q_id in ids],
            )

        validated = _run_batch_with_omission_recovery(
            pass_name="negative_audit",
            batch_ids=batch_ids,
            prompt_factory=prompt_factory,
            block_map=block_map,
            llm_caller=llm_caller,
            debug_calls=debug_calls,
        )
        all_results.update(validated)

    return all_results

def _run_final_conflict_resolution(
    *,
    conflict_ids: list[str],
    requirement_rows: dict[str, list[Any]],
    first_results: dict[str, tuple[str, list[str]]],
    second_results: dict[str, tuple[str, list[str]]],
    numbered_resume: list[list[str]],
    block_map: dict[str, str],
    llm_caller: Callable[[str, int], str],
    debug_calls: list[dict[str, Any]],
) -> dict[str, tuple[str, list[str]]]:
    final_results: dict[str, tuple[str, list[str]]] = {}

    for q_id in conflict_ids:
        first_status, first_evidence = first_results[q_id]
        second_status, second_evidence = second_results[q_id]

        def prompt_factory(ids: list[str]) -> str:
            only_q_id = ids[0]
            return build_final_resolution_prompt(
                numbered_resume_blocks=numbered_resume,
                requirement_row=requirement_rows[only_q_id],
                first_result=[only_q_id, first_status, first_evidence],
                second_result=[only_q_id, second_status, second_evidence],
            )

        validated = _run_batch_with_omission_recovery(
            pass_name="final_conflict_resolution",
            batch_ids=[q_id],
            prompt_factory=prompt_factory,
            block_map=block_map,
            llm_caller=llm_caller,
            debug_calls=debug_calls,
        )
        final_results.update(validated)

    return final_results

def _apply_llm_verification(
    decisions: list[MatchDecision],
    resume_text: str,
    llm_caller: Callable[[str, int], str],
) -> tuple[list[MatchDecision], dict[str, Any]]:
    unresolved = [decision for decision in decisions if decision.status == "unresolved"]
    if not unresolved:
        return decisions, {
            "called": False,
            "call_count": 0,
            "requested_requirement_ids": [],
            "passes": [],
            "provider_key_events": [],
        }

    numbered_resume, block_map = _number_complete_resume(resume_text)
    by_short_id, requirement_rows, short_to_requirement_id = _build_unresolved_index(
        unresolved
    )
    q_ids = list(by_short_id)
    debug_calls: list[dict[str, Any]] = []

    reset_llm_call_log()

    first_results = _run_first_pass(
        q_ids=q_ids,
        requirement_rows=requirement_rows,
        numbered_resume=numbered_resume,
        block_map=block_map,
        llm_caller=llm_caller,
        debug_calls=debug_calls,
    )

    positive_ids = [q_id for q_id in q_ids if first_results[q_id][0] == "M"]
    negative_ids = [q_id for q_id in q_ids if first_results[q_id][0] == "N"]

    positive_results = _run_positive_validation(
        positive_ids=positive_ids,
        requirement_rows=requirement_rows,
        first_results=first_results,
        block_map=block_map,
        llm_caller=llm_caller,
        debug_calls=debug_calls,
    ) if positive_ids else {}

    negative_results = _run_negative_audit(
        negative_ids=negative_ids,
        requirement_rows=requirement_rows,
        numbered_resume=numbered_resume,
        block_map=block_map,
        llm_caller=llm_caller,
        debug_calls=debug_calls,
    ) if negative_ids else {}

    second_results: dict[str, tuple[str, list[str]]] = {
        **positive_results,
        **negative_results,
    }

    if set(second_results) != set(q_ids):
        missing = [q_id for q_id in q_ids if q_id not in second_results]
        raise LLMVerificationError(
            f"Second-pass verification did not resolve all Q-ids: {missing}"
        )

    conflict_ids = [
        q_id
        for q_id in q_ids
        if first_results[q_id][0] != second_results[q_id][0]
    ]

    conflict_results = _run_final_conflict_resolution(
        conflict_ids=conflict_ids,
        requirement_rows=requirement_rows,
        first_results=first_results,
        second_results=second_results,
        numbered_resume=numbered_resume,
        block_map=block_map,
        llm_caller=llm_caller,
        debug_calls=debug_calls,
    ) if conflict_ids else {}

    final_by_q: dict[str, tuple[str, list[str]]] = {}
    for q_id in q_ids:
        if q_id in conflict_results:
            final_by_q[q_id] = conflict_results[q_id]
        else:
            final_by_q[q_id] = second_results[q_id]

    selected_blocks: dict[str, list[dict[str, str]]] = {}
    pass_trace: dict[str, dict[str, Any]] = {}

    for q_id, decision in by_short_id.items():
        first_status, first_evidence = first_results[q_id]
        second_status, second_evidence = second_results[q_id]
        final_status, final_evidence = final_by_q[q_id]

        pass_trace[decision.requirement_id] = {
            "short_id": q_id,
            "first": [first_status, first_evidence],
            "second": [second_status, second_evidence],
            "conflict": q_id in conflict_ids,
            "final": [final_status, final_evidence],
        }

        if final_status == "M":
            evidence_text = [block_map[block_id] for block_id in final_evidence]
            decision.status = "matched"
            decision.match_method = (
                "llm_conflict_resolved_match"
                if q_id in conflict_ids
                else "llm_double_checked_match"
            )
            decision.matched_terms = []
            decision.resume_evidence = evidence_text
            decision.reason = (
                "The unresolved requirement was matched only after an independent "
                "second LLM check; disagreements received a final individual check."
            )
            selected_blocks[decision.requirement_id] = [
                {"block_id": block_id, "text": block_map[block_id]}
                for block_id in final_evidence
            ]
        else:
            decision.status = "not_matched"
            decision.match_method = (
                "llm_conflict_resolved_not_matched"
                if q_id in conflict_ids
                else "llm_double_checked_not_matched"
            )
            decision.matched_terms = []
            decision.resume_evidence = []
            decision.reason = (
                "The unresolved requirement was marked not matched only after two "
                "independent LLM checks; disagreements received a final individual check."
            )

    return decisions, {
        "called": True,
        "call_count": len(debug_calls),
        "batch_size": UNRESOLVED_REQUIREMENT_BATCH_SIZE,
        "requested_requirement_ids": [
            decision.requirement_id for decision in unresolved
        ],
        "short_id_to_requirement_id": short_to_requirement_id,
        "resume_block_count": len(numbered_resume),
        "first_positive_count": len(positive_ids),
        "first_negative_count": len(negative_ids),
        "conflict_count": len(conflict_ids),
        "conflict_requirement_ids": [
            short_to_requirement_id[q_id] for q_id in conflict_ids
        ],
        "selected_evidence_blocks": selected_blocks,
        "requirement_pass_trace": pass_trace,
        "passes": debug_calls,
        "provider_key_events": get_llm_call_log(),
    }


def _coverage(
    decisions: list[MatchDecision],
    priority: str,
) -> tuple[int, int, float]:
    relevant = [decision for decision in decisions if decision.priority == priority]
    matched = sum(1 for decision in relevant if decision.status == "matched")
    total = len(relevant)
    percentage = round((matched / total) * 100, 2) if total else 0.0
    return matched, total, percentage


def _calculate_score(decisions: list[MatchDecision]) -> tuple[float, dict[str, Any]]:
    required_matched, required_total, required_coverage = _coverage(
        decisions, "required"
    )
    preferred_matched, preferred_total, preferred_coverage = _coverage(
        decisions, "preferred"
    )

    if required_total and preferred_total:
        score = (
            required_coverage * REQUIRED_SECTION_WEIGHT
            + preferred_coverage * PREFERRED_SECTION_WEIGHT
        )
        weights = {
            "required": REQUIRED_SECTION_WEIGHT,
            "preferred": PREFERRED_SECTION_WEIGHT,
        }
    elif required_total:
        score = required_coverage
        weights = {"required": 1.0, "preferred": 0.0}
    elif preferred_total:
        score = preferred_coverage
        weights = {"required": 0.0, "preferred": 1.0}
    else:
        raise ValueError("The JD contains no scored requirements.")

    final_score = min(round(score, 2), MAX_FITMENT_SCORE)

    return final_score, {
        "method": SCORING_METHOD,
        "required": {
            "matched": required_matched,
            "total": required_total,
            "coverage": required_coverage,
            "weight": weights["required"],
        },
        "preferred": {
            "matched": preferred_matched,
            "total": preferred_total,
            "coverage": preferred_coverage,
            "weight": weights["preferred"],
        },
        "formula": (
            "min(required_coverage * required_weight + "
            f"preferred_coverage * preferred_weight, {MAX_FITMENT_SCORE})"
        ),
    }


def _validate_completed(decisions: list[MatchDecision], parsed_jd: ParsedJD) -> None:
    if len(decisions) != len(parsed_jd.requirements):
        raise RuntimeError("Requirement count changed during fitment analysis.")

    requirement_ids = [decision.requirement_id for decision in decisions]
    if len(requirement_ids) != len(set(requirement_ids)):
        raise RuntimeError("Duplicate requirement decisions were produced.")

    incomplete = [
        decision.requirement_id
        for decision in decisions
        if decision.status not in {"matched", "not_matched"}
    ]
    if incomplete:
        raise RuntimeError(f"Fitment analysis is incomplete: {incomplete}")



def _build_suggestions(major_gaps: list[str], minor_gaps: list[str]) -> dict[str, Any]:
    """Return the stable MongoDB/frontend suggestion schema without another LLM call."""
    from urllib.parse import quote_plus

    missing = list(dict.fromkeys([*major_gaps, *minor_gaps]))
    if not missing:
        improvement_text = (
            "No technical-skill gaps were identified for this standardized job description."
        )
    else:
        parts: list[str] = []
        if major_gaps:
            parts.append(
                "Add concrete project or work evidence for missing required skills: "
                + ", ".join(major_gaps)
                + "."
            )
        if minor_gaps:
            parts.append(
                "Where genuinely possessed, add specific evidence for preferred skills: "
                + ", ".join(minor_gaps)
                + "."
            )
        parts.append(
            "Name the exact tools, frameworks and actions used; do not add skills that the candidate has not actually practised."
        )
        improvement_text = " ".join(parts)

    resources = [
        {
            "skill": skill,
            "resource": f"https://www.coursera.org/search?query={quote_plus(skill)}",
        }
        for skill in missing
    ]
    return {
        "resume_improvements": improvement_text,
        "skills_to_add": missing,
        "learning_resources": resources,
    }

def score_fitment(
    resume_text: str,
    jd_text: str,
    candidate_id: str,
    applied_role_id: str,
    llm_caller: Callable[[str, int], str] = call_fitment_llm,
) -> dict[str, Any]:
    resume_clean = clean_extracted_text(resume_text)
    parsed_jd = parse_standardized_jd(jd_text)
    matcher = DeterministicSkillMatcher(resume_clean)
    decisions = matcher.match_all(parsed_jd.requirements)

    deterministic_snapshot = [decision.to_dict() for decision in decisions]
    decisions, llm_debug = _apply_llm_verification(
        decisions=decisions,
        resume_text=resume_clean,
        llm_caller=llm_caller,
    )

    _validate_completed(decisions, parsed_jd)
    fitment_score, score_calculation = _calculate_score(decisions)

    matched_skills = [
        decision.skill for decision in decisions if decision.status == "matched"
    ]
    major_gaps = [
        decision.skill
        for decision in decisions
        if decision.priority == "required" and decision.status == "not_matched"
    ]
    minor_gaps = [
        decision.skill
        for decision in decisions
        if decision.priority == "preferred" and decision.status == "not_matched"
    ]

    return {
        "candidate_id": candidate_id,
        "applied_role_id": applied_role_id,
        "fitment_score": fitment_score,
        "scoring_method": SCORING_METHOD,
        "score_calculation": score_calculation,
        "gap_analysis": {"major": major_gaps, "minor": minor_gaps},
        "matched_skills": matched_skills,
        "requirement_analysis": [decision.to_dict() for decision in decisions],
        "suggestions": _build_suggestions(major_gaps, minor_gaps),
        "debug": {
            "parsed_jd": parsed_jd.to_dict(),
            "deterministic_results_before_llm": deterministic_snapshot,
            "deterministic_matched_count": sum(
                1 for item in deterministic_snapshot if item["status"] == "matched"
            ),
            "unresolved_count_sent_to_llm": sum(
                1 for item in deterministic_snapshot if item["status"] == "unresolved"
            ),
            "llm_verification": llm_debug,
        },
    }