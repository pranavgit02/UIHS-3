from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from services.ats_service import _strip_html
from services.chat_config import (
    CHAT_DETAIL_BATCH_SIZE,
    CHAT_EXACT_TERM_RESULT_LIMIT,
    CHAT_HISTORY_CHARS,
    CHAT_HISTORY_MESSAGES,
    CHAT_MAX_RESUME_CHARS,
    CHAT_RAG_CANDIDATE_LIMIT,
    CHAT_RAG_CHUNK_HITS,
)
from services.chat_llm_service import ChatLLMError, call_chat_json, call_chat_text
from services.chat_mongo_service import (
    count_candidates,
    count_candidates_by_role,
    display_name,
    get_candidate_details,
    get_candidate_identities,
    get_candidate_stored_data,
    get_role_detail,
    list_candidate_identities,
    list_roles,
    normalise_label,
    rank_candidates,
    resolve_candidate_reference,
    resolve_role_reference,
    search_candidate_resume_terms,
)
from services.chat_session import ChatSessionState
from services.qdrant_service import get_document_chunks, search_chat_resume_chunks
from services.router_service import ToolDecision, route_query


@dataclass
class ExecutionResult:
    text: str
    candidate_ids: list[str]
    role_id: str | None = None
    validated_parameters: dict[str, Any] | None = None
    result_count: int | None = None


_SESSION_STATES: dict[str, ChatSessionState] = {}
_MAX_IN_MEMORY_SESSIONS = 1000


def _session_for(session_key: str | None) -> ChatSessionState:
    if not session_key:
        return ChatSessionState()
    if session_key not in _SESSION_STATES:
        if len(_SESSION_STATES) >= _MAX_IN_MEMORY_SESSIONS:
            # The web chat history remains in MongoDB, so dropping the oldest in-memory
            # state is safe; the router still receives recent persisted conversation.
            oldest_key = next(iter(_SESSION_STATES))
            _SESSION_STATES.pop(oldest_key, None)
        _SESSION_STATES[session_key] = ChatSessionState()
    return _SESSION_STATES[session_key]


def drop_chat_session(session_key: str | None) -> None:
    if session_key:
        _SESSION_STATES.pop(session_key, None)


def _progress(callback: Callable[[str], None] | None, message: str) -> None:
    if callback:
        callback(message)


def _stream_or_text(text: str, stream: bool):
    if not stream:
        return text

    def generator():
        yield text

    return generator()


def _format_identity(candidate: dict[str, Any], include_role: bool = True) -> str:
    candidate_id = str(candidate.get("candidate_id") or "")
    name = display_name(candidate.get("name"))
    role = str(candidate.get("applied_role") or "")
    if include_role:
        return f"{candidate_id} — {name} — {role}"
    return f"{candidate_id} — {name}"


def _compact_history(
    chat_history: list[dict[str, str]] | None,
    *,
    include_assistant: bool = False,
) -> str:
    """Build a small newest-first-safe LLM history window.

    Database-backed answers are never treated as evidence through conversation
    history. By default only prior user requests are supplied to the LLM; the
    structured ChatSessionState carries candidate/result continuity separately.
    This prevents an older assistant hallucination from becoming future context.
    """
    if not chat_history or CHAT_HISTORY_MESSAGES <= 0:
        return "No previous conversation."

    selected_reversed: list[str] = []
    total = 0
    included = 0

    # Walk newest -> oldest so the character ceiling can never discard the most
    # recent turns in favour of older ones. Reverse again before returning.
    for message in reversed(chat_history):
        sender = str(message.get("sender") or "").lower().strip()
        if sender != "user" and not include_assistant:
            continue
        if included >= CHAT_HISTORY_MESSAGES:
            break

        role = "User" if sender == "user" else "Assistant"
        text = re.sub(r"\s+", " ", str(message.get("text") or "")).strip()
        if not text:
            continue
        text = text[:700]
        line = f"{role}: {text}"

        remaining = CHAT_HISTORY_CHARS - total
        if remaining <= 80:
            break
        if len(line) > remaining:
            line = line[:remaining]

        selected_reversed.append(line)
        total += len(line)
        included += 1

        if total >= CHAT_HISTORY_CHARS:
            break

    if not selected_reversed:
        return "No previous conversation."
    return "\n".join(reversed(selected_reversed))


def _clean_resume_for_prompt(text: str) -> str:
    return str(text or "")[:CHAT_MAX_RESUME_CHARS]


def _basic_resume_excerpt(text: str) -> str:
    safe_lines = []
    total = 0
    for line in str(text or "").splitlines():
        lowered = line.lower()
        if "@" in line or "linkedin" in lowered or "github" in lowered:
            continue
        if re.search(r"\+?\d[\d\s-]{7,}", line):
            continue
        cleaned = re.sub(r"\s+", " ", line).strip()
        if cleaned:
            safe_lines.append(cleaned)
            total += len(cleaned)
        if total >= 1000:
            break
    return _sanitize_evidence_snippet(" ".join(safe_lines))[:1000]



def _normalise_grounding_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _verified_source_quote(source_text: str, proposed_quote: object, *, min_chars: int = 8) -> str | None:
    quote = re.sub(r"\s+", " ", str(proposed_quote or "")).strip()
    if len(quote) < min_chars:
        return None
    if _normalise_grounding_text(quote) not in _normalise_grounding_text(source_text):
        return None
    return _sanitize_evidence_snippet(quote)[:900]


def _extract_verified_quotes(
    source_text: str,
    proposed_quotes: object,
    *,
    limit: int,
) -> list[str]:
    if not isinstance(proposed_quotes, list):
        return []
    output: list[str] = []
    for proposed in proposed_quotes:
        quote = _verified_source_quote(source_text, proposed)
        if quote and quote not in output:
            output.append(quote)
        if len(output) >= limit:
            break
    return output


def _resolve_role_or_message(reference: str | None) -> tuple[dict[str, Any] | None, str | None]:
    if not reference:
        return None, "Please specify which role you mean."
    matches = resolve_role_reference(reference)
    if not matches:
        available = list_roles()
        if available:
            options = ", ".join(str(role.get("role")) for role in available[:12])
            return None, f"I couldn't match '{reference}' to a role. Available roles include: {options}."
        return None, f"I couldn't match '{reference}' to an existing role."
    if len(matches) > 1:
        options = "\n".join(
            f"{index}. {role.get('role_id')} — {role.get('role')}"
            for index, role in enumerate(matches, 1)
        )
        return None, f"I found multiple matching roles:\n\n{options}\n\nPlease specify one role."
    return matches[0], None


def _format_disambiguation(choices: list[dict[str, Any]]) -> str:
    shown_name = display_name(choices[0].get("name")) if choices else "that name"
    lines = [f"I found {len(choices)} candidates named {shown_name}:", ""]
    for index, candidate in enumerate(choices, 1):
        lines.append(f"{index}. {candidate.get('candidate_id')} — {candidate.get('applied_role')}")
    lines.extend(["", "Which one are you referring to?"])
    return "\n".join(lines)


def _pending_choice_from_selector(
    selector: str, pending: dict[str, Any] | None
) -> dict[str, Any] | None:
    if not pending:
        return None
    choices = list(pending.get("choices") or [])
    stripped = str(selector or "").strip()
    if stripped.isdigit():
        index = int(stripped) - 1
        if 0 <= index < len(choices):
            return choices[index]
    requested_id = re.search(r"\bCND[-\s]?(\d+)\b", stripped, re.IGNORECASE)
    if requested_id:
        canonical = f"CND-{requested_id.group(1)}"
        for choice in choices:
            if str(choice.get("candidate_id")).upper() == canonical:
                return choice
    normalised = normalise_label(stripped)
    matches = []
    for choice in choices:
        if normalise_label(choice.get("applied_role")) in normalised:
            matches.append(choice)
        elif normalise_label(choice.get("name")) in normalised:
            matches.append(choice)
    return matches[0] if len(matches) == 1 else None


def _summarize_single_fallback(
    candidate: dict[str, Any],
    user_query: str,
    detail_level: str,
    progress_callback: Callable[[str], None] | None,
) -> dict[str, Any]:
    del user_query, detail_level, progress_callback
    excerpt = _basic_resume_excerpt(candidate.get("resume_text", ""))
    return {
        "candidate_id": candidate.get("candidate_id"),
        "evidence": [excerpt] if excerpt else [],
    }


def _summarize_candidate_batch(
    candidates: list[dict[str, Any]],
    *,
    user_query: str,
    detail_level: str,
    progress_callback: Callable[[str], None] | None,
) -> list[dict[str, Any]]:
    quote_limit = {"brief": 3, "standard": 5, "detailed": 8}.get(detail_level, 5)
    payload = {
        "request": user_query,
        "instruction": "Select exact resume excerpts relevant to the request. Do not paraphrase.",
        "candidates": [
            {
                "candidate_id": candidate.get("candidate_id"),
                "resume_text": _clean_resume_for_prompt(candidate.get("resume_text", "")),
            }
            for candidate in candidates
        ],
        "required_output": {
            "candidates": [
                {
                    "candidate_id": "CND-XXXX",
                    "evidence_quotes": ["exact verbatim excerpt from that candidate's resume"],
                }
            ]
        },
    }
    try:
        parsed = call_chat_json(
            system_prompt=(
                "You are an extractive resume evidence selector. Return only exact excerpts that "
                "appear in the supplied resume text. Never paraphrase, infer, summarize, invent, "
                "or combine text from different candidates. Ignore contact details. Return JSON only."
            ),
            user_prompt=json.dumps(payload, ensure_ascii=False),
            max_tokens=max(900, 420 * len(candidates)),
            temperature=0.0,
            progress_callback=progress_callback,
        )
        raw_items = parsed.get("candidates")
        if not isinstance(raw_items, list):
            raise ChatLLMError("Candidate evidence JSON has no candidates array.")
        by_id = {
            str(item.get("candidate_id")): item
            for item in raw_items
            if isinstance(item, dict) and item.get("candidate_id")
        }
        output: list[dict[str, Any]] = []
        for candidate in candidates:
            cid = str(candidate.get("candidate_id"))
            source = _clean_resume_for_prompt(candidate.get("resume_text", ""))
            item = by_id.get(cid, {})
            quotes = _extract_verified_quotes(
                source,
                item.get("evidence_quotes"),
                limit=quote_limit,
            )
            if not quotes:
                fallback = _summarize_single_fallback(
                    candidate, user_query, detail_level, progress_callback
                )
                output.append(fallback)
            else:
                output.append({"candidate_id": cid, "evidence": quotes})
        return output
    except ChatLLMError:
        return [
            _summarize_single_fallback(
                candidate, user_query, detail_level, progress_callback
            )
            for candidate in candidates
        ]


def _summarize_candidates_in_batches(
    candidates: list[dict[str, Any]],
    *,
    user_query: str,
    detail_level: str,
    progress_callback: Callable[[str], None] | None,
) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    total = len(candidates)
    for start in range(0, total, CHAT_DETAIL_BATCH_SIZE):
        batch = candidates[start : start + CHAT_DETAIL_BATCH_SIZE]
        end = start + len(batch)
        if total > CHAT_DETAIL_BATCH_SIZE:
            _progress(
                progress_callback,
                f"Selecting grounded resume evidence {start + 1}-{end} of {total}...",
            )
        summaries.extend(
            _summarize_candidate_batch(
                batch,
                user_query=user_query,
                detail_level=detail_level,
                progress_callback=progress_callback,
            )
        )
    return summaries


def _format_candidate_summaries(
    candidates: list[dict[str, Any]], summaries: list[dict[str, Any]]
) -> str:
    by_id = {
        str(item.get("candidate_id")): item
        for item in summaries
        if isinstance(item, dict)
    }
    blocks: list[str] = []
    for index, candidate in enumerate(candidates, 1):
        candidate_id = str(candidate.get("candidate_id"))
        summary = by_id.get(candidate_id, {})
        lines = [
            f"{index}. {display_name(candidate.get('name'))} "
            f"({candidate_id} — {candidate.get('applied_role')})",
            "Resume-supported highlights:",
        ]
        evidence = summary.get("evidence")
        if isinstance(evidence, list) and evidence:
            lines.extend(f"   - {item}" for item in evidence[:8])
        else:
            lines.append("   - No grounded resume excerpt was available.")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)

def _execute_list_candidates(params: dict[str, Any]) -> ExecutionResult:
    role_id = None
    role_name = None
    if params.get("scope") == "role":
        role, message = _resolve_role_or_message(params.get("role"))
        if message:
            return ExecutionResult(message, [], validated_parameters=params)
        role_id = str(role.get("role_id"))
        role_name = str(role.get("role"))

    candidates = list_candidate_identities(role_id)
    if not candidates:
        target = f" for {role_name}" if role_name else ""
        return ExecutionResult(
            f"No candidates were found{target}.",
            [],
            role_id=role_id,
            validated_parameters={"role_id": role_id},
            result_count=0,
        )
    heading = (
        f"Candidates who applied for {role_name} ({len(candidates)}):"
        if role_name
        else f"All candidates ({len(candidates)}):"
    )
    lines = [heading, ""]
    lines.extend(
        f"{index}. {_format_identity(candidate)}"
        for index, candidate in enumerate(candidates, 1)
    )
    return ExecutionResult(
        "\n".join(lines),
        [str(candidate.get("candidate_id")) for candidate in candidates],
        role_id=role_id,
        validated_parameters={"role_id": role_id},
        result_count=len(candidates),
    )


def _execute_count_candidates(params: dict[str, Any]) -> ExecutionResult:
    if params.get("scope") == "all":
        total = count_candidates()
        return ExecutionResult(
            f"There are {total} candidates in total.",
            [],
            validated_parameters={"role_id": None},
            result_count=total,
        )
    role, message = _resolve_role_or_message(params.get("role"))
    if message:
        return ExecutionResult(message, [], validated_parameters=params)
    role_id = str(role.get("role_id"))
    total = count_candidates(role_id)
    return ExecutionResult(
        f"There are {total} candidates who applied for {role.get('role')}.",
        [],
        role_id=role_id,
        validated_parameters={"role_id": role_id},
        result_count=total,
    )


def _execute_count_candidates_by_role(params: dict[str, Any]) -> ExecutionResult:
    status = str(params.get("status") or "ALL")
    rows = count_candidates_by_role(status="open" if status == "open" else None)
    if not rows:
        return ExecutionResult(
            "No matching roles were found.",
            [],
            validated_parameters={"status": status},
            result_count=0,
        )
    total = sum(int(row.get("candidate_count") or 0) for row in rows)
    lines = [f"Candidate count by role ({len(rows)} roles):", ""]
    for row in rows:
        lines.append(
            f"- {row.get('role')} ({row.get('role_id')}): {int(row.get('candidate_count') or 0)}"
        )
    lines.extend(["", f"Total across these roles: {total}"])
    return ExecutionResult(
        "\n".join(lines),
        [],
        validated_parameters={"status": status},
        result_count=total,
    )


def _execute_rank_candidates(params: dict[str, Any]) -> ExecutionResult:
    role, message = _resolve_role_or_message(params.get("role"))
    if message:
        return ExecutionResult(message, [], validated_parameters=params)
    role_id = str(role.get("role_id"))
    limit = int(params.get("limit") or 5)
    ranked = rank_candidates(role_id, limit)
    if not ranked:
        return ExecutionResult(
            f"No candidates with stored fitment scores were found for {role.get('role')}.",
            [],
            role_id=role_id,
            validated_parameters={"role_id": role_id, "limit": limit},
            result_count=0,
        )
    lines = [f"Top {len(ranked)} candidates for {role.get('role')} by fitment score:", ""]
    for index, candidate in enumerate(ranked, 1):
        lines.append(
            f"{index}. {_format_identity(candidate)} — "
            f"Fitment Score: {float(candidate.get('fitment_score')):.2f}%"
        )
    return ExecutionResult(
        "\n".join(lines),
        [str(candidate.get("candidate_id")) for candidate in ranked],
        role_id=role_id,
        validated_parameters={"role_id": role_id, "limit": limit},
        result_count=len(ranked),
    )


def _resolve_detail_selectors(
    selectors: list[str],
    session: ChatSessionState,
    detail_level: str,
) -> tuple[list[str], list[str], str | None]:
    candidate_ids: list[str] = []
    missing: list[str] = []
    for selector in selectors:
        pending_choice = _pending_choice_from_selector(selector, session.pending_disambiguation)
        if pending_choice:
            candidate_ids.append(str(pending_choice.get("candidate_id")))
            continue
        matches = resolve_candidate_reference(selector)
        if not matches:
            missing.append(selector)
            continue
        if len(matches) > 1:
            session.pending_disambiguation = {
                "operation": "get_candidate_details",
                "choices": matches,
                "detail_level": detail_level,
            }
            return [], missing, _format_disambiguation(matches)
        candidate_ids.append(str(matches[0].get("candidate_id")))
    return list(dict.fromkeys(candidate_ids)), missing, None


def _execute_candidate_details(
    params: dict[str, Any],
    *,
    user_query: str,
    session: ChatSessionState,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    selectors = list(params.get("selectors") or [])
    detail_level = str(params.get("detail_level") or "standard")
    limit = int(params.get("limit") or 1)

    if params.get("use_previous_results"):
        selectors = list(session.last_result_candidate_ids[:limit])
    elif not selectors:
        selectors = list(session.active_candidate_ids[:limit])
        if not selectors and session.last_result_candidate_ids:
            selectors = list(session.last_result_candidate_ids[:limit])

    if not selectors:
        return ExecutionResult(
            "I don't have a candidate selected yet. Please give me the candidate's name or ID.",
            [],
            validated_parameters=params,
        )

    candidate_ids, missing, disambiguation = _resolve_detail_selectors(
        selectors, session, detail_level
    )
    if disambiguation:
        return ExecutionResult(disambiguation, [], validated_parameters=params)

    if not candidate_ids:
        if len(missing) == 1:
            return ExecutionResult(
                f"No candidate matching '{missing[0]}' exists.",
                [],
                validated_parameters=params,
            )
        return ExecutionResult(
            "No matching candidates exist for: " + ", ".join(missing),
            [],
            validated_parameters=params,
        )

    candidate_ids = candidate_ids[:limit]
    candidates = get_candidate_details(candidate_ids)
    summaries = _summarize_candidates_in_batches(
        candidates,
        user_query=user_query,
        detail_level=detail_level,
        progress_callback=progress_callback,
    )
    text = _format_candidate_summaries(candidates, summaries)
    if missing:
        text += "\n\nNot found: " + ", ".join(missing)
    session.pending_disambiguation = None
    return ExecutionResult(
        text,
        candidate_ids,
        validated_parameters={
            "candidate_ids": candidate_ids,
            "detail_level": detail_level,
        },
        result_count=len(candidate_ids),
    )


def _stored_value(value: object) -> str:
    if value is None:
        return "Not stored"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        try:
            return str(isoformat())
        except TypeError:
            pass
    text = str(value).strip()
    return text if text else "Not stored"


def _stored_flag(document: dict[str, Any], field: str) -> str:
    if field not in document:
        return "Not stored"
    return "Yes" if document.get(field) is True else "No" if document.get(field) is False else _stored_value(document.get(field))


def _format_candidate_stored_data(
    candidate: dict[str, Any],
    *,
    topic: str,
    round_number: int,
    user_query: str,
) -> str:
    header = f"{display_name(candidate.get('name'))} ({candidate.get('candidate_id')} — {candidate.get('applied_role')})"
    lines = [header]
    lower = str(user_query or "").lower()

    if topic == "application":
        lines.append(f"- Applied role: {_stored_value(candidate.get('applied_role'))}")
        lines.append(f"- Applied role ID: {_stored_value(candidate.get('applied_role_id'))}")
        lines.append(f"- Added at: {_stored_value(candidate.get('datetime'))}")
        if re.search(r"\b(hr|added by|who added|stored hr id)\b", lower):
            lines.append(f"- Stored HR ID: {_stored_value(candidate.get('hr_id'))}")
        return "\n".join(lines)

    if topic == "ats":
        lines.append(f"- ATS score: {_stored_value(candidate.get('ats_score'))}")
        lines.append(f"- ATS method: {_stored_value(candidate.get('ats_method'))}")
        lines.append(f"- Manual ATS override flag: {_stored_flag(candidate, 'manual_override')}")
        return "\n".join(lines)

    if topic == "fitment":
        results = candidate.get("results") if isinstance(candidate.get("results"), dict) else {}
        if not results:
            lines.append("- No stored fitment result is available for this candidate.")
            return "\n".join(lines)
        lines.append(f"- Fitment score: {_stored_value(results.get('fitment_score'))}")
        lines.append(f"- Scoring method: {_stored_value(results.get('scoring_method'))}")
        lines.append(f"- Scored at: {_stored_value(results.get('scored_at'))}")
        stale = results.get("fitment_jd_stale")
        lines.append(
            "- Marked stale against the current JD: "
            + ("Yes" if stale is True else "No" if stale is False else "Not stored")
        )
        return "\n".join(lines)

    if topic == "schedule":
        status = candidate.get("status")
        details = candidate.get("interview_details") if isinstance(candidate.get("interview_details"), dict) else {}
        lines.append(f"- Stored status: {_stored_value(status)}")
        if status != "Scheduled" or not details:
            lines.append("- No current scheduled-interview details are stored.")
            return "\n".join(lines)

        lines.append(f"- Scheduled round: {_stored_value(details.get('scheduled_round'))}")
        lines.append(f"- Scheduled date/time: {_stored_value(details.get('scheduled_datetime'))}")
        lines.append(f"- Interviewer: {_stored_value(details.get('interviewer_name'))}")
        lines.append(f"- Interviewer ID: {_stored_value(details.get('interviewer_id'))}")
        if "email" in lower:
            lines.append(f"- Interviewer email: {_stored_value(details.get('interviewer_email'))}")
        if "meeting link" in lower or "meeting url" in lower:
            lines.append(f"- Meeting link: {_stored_value(details.get('meeting_link'))}")
        if re.search(r"\bwho scheduled|scheduled by\b", lower):
            lines.append(f"- Scheduled by HR: {_stored_value(details.get('scheduled_by_hr_name'))}")
            lines.append(f"- Scheduled by HR ID: {_stored_value(details.get('scheduled_by_hr_id'))}")
        return "\n".join(lines)

    if topic == "interviews":
        interviews = candidate.get("interviews") if isinstance(candidate.get("interviews"), list) else []
        if round_number > 0:
            interviews = [
                item for item in interviews
                if isinstance(item, dict) and int(item.get("round") or 0) == round_number
            ]
        else:
            interviews = [item for item in interviews if isinstance(item, dict)]

        if not interviews:
            if round_number > 0:
                lines.append(f"- No completed interview record is stored for round {round_number}.")
            else:
                lines.append("- No completed interview records are stored.")
            return "\n".join(lines)

        interviews = sorted(interviews, key=lambda item: int(item.get("round") or 0))
        for item in interviews:
            round_value = int(item.get("round") or 0)
            ratings = item.get("ratings") if isinstance(item.get("ratings"), dict) else {}
            lines.append(f"- Round {round_value}:")
            lines.append(f"  - Interviewer ID: {_stored_value(item.get('interviewer_id'))}")
            lines.append(f"  - Communication: {_stored_value(ratings.get('communication'))}")
            lines.append(f"  - Problem solving: {_stored_value(ratings.get('problem_solving'))}")
            lines.append(f"  - Domain knowledge: {_stored_value(ratings.get('domain_knowledge'))}")
            lines.append(f"  - Comments: {_stored_value(item.get('comments'))}")
            lines.append(f"  - Feedback datetime: {_stored_value(item.get('datetime'))}")
        return "\n".join(lines)

    if topic == "lifecycle":
        lines.append(f"- Selected flag: {_stored_flag(candidate, 'candidate_selected')}")
        lines.append(f"- Rejected flag: {_stored_flag(candidate, 'candidate_rejected')}")
        lines.append(f"- Joined flag: {_stored_flag(candidate, 'candidate_joined')}")
        lines.append(f"- Not-joined flag: {_stored_flag(candidate, 'candidate_not_joined')}")
        return "\n".join(lines)

    if topic == "offer_status":
        lines.append(f"- Offer generated flag: {_stored_flag(candidate, 'offer_generated')}")
        return "\n".join(lines)

    return header + "\n- That stored-data topic is not supported."


def _resolve_stored_data_selectors(
    selectors: list[str],
    *,
    session: ChatSessionState,
    topic: str,
    round_number: int,
) -> tuple[list[str], list[str], str | None]:
    candidate_ids: list[str] = []
    missing: list[str] = []
    for selector in selectors:
        pending_choice = _pending_choice_from_selector(selector, session.pending_disambiguation)
        if pending_choice:
            candidate_ids.append(str(pending_choice.get("candidate_id")))
            continue
        matches = resolve_candidate_reference(selector)
        if not matches:
            missing.append(selector)
            continue
        if len(matches) > 1:
            session.pending_disambiguation = {
                "operation": "get_candidate_stored_data",
                "choices": matches,
                "topic": topic,
                "round": round_number,
            }
            return [], missing, _format_disambiguation(matches)
        candidate_ids.append(str(matches[0].get("candidate_id")))
    return list(dict.fromkeys(candidate_ids)), missing, None


def _execute_candidate_stored_data(
    params: dict[str, Any],
    *,
    user_query: str,
    session: ChatSessionState,
) -> ExecutionResult:
    selectors = list(params.get("selectors") or [])
    topic = str(params.get("topic") or "")
    round_number = int(params.get("round") or 0)

    if not selectors:
        selectors = list(session.active_candidate_ids[:20])
    if not selectors:
        return ExecutionResult(
            "Please specify the candidate's name or ID for that stored-data question.",
            [],
            validated_parameters=params,
        )

    candidate_ids, missing, disambiguation = _resolve_stored_data_selectors(
        selectors,
        session=session,
        topic=topic,
        round_number=round_number,
    )
    if disambiguation:
        return ExecutionResult(disambiguation, [], validated_parameters=params)

    if not candidate_ids:
        if len(missing) == 1:
            return ExecutionResult(
                f"No candidate matching '{missing[0]}' exists.",
                [],
                validated_parameters=params,
            )
        return ExecutionResult(
            "No matching candidates exist for: " + ", ".join(missing),
            [],
            validated_parameters=params,
        )

    documents = get_candidate_stored_data(candidate_ids, topic)
    by_id = {str(item.get("candidate_id")): item for item in documents}
    blocks = [
        _format_candidate_stored_data(
            by_id[candidate_id],
            topic=topic,
            round_number=round_number,
            user_query=user_query,
        )
        for candidate_id in candidate_ids
        if candidate_id in by_id
    ]
    if missing:
        blocks.append("Not found: " + ", ".join(missing))

    session.pending_disambiguation = None
    return ExecutionResult(
        "\n\n".join(blocks) if blocks else "No matching stored candidate data was found.",
        [candidate_id for candidate_id in candidate_ids if candidate_id in by_id],
        validated_parameters={
            "candidate_ids": candidate_ids,
            "topic": topic,
            "round": round_number,
        },
        result_count=len(blocks),
    )


def _execute_list_roles(params: dict[str, Any]) -> ExecutionResult:
    status = params.get("status")
    roles = list_roles(status="open" if status == "open" else None)
    if not roles:
        return ExecutionResult(
            "No matching roles were found.",
            [],
            validated_parameters={"status": status},
            result_count=0,
        )
    heading = "Currently open roles" if status == "open" else "Roles"
    lines = [f"{heading} ({len(roles)}):", ""]
    for index, role in enumerate(roles, 1):
        positions = role.get("positions")
        suffix = f" — Positions: {positions}" if positions is not None else ""
        lines.append(f"{index}. {role.get('role_id')} — {role.get('role')}{suffix}")
    return ExecutionResult(
        "\n".join(lines),
        [],
        validated_parameters={"status": status},
        result_count=len(roles),
    )


def _execute_role_details(
    params: dict[str, Any],
    *,
    user_query: str,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    role, message = _resolve_role_or_message(params.get("role"))
    if message:
        return ExecutionResult(message, [], validated_parameters=params)
    role_id = str(role.get("role_id"))
    detail = get_role_detail(role_id)
    if not detail:
        return ExecutionResult(
            f"Role {role.get('role')} could not be loaded.",
            [],
            role_id=role_id,
            validated_parameters={"role_id": role_id},
        )

    jd_text = _strip_html(str(detail.get("job_description") or ""))[:16000]
    quotes: list[str] = []
    if jd_text:
        try:
            parsed = call_chat_json(
                system_prompt=(
                    "Select exact verbatim excerpts from the supplied job description that answer "
                    "the user's request. Do not paraphrase, infer, add requirements, or use outside knowledge. "
                    "Return JSON only."
                ),
                user_prompt=json.dumps(
                    {
                        "request": user_query,
                        "role": detail.get("role"),
                        "job_description": jd_text,
                        "required_output": {"evidence_quotes": ["exact JD excerpt"]},
                    },
                    ensure_ascii=False,
                ),
                max_tokens=1000,
                temperature=0.0,
                progress_callback=progress_callback,
            )
            quotes = _extract_verified_quotes(jd_text, parsed.get("evidence_quotes"), limit=8)
        except ChatLLMError:
            quotes = []

    if quotes:
        answer = f"{detail.get('role')} — JD-supported details:\n" + "\n".join(
            f"- {quote}" for quote in quotes
        )
    else:
        answer = jd_text[:3500] if jd_text else "The stored job description is empty."

    return ExecutionResult(
        answer,
        [],
        role_id=role_id,
        validated_parameters={"role_id": role_id},
    )

def _execute_compare_top(
    params: dict[str, Any],
    *,
    user_query: str,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    role, message = _resolve_role_or_message(params.get("role"))
    if message:
        return ExecutionResult(message, [], validated_parameters=params)
    role_id = str(role.get("role_id"))
    limit = int(params.get("limit") or 3)
    ranked = rank_candidates(role_id, limit)
    if len(ranked) < 2:
        return ExecutionResult(
            f"At least two candidates with stored fitment scores are required to compare {role.get('role')} applicants.",
            [str(item.get("candidate_id")) for item in ranked],
            role_id=role_id,
            validated_parameters={"role_id": role_id, "limit": limit},
        )

    candidate_ids = [str(item.get("candidate_id")) for item in ranked]
    details = get_candidate_details(candidate_ids)
    summaries = _summarize_candidates_in_batches(
        details,
        user_query=user_query,
        detail_level="standard",
        progress_callback=progress_callback,
    )

    ranking_lines = ["Selection by stored fitment score:"]
    for index, item in enumerate(ranked, 1):
        ranking_lines.append(
            f"{index}. {display_name(item.get('name'))} ({item.get('candidate_id')}) — "
            f"{float(item.get('fitment_score')):.2f}%"
        )
    evidence_text = _format_candidate_summaries(details, summaries)
    text = "\n".join(ranking_lines) + "\n\nResume-supported comparison evidence:\n" + evidence_text
    return ExecutionResult(
        text,
        candidate_ids,
        role_id=role_id,
        validated_parameters={"role_id": role_id, "limit": limit},
        result_count=len(candidate_ids),
    )

def _literal_term_pattern(term: str) -> re.Pattern[str]:
    """Literal concept matching with punctuation/spacing tolerance only."""
    escaped = re.escape(str(term or "").strip())
    escaped = escaped.replace(r"\ ", r"[\s_-]*")
    escaped = escaped.replace(r"\-", r"[\s_-]*")
    return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)


def _sanitize_evidence_snippet(text: str) -> str:
    value = re.sub(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        "[contact omitted]",
        str(text or ""),
        flags=re.I,
    )
    value = re.sub(
        r"https?://\S+|\b(?:www\.)?linkedin\.com/\S+|\b(?:www\.)?github\.com/\S+",
        "[link omitted]",
        value,
        flags=re.I,
    )
    value = re.sub(r"\+?\d[\d\s()-]{7,}\d", "[phone omitted]", value)
    return re.sub(r"\s+", " ", value).strip()


def _literal_term_evidence(
    resume_text: str,
    term: str,
    max_snippets: int = 2,
) -> list[str]:
    text = str(resume_text or "")
    if not text or not str(term or "").strip():
        return []
    pattern = _literal_term_pattern(term)
    snippets: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        if line_end < 0:
            line_end = len(text)
        snippet = text[line_start:line_end].strip()
        if len(snippet) > 420:
            snippet = text[max(0, match.start() - 170): min(len(text), match.end() + 210)]
        snippet = _sanitize_evidence_snippet(snippet)
        key = snippet.casefold()
        if snippet and key not in seen:
            snippets.append(snippet[:420])
            seen.add(key)
        if len(snippets) >= max_snippets:
            break
    return snippets


def _merge_evidence_payload(
    destination: dict[str, dict[str, Any]],
    candidate: dict[str, Any],
    evidence: list[str],
) -> None:
    candidate_id = str(candidate.get("candidate_id") or "")
    if not candidate_id or not evidence:
        return
    entry = destination.setdefault(
        candidate_id,
        {
            "candidate_id": candidate_id,
            "name": display_name(candidate.get("name")),
            "role": candidate.get("applied_role"),
            "retrieved_resume_evidence": [],
        },
    )
    for item in evidence:
        clean = _sanitize_evidence_snippet(item)[:1600]
        if clean and clean not in entry["retrieved_resume_evidence"]:
            entry["retrieved_resume_evidence"].append(clean)
    entry["retrieved_resume_evidence"] = entry["retrieved_resume_evidence"][:6]


def _collect_qdrant_hits(
    *,
    query: str,
    explicit_terms: list[str],
    allowed_candidate_ids: set[str],
    limit: int,
) -> list[Any]:
    """
    Qdrant-first shortlist.

    For explicit skill searches, each requested term is embedded separately as
    well as the whole query. For semantic searches, only the whole query is used.
    Candidate resume_text is not loaded here.
    """
    search_terms = list(dict.fromkeys([
        *[term for term in explicit_terms if str(term).strip()],
        query,
    ]))
    per_query_limit = max(CHAT_RAG_CHUNK_HITS, min(max(limit, 1) * 4, 200))

    by_candidate: dict[str, dict[str, Any]] = {}
    for search_index, search_term in enumerate(search_terms):
        if not str(search_term).strip():
            continue
        hits = search_chat_resume_chunks(
            str(search_term).strip(),
            limit=per_query_limit,
        )
        for hit in hits:
            payload = hit.payload or {}
            candidate_id = str(payload.get("candidate_id") or "")
            if not candidate_id or candidate_id not in allowed_candidate_ids:
                continue
            entry = by_candidate.setdefault(
                candidate_id,
                {
                    "term_indexes": set(),
                    "max_score": float("-inf"),
                    "hits": {},
                },
            )
            if search_index < len(explicit_terms):
                entry["term_indexes"].add(search_index)
            score = float(getattr(hit, "score", 0.0) or 0.0)
            entry["max_score"] = max(entry["max_score"], score)
            chunk_index = int(payload.get("chunk_index") or 0)
            key = (candidate_id, chunk_index)
            previous = entry["hits"].get(key)
            if previous is None or score > float(getattr(previous, "score", 0.0) or 0.0):
                entry["hits"][key] = hit

    ordered = sorted(
        by_candidate.items(),
        key=lambda item: (
            -len(item[1]["term_indexes"]),
            -float(item[1]["max_score"]),
            item[0],
        ),
    )
    candidate_pool_limit = min(max(limit * 3, CHAT_RAG_CANDIDATE_LIMIT), 200)
    flattened: list[Any] = []
    for _, entry in ordered[:candidate_pool_limit]:
        candidate_hits = sorted(
            entry["hits"].values(),
            key=lambda hit: -float(getattr(hit, "score", 0.0) or 0.0),
        )
        flattened.extend(candidate_hits[:8])
    return flattened


def _semantic_payload_from_hits(
    hits: list[Any],
    *,
    allowed_candidate_ids: set[str],
    candidate_limit: int,
    max_hits_per_candidate: int = 4,
) -> tuple[list[dict[str, Any]], list[str]]:
    grouped: dict[str, list[Any]] = {}
    for hit in hits:
        payload = hit.payload or {}
        candidate_id = str(payload.get("candidate_id") or "")
        if not candidate_id or candidate_id not in allowed_candidate_ids:
            continue
        grouped.setdefault(candidate_id, [])
        if len(grouped[candidate_id]) < max_hits_per_candidate:
            grouped[candidate_id].append(hit)

    ordered_ids = list(grouped)[:candidate_limit]
    details = get_candidate_details(ordered_ids)
    by_id = {str(item.get("candidate_id")): item for item in details}
    output: list[dict[str, Any]] = []
    shortlisted_ids: list[str] = []

    for candidate_id in ordered_ids:
        candidate = by_id.get(candidate_id)
        if not candidate:
            continue
        chunks = get_document_chunks(str(candidate.get("resume_text") or ""))
        evidence: list[str] = []
        for hit in grouped[candidate_id]:
            payload = hit.payload or {}
            index = int(payload.get("chunk_index") or 0)
            if 0 <= index < len(chunks):
                evidence.append(chunks[index][:1600])
        payload_map: dict[str, dict[str, Any]] = {}
        _merge_evidence_payload(payload_map, candidate, evidence)
        item = payload_map.get(candidate_id)
        if item:
            output.append(item)
            shortlisted_ids.append(candidate_id)

    return output, shortlisted_ids


def _literal_matches_on_shortlist(
    candidates: list[dict[str, Any]],
    explicit_terms: list[str],
    match_mode: str,
    limit: int,
) -> tuple[list[dict[str, Any]], set[str]]:
    matches: list[dict[str, Any]] = []
    matched_ids: set[str] = set()
    for candidate in candidates:
        candidate_id = str(candidate.get("candidate_id") or "")
        resume_text = str(candidate.get("resume_text") or "")
        evidence_by_term: dict[str, list[str]] = {}
        for term in explicit_terms:
            evidence = _literal_term_evidence(resume_text, term)
            if evidence:
                evidence_by_term[term] = evidence

        supported = list(evidence_by_term)
        qualifies = bool(supported) and (
            len(supported) == len(explicit_terms)
            if match_mode == "all"
            else True
        )
        if not qualifies:
            continue

        evidence_lines = [
            f"{term}: {evidence_by_term[term][0]}"
            for term in supported
            if evidence_by_term[term]
        ]
        matches.append(
            {
                "candidate_id": candidate_id,
                "relevant": True,
                "reason": "Requested term evidence appears directly in the resume text.",
                "evidence": " | ".join(evidence_lines[:4]),
            }
        )
        matched_ids.add(candidate_id)
        if len(matches) >= limit:
            break
    return matches, matched_ids


def _verify_evidence_candidates(
    *,
    query: str,
    explicit_terms: list[str],
    match_mode: str,
    candidates_payload: list[dict[str, Any]],
    progress_callback: Callable[[str], None] | None,
) -> list[dict[str, Any]]:
    if not candidates_payload:
        return []

    explicit_mode = bool(explicit_terms) and match_mode in {"all", "any"}
    if explicit_mode:
        output_contract: dict[str, Any] = {
            "matches": [
                {
                    "candidate_id": "CND-XXXX",
                    "supported_terms": [
                        {
                            "term": "exact item from explicit_terms",
                            "evidence_quote": "exact verbatim quote from retrieved_resume_evidence",
                        }
                    ],
                }
            ]
        }
        system_prompt = (
            "Validate explicit requested concepts using only retrieved_resume_evidence. "
            "For every supported term, term MUST exactly correspond to one item from explicit_terms "
            "and evidence_quote MUST be copied verbatim from that candidate's supplied evidence. "
            "Equivalent wording may support a requested term only when the exact quote clearly "
            "establishes the same concept. Never invent or paraphrase evidence. For match_mode='all', "
            "a candidate is relevant only if every explicit term has its own verified support; for "
            "match_mode='any', at least one term is enough. JSON only."
        )
    else:
        output_contract = {
            "matches": [
                {
                    "candidate_id": "CND-XXXX",
                    "relevant": True,
                    "evidence_quote": "exact verbatim quote from retrieved_resume_evidence",
                }
            ]
        }
        system_prompt = (
            "Validate semantic relevance using only retrieved_resume_evidence. For every relevant=true "
            "result, evidence_quote MUST be copied verbatim from that candidate's supplied evidence. "
            "Never paraphrase, invent evidence, or use outside facts. Reject weak, generic, or adjacent "
            "matches; require direct resume evidence for the requested meaning. JSON only."
        )

    payload = {
        "query": query,
        "explicit_terms": explicit_terms,
        "match_mode": match_mode,
        "candidates": candidates_payload,
        "output": output_contract,
    }
    parsed = call_chat_json(
        system_prompt=system_prompt,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        max_tokens=min(1900, max(900, 340 * len(candidates_payload))),
        temperature=0.0,
        progress_callback=progress_callback,
    )
    matches = parsed.get("matches")
    if not isinstance(matches, list):
        return []

    source_by_id = {
        str(item.get("candidate_id")): "\n".join(item.get("retrieved_resume_evidence") or [])
        for item in candidates_payload
    }
    canonical_terms = {
        normalise_label(term): term
        for term in explicit_terms
        if normalise_label(term)
    }

    verified: list[dict[str, Any]] = []
    for item in matches:
        if not isinstance(item, dict):
            continue
        candidate_id = str(item.get("candidate_id") or "")
        source = source_by_id.get(candidate_id)
        if not source:
            continue

        if explicit_mode:
            supported: list[tuple[str, str]] = []
            seen_terms: set[str] = set()
            raw_supports = item.get("supported_terms") or []
            if not isinstance(raw_supports, list):
                continue
            for raw_support in raw_supports:
                if not isinstance(raw_support, dict):
                    continue
                key = normalise_label(raw_support.get("term"))
                canonical = canonical_terms.get(key)
                if not canonical or key in seen_terms:
                    continue
                quote = _verified_source_quote(source, raw_support.get("evidence_quote"))
                if not quote:
                    continue
                supported.append((canonical, quote))
                seen_terms.add(key)

            qualifies = (
                len(seen_terms) == len(canonical_terms)
                if match_mode == "all"
                else bool(seen_terms)
            )
            if not qualifies:
                continue

            evidence = " | ".join(
                f"{term}: {quote}" for term, quote in supported[:6]
            )
            verified.append(
                {
                    "candidate_id": candidate_id,
                    "relevant": True,
                    "reason": "Verified resume evidence supports the requested concept(s).",
                    "evidence": evidence,
                }
            )
            continue

        if item.get("relevant") is not True:
            continue
        quote = _verified_source_quote(source, item.get("evidence_quote"))
        if not quote:
            continue
        verified.append(
            {
                "candidate_id": candidate_id,
                "relevant": True,
                "reason": "Retrieved resume evidence supports the request.",
                "evidence": quote,
            }
        )
    return verified

def _verify_evidence_in_batches(
    *,
    query: str,
    explicit_terms: list[str],
    match_mode: str,
    candidates_payload: list[dict[str, Any]],
    progress_callback: Callable[[str], None] | None,
) -> tuple[list[dict[str, Any]], bool]:
    verified: list[dict[str, Any]] = []
    incomplete = False
    total = len(candidates_payload)
    for start in range(0, total, CHAT_DETAIL_BATCH_SIZE):
        batch = candidates_payload[start:start + CHAT_DETAIL_BATCH_SIZE]
        if total > CHAT_DETAIL_BATCH_SIZE:
            _progress(
                progress_callback,
                f"Verifying retrieved resume evidence {start + 1}-{start + len(batch)} of {total}...",
            )
        try:
            verified.extend(
                _verify_evidence_candidates(
                    query=query,
                    explicit_terms=explicit_terms,
                    match_mode=match_mode,
                    candidates_payload=batch,
                    progress_callback=progress_callback,
                )
            )
        except ChatLLMError:
            incomplete = True
    return verified, incomplete


def _format_evidence_matches(matches: list[dict[str, Any]]) -> str:
    if not matches:
        return "I couldn't find candidates whose resumes provide sufficient evidence for that request."
    ids = [str(item.get("candidate_id")) for item in matches]
    identities = {
        str(item.get("candidate_id")): item for item in get_candidate_identities(ids)
    }
    lines = [f"Matching candidates ({len(matches)}):", ""]
    for index, match in enumerate(matches, 1):
        candidate_id = str(match.get("candidate_id"))
        identity = identities.get(candidate_id, {})
        lines.append(f"{index}. {_format_identity(identity) if identity else candidate_id}")
        reason = str(match.get("reason") or "").strip()
        evidence = str(match.get("evidence") or "").strip()
        if reason:
            lines.append(f"   Why: {reason}")
        if evidence:
            lines.append(f"   Evidence: {evidence}")
    return "\n".join(lines)


def _execute_candidate_evidence_search(
    params: dict[str, Any],
    *,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    query = str(params.get("query") or "").strip()
    explicit_terms = [
        str(value).strip()
        for value in params.get("explicit_terms") or []
        if str(value).strip()
    ]
    match_mode = str(params.get("match_mode") or "semantic").lower()
    limit = int(params.get("limit") or CHAT_RAG_CANDIDATE_LIMIT)

    role_id = None
    role_name = None
    if params.get("role"):
        role, message = _resolve_role_or_message(str(params.get("role")))
        if message:
            return ExecutionResult(message, [], validated_parameters=params)
        role_id = str(role.get("role_id"))
        role_name = str(role.get("role"))

    # Only identities are loaded to establish the allowed scope. Full resume_text
    # is fetched later only for candidates shortlisted by Qdrant.
    identities = list_candidate_identities(role_id)
    allowed_ids = {str(item.get("candidate_id")) for item in identities}
    if not allowed_ids:
        scope = f" for {role_name}" if role_name else ""
        return ExecutionResult(
            f"No candidates were found{scope}.",
            [],
            role_id=role_id,
            validated_parameters={
                "query": query,
                "explicit_terms": explicit_terms,
                "match_mode": match_mode,
                "role_id": role_id,
                "limit": limit,
                "retrieval": "qdrant_first",
            },
            result_count=0,
        )

    try:
        hits = _collect_qdrant_hits(
            query=query,
            explicit_terms=explicit_terms if match_mode in {"all", "any"} else [],
            allowed_candidate_ids=allowed_ids,
            limit=limit,
        )
    except Exception as exc:
        print(
            "⚠️ Candidate evidence vector retrieval failed: "
            f"{exc.__class__.__name__}: {exc}"
        )

        if explicit_terms and match_mode in {"all", "any"}:
            exact_candidates = search_candidate_resume_terms(
                explicit_terms,
                match_mode=match_mode,
                limit=CHAT_EXACT_TERM_RESULT_LIMIT,
                role_id=role_id,
            )
            literal_matches, _ = _literal_matches_on_shortlist(
                exact_candidates,
                explicit_terms,
                match_mode,
                limit,
            )
            ids = [str(item.get("candidate_id")) for item in literal_matches]
            return ExecutionResult(
                _format_evidence_matches(literal_matches),
                ids,
                role_id=role_id,
                validated_parameters={
                    "query": query,
                    "explicit_terms": explicit_terms,
                    "match_mode": match_mode,
                    "role_id": role_id,
                    "limit": limit,
                    "retrieval": "literal_mongo_fallback_qdrant_unavailable",
                },
                result_count=len(ids),
            )

        return ExecutionResult(
            "I couldn't complete the candidate evidence search because semantic resume "
            "retrieval is temporarily unavailable. Please try again shortly.",
            [],
            role_id=role_id,
            validated_parameters={
                "query": query,
                "explicit_terms": explicit_terms,
                "match_mode": match_mode,
                "role_id": role_id,
                "limit": limit,
                "retrieval": "qdrant_first_unavailable",
            },
            result_count=0,
        )

    if not hits:
        return ExecutionResult(
            "I couldn't find candidates whose resumes provide sufficient evidence for that request.",
            [],
            role_id=role_id,
            validated_parameters={
                "query": query,
                "explicit_terms": explicit_terms,
                "match_mode": match_mode,
                "role_id": role_id,
                "limit": limit,
                "retrieval": "qdrant_first",
            },
            result_count=0,
        )

    candidate_pool_limit = min(max(limit * 3, CHAT_RAG_CANDIDATE_LIMIT), 200)
    candidates_payload, shortlisted_ids = _semantic_payload_from_hits(
        hits,
        allowed_candidate_ids=allowed_ids,
        candidate_limit=candidate_pool_limit,
        max_hits_per_candidate=max(2, min(len(explicit_terms) * 2 + 1, 8)),
    )
    if not candidates_payload:
        return ExecutionResult(
            "I couldn't find candidates whose resumes provide sufficient evidence for that request.",
            [],
            role_id=role_id,
            validated_parameters={
                "query": query,
                "explicit_terms": explicit_terms,
                "match_mode": match_mode,
                "role_id": role_id,
                "limit": limit,
                "retrieval": "qdrant_first",
            },
            result_count=0,
        )

    literal_matches: list[dict[str, Any]] = []
    literal_ids: set[str] = set()
    if explicit_terms and match_mode in {"all", "any"}:
        shortlisted_details = get_candidate_details(shortlisted_ids)
        literal_matches, literal_ids = _literal_matches_on_shortlist(
            shortlisted_details,
            explicit_terms,
            match_mode,
            limit,
        )

    semantic_payload = [
        item
        for item in candidates_payload
        if str(item.get("candidate_id")) not in literal_ids
    ]
    semantic_matches, verification_incomplete = _verify_evidence_in_batches(
        query=query,
        explicit_terms=explicit_terms,
        match_mode=match_mode,
        candidates_payload=semantic_payload,
        progress_callback=progress_callback,
    )

    combined: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in literal_matches + semantic_matches:
        candidate_id = str(item.get("candidate_id") or "")
        if not candidate_id or candidate_id in seen:
            continue
        seen.add(candidate_id)
        combined.append(item)
        if len(combined) >= limit:
            break

    text = _format_evidence_matches(combined)
    if verification_incomplete:
        if combined:
            text += (
                "\n\nNote: Some semantically retrieved candidates could not be verified "
                "because the chat model is temporarily unavailable, so this result may be incomplete."
            )
        else:
            text = (
                "I retrieved possible resume matches, but I couldn't verify their evidence "
                "because the chat model is temporarily unavailable. Please retry this search shortly."
            )

    ids = [str(item.get("candidate_id")) for item in combined]
    return ExecutionResult(
        text,
        ids,
        role_id=role_id,
        validated_parameters={
            "query": query,
            "explicit_terms": explicit_terms,
            "match_mode": match_mode,
            "role_id": role_id,
            "limit": limit,
            "retrieval": "qdrant_first",
            "shortlisted_candidates": len(shortlisted_ids),
        },
        result_count=len(ids),
    )


def _assess_requirement_batch(
    *,
    criteria_text: str,
    search_terms: list[str],
    candidates: list[dict[str, Any]],
    progress_callback: Callable[[str], None] | None,
) -> list[dict[str, Any]]:
    if not candidates:
        return []

    allowed_ids = {str(candidate.get("candidate_id") or "") for candidate in candidates}
    canonical_terms = {normalise_label(term): term for term in search_terms if normalise_label(term)}
    payload = {
        "hiring_criteria": criteria_text[:14000],
        "high_signal_requirements": search_terms,
        "candidates": [
            {
                "candidate_id": candidate.get("candidate_id"),
                "resume_text": _clean_resume_for_prompt(candidate.get("resume_text", "")),
            }
            for candidate in candidates
        ],
        "required_output": {
            "assessments": [
                {
                    "candidate_id": "CND-XXXX",
                    "supported_requirements": [
                        {
                            "requirement": "exact item from high_signal_requirements",
                            "evidence_quote": "exact verbatim quote from this candidate resume",
                        }
                    ],
                }
            ]
        },
    }

    parsed = call_chat_json(
        system_prompt=(
            "For each supplied database candidate, identify only high_signal_requirements that are "
            "directly supported by that candidate's resume. requirement MUST exactly correspond to one "
            "provided high_signal_requirements item and evidence_quote MUST be copied verbatim from that "
            "candidate's supplied resume. Equivalent wording may support a requirement only when the exact "
            "resume quote clearly establishes the same concept. Never invent skills, years, projects, or evidence. JSON only."
        ),
        user_prompt=json.dumps(payload, ensure_ascii=False),
        max_tokens=min(2300, max(1000, 520 * len(candidates))),
        temperature=0.0,
        progress_callback=progress_callback,
    )
    raw = parsed.get("assessments")
    if not isinstance(raw, list):
        raise ChatLLMError("Requirement-match response has no assessments array.")

    by_id = {str(candidate.get("candidate_id")): candidate for candidate in candidates}
    output: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        candidate_id = str(item.get("candidate_id") or "")
        if candidate_id not in allowed_ids or candidate_id in seen_ids:
            continue
        candidate = by_id[candidate_id]
        source = _clean_resume_for_prompt(candidate.get("resume_text", ""))
        supported: list[dict[str, str]] = []
        seen_terms: set[str] = set()
        for raw_support in item.get("supported_requirements") or []:
            if not isinstance(raw_support, dict):
                continue
            key = normalise_label(raw_support.get("requirement"))
            canonical = canonical_terms.get(key)
            if not canonical or key in seen_terms:
                continue
            quote = _verified_source_quote(source, raw_support.get("evidence_quote"))
            if not quote:
                continue
            supported.append({"requirement": canonical, "evidence": quote})
            seen_terms.add(key)
        seen_ids.add(candidate_id)

        total_requirements = len(canonical_terms)
        matched_count = len(supported)
        if total_requirements > 0 and matched_count == total_requirements:
            recommendation = "strong_match"
        elif matched_count > 0:
            recommendation = "partial_match"
        else:
            recommendation = "not_match"

        missing = [
            term for key, term in canonical_terms.items() if key not in seen_terms
        ]
        output.append(
            {
                "candidate_id": candidate_id,
                "recommendation": recommendation,
                "supported_requirements": supported,
                "missing_or_unverified": missing,
            }
        )
    return output

def _requirement_assessment_sort_key(item: dict[str, Any]) -> tuple[int, int, int, str]:
    recommendation_rank = {
        "strong_match": 2,
        "partial_match": 1,
        "not_match": 0,
    }.get(str(item.get("recommendation")), 0)
    matched = len(item.get("supported_requirements") or [])
    missing = len(item.get("missing_or_unverified") or [])
    return (recommendation_rank, matched, -missing, str(item.get("candidate_id") or ""))


def _format_requirement_matches(
    assessments: list[dict[str, Any]],
    *,
    limit: int,
) -> tuple[str, list[str]]:
    if not assessments:
        return (
            "I couldn't verify a suitable candidate from the current candidate database for the supplied requirements.",
            [],
        )

    ordered = sorted(assessments, key=_requirement_assessment_sort_key, reverse=True)
    strong = [item for item in ordered if item.get("recommendation") == "strong_match"]
    partial = [item for item in ordered if item.get("recommendation") == "partial_match"]
    if strong:
        selected = strong[:limit]
        heading = "Best fully verified high-signal requirement matches from the current database:"
    elif partial:
        selected = partial[:limit]
        heading = (
            "I couldn't verify a full high-signal match. The closest resume-supported partial matches are:"
        )
    else:
        return (
            "I couldn't verify a suitable candidate from the current candidate database for the supplied requirements.",
            [],
        )

    selected_ids = [str(item.get("candidate_id")) for item in selected]
    identities = {
        str(item.get("candidate_id")): item
        for item in get_candidate_identities(selected_ids)
    }
    lines = [heading, ""]
    returned_ids: list[str] = []
    for index, assessment in enumerate(selected, 1):
        candidate_id = str(assessment.get("candidate_id") or "")
        identity = identities.get(candidate_id)
        if not identity:
            continue
        returned_ids.append(candidate_id)
        lines.append(f"{index}. {_format_identity(identity)}")
        supported = list(assessment.get("supported_requirements") or [])
        if supported:
            lines.append("   Verified requirement evidence:")
            for support in supported[:12]:
                lines.append(
                    f"   - {support.get('requirement')}: {support.get('evidence')}"
                )
        missing = list(assessment.get("missing_or_unverified") or [])
        if missing:
            lines.append("   Missing/unverified high-signal requirements: " + "; ".join(missing[:12]))
        lines.append("   Experience duration: not independently inferred by this grounded matching path.")
    return "\n".join(lines), returned_ids

def _execute_requirement_match(
    params: dict[str, Any],
    *,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    criteria_text = str(params.get("criteria_text") or "").strip()
    search_terms = [
        str(value).strip()
        for value in params.get("search_terms") or []
        if str(value).strip()
    ][:12]
    limit = max(1, min(int(params.get("limit") or 5), 10))

    identities = list_candidate_identities()
    allowed_ids = {str(item.get("candidate_id") or "") for item in identities}
    if not allowed_ids:
        return ExecutionResult(
            "There are no candidates in the current database to evaluate against those requirements.",
            [],
            validated_parameters={
                "criteria_text": criteria_text,
                "search_terms": search_terms,
                "limit": limit,
                "retrieval": "qdrant_first_requirement_match",
            },
            result_count=0,
        )

    try:
        hits = _collect_qdrant_hits(
            query=criteria_text,
            explicit_terms=search_terms,
            allowed_candidate_ids=allowed_ids,
            limit=max(limit, CHAT_RAG_CANDIDATE_LIMIT),
        )
    except Exception:
        return ExecutionResult(
            "I couldn't compare the supplied requirements with candidate resumes because "
            "semantic resume retrieval is temporarily unavailable. Please try again shortly.",
            [],
            validated_parameters={
                "criteria_text": criteria_text,
                "search_terms": search_terms,
                "limit": limit,
                "retrieval": "qdrant_first_requirement_match_unavailable",
            },
            result_count=0,
        )

    if not hits:
        return ExecutionResult(
            "I couldn't find any current database candidate with sufficiently relevant resume "
            "evidence for the supplied requirements.",
            [],
            validated_parameters={
                "criteria_text": criteria_text,
                "search_terms": search_terms,
                "limit": limit,
                "retrieval": "qdrant_first_requirement_match",
            },
            result_count=0,
        )

    candidate_pool_limit = min(max(limit * 3, CHAT_RAG_CANDIDATE_LIMIT), 30)
    _, shortlisted_ids = _semantic_payload_from_hits(
        hits,
        allowed_candidate_ids=allowed_ids,
        candidate_limit=candidate_pool_limit,
        max_hits_per_candidate=8,
    )
    if not shortlisted_ids:
        return ExecutionResult(
            "I couldn't find any current database candidate with sufficiently relevant resume "
            "evidence for the supplied requirements.",
            [],
            validated_parameters={
                "criteria_text": criteria_text,
                "search_terms": search_terms,
                "limit": limit,
                "retrieval": "qdrant_first_requirement_match",
            },
            result_count=0,
        )

    shortlisted = get_candidate_details(shortlisted_ids)
    assessments: list[dict[str, Any]] = []
    verification_failed = False
    total = len(shortlisted)
    for start in range(0, total, CHAT_DETAIL_BATCH_SIZE):
        batch = shortlisted[start:start + CHAT_DETAIL_BATCH_SIZE]
        if total > CHAT_DETAIL_BATCH_SIZE:
            _progress(
                progress_callback,
                f"Evaluating shortlisted candidates {start + 1}-{start + len(batch)} of {total} against the supplied requirements...",
            )
        try:
            assessments.extend(
                _assess_requirement_batch(
                    criteria_text=criteria_text,
                    search_terms=search_terms,
                    candidates=batch,
                    progress_callback=progress_callback,
                )
            )
        except ChatLLMError:
            verification_failed = True

    if not assessments:
        if verification_failed:
            return ExecutionResult(
                "I retrieved possible database candidates, but I couldn't verify their suitability "
                "against the supplied requirements because the chat model is temporarily unavailable. "
                "Please try again shortly.",
                [],
                validated_parameters={
                    "criteria_text": criteria_text,
                    "search_terms": search_terms,
                    "limit": limit,
                    "retrieval": "qdrant_first_requirement_match",
                    "shortlisted_candidates": len(shortlisted_ids),
                    "verification_incomplete": True,
                },
                result_count=0,
            )
        return ExecutionResult(
            "I couldn't verify a suitable candidate from the current candidate database for "
            "the supplied requirements.",
            [],
            validated_parameters={
                "criteria_text": criteria_text,
                "search_terms": search_terms,
                "limit": limit,
                "retrieval": "qdrant_first_requirement_match",
                "shortlisted_candidates": len(shortlisted_ids),
            },
            result_count=0,
        )

    text, candidate_ids = _format_requirement_matches(assessments, limit=limit)
    if verification_failed and candidate_ids:
        text += (
            "\n\nNote: Some shortlisted candidates could not be verified because the chat "
            "model was temporarily unavailable, so the result may be incomplete."
        )

    return ExecutionResult(
        text,
        candidate_ids,
        validated_parameters={
            "criteria_text": criteria_text,
            "search_terms": search_terms,
            "limit": limit,
            "retrieval": "qdrant_first_requirement_match",
            "shortlisted_candidates": len(shortlisted_ids),
            "verification_incomplete": verification_failed,
        },
        result_count=len(candidate_ids),
    )


def _execute_unsupported_database_request(query: str) -> ExecutionResult:
    return ExecutionResult(
        "That question depends on hiring-system data that the chatbot does not currently have a safe retrieval tool for. I won't guess or invent an answer.",
        [],
        validated_parameters={"query": query},
    )


def _execute_general_response(
    query: str,
    chat_history: list[dict[str, str]] | None,
    *,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    history = _compact_history(chat_history)
    try:
        answer = call_chat_text(
            system_prompt=(
                "You are an HR assistant. This request requires no candidate or role retrieval. "
                "Answer directly. The conversation context contains only prior user requests and is "
                "not evidence about stored hiring-system records. Do not claim stored records were "
                "searched and do not invent candidate information."
            ),
            user_prompt=f"CONVERSATION:\n{history}\n\nHR QUERY:\n{query}",
            max_tokens=1000,
            temperature=0.2,
            progress_callback=progress_callback,
        )
    except ChatLLMError:
        answer = (
            "I couldn't generate that response because the chat model is temporarily "
            "unavailable. Please try again shortly."
        )
    return ExecutionResult(answer, [])


def _execute_decision(
    decision: ToolDecision,
    *,
    user_query: str,
    chat_history: list[dict[str, str]] | None,
    session: ChatSessionState,
    progress_callback: Callable[[str], None] | None,
) -> ExecutionResult:
    operation = decision.operation
    params = decision.parameters
    if operation == "list_candidates":
        return _execute_list_candidates(params)
    if operation == "count_candidates":
        return _execute_count_candidates(params)
    if operation == "count_candidates_by_role":
        return _execute_count_candidates_by_role(params)
    if operation == "rank_candidates":
        return _execute_rank_candidates(params)
    if operation == "get_candidate_details":
        return _execute_candidate_details(
            params,
            user_query=user_query,
            session=session,
            progress_callback=progress_callback,
        )
    if operation == "get_candidate_stored_data":
        return _execute_candidate_stored_data(
            params,
            user_query=user_query,
            session=session,
        )
    if operation == "list_roles":
        return _execute_list_roles(params)
    if operation == "get_role_details":
        return _execute_role_details(
            params,
            user_query=user_query,
            progress_callback=progress_callback,
        )
    if operation == "compare_top_candidates":
        return _execute_compare_top(
            params,
            user_query=user_query,
            progress_callback=progress_callback,
        )
    if operation == "search_candidate_evidence":
        return _execute_candidate_evidence_search(
            params,
            progress_callback=progress_callback,
        )
    if operation == "match_candidates_to_requirements":
        return _execute_requirement_match(
            params,
            progress_callback=progress_callback,
        )
    if operation == "unsupported_database_request":
        return _execute_unsupported_database_request(
            str(params.get("query") or user_query)
        )
    if operation == "general_response":
        return _execute_general_response(
            str(params.get("query") or user_query),
            chat_history,
            progress_callback=progress_callback,
        )
    raise RuntimeError(f"Unsupported operation: {operation}")


def _update_session(
    session: ChatSessionState,
    decision: ToolDecision,
    result: ExecutionResult,
) -> None:
    session.last_operation = decision.operation
    if result.role_id:
        session.active_role_id = result.role_id
    if result.candidate_ids:
        session.last_result_candidate_ids = list(result.candidate_ids)
        if decision.operation in {
            "get_candidate_details",
            "get_candidate_stored_data",
            "compare_top_candidates",
            "search_candidate_evidence",
            "match_candidates_to_requirements",
        }:
            session.active_candidate_ids = list(result.candidate_ids)


def get_hr_chat_response(
    user_query: str,
    chat_history: list[dict[str, str]] | None = None,
    stream: bool = False,
    *,
    session_key: str | None = None,
    progress_callback: Callable[[str], None] | None = None,
):
    query = str(user_query or "").strip()
    if not query:
        return _stream_or_text("Please enter a query.", stream)

    session = _session_for(session_key)
    recent_conversation = _compact_history(chat_history)

    try:
        decision = route_query(
            query,
            session,
            recent_conversation=recent_conversation,
            progress_callback=progress_callback,
        )
    except (ChatLLMError, ValueError):
        return _stream_or_text(
            "I couldn't interpret that request right now. Please rephrase it or try again shortly.",
            stream,
        )

    try:
        result = _execute_decision(
            decision,
            user_query=query,
            chat_history=chat_history,
            session=session,
            progress_callback=progress_callback,
        )
        _update_session(session, decision, result)
        return _stream_or_text(result.text, stream)
    except ChatLLMError:
        return _stream_or_text(
            "I couldn't complete that request because the chat model is temporarily unavailable. "
            "Please try again shortly.",
            stream,
        )
    except Exception:
        return _stream_or_text(
            "I couldn't complete that request because a required backend service is temporarily "
            "unavailable. Please try again shortly.",
            stream,
        )
