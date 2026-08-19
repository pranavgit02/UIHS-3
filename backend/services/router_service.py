from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from services.chat_config import (
    CHAT_MAX_DETAIL_CANDIDATES,
    CHAT_MAX_RANK_LIMIT,
    CHAT_RAG_CANDIDATE_LIMIT,
)
from services.chat_llm_service import (
    ChatLLMError,
    ChatToolValidationError,
    choose_tool_call,
    choose_tool_call_json_repair,
)
from services.chat_mongo_service import list_candidate_identities, list_roles, normalise_label
from services.chat_session import ChatSessionState


@dataclass
class ToolDecision:
    operation: str
    parameters: dict[str, Any]
    source: str = "chat_llm_tool_call"


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_candidates",
            "description": (
                "List candidate IDs, names and applied roles. Use scope='role' when the "
                "user restricts the request to one role, including loose wording such as "
                "'python role' or 'AI opening'. Use scope='all' only for all candidates."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["all", "role"]},
                    "role": {
                        "type": "string",
                        "description": (
                            "Exact known role name when scope='role'. Use the literal "
                            "string ALL when scope='all'. Never use null."
                        ),
                    },
                },
                "required": ["scope", "role"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "count_candidates",
            "description": "Count all candidates or candidates for one role.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["all", "role"]},
                    "role": {
                        "type": "string",
                        "description": (
                            "Exact known role name when scope='role'. Use ALL when "
                            "scope='all'. Never use null."
                        ),
                    },
                },
                "required": ["scope", "role"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "count_candidates_by_role",
            "description": (
                "Count candidates separately for every role. Use this for wording such as "
                "'how many candidates are there for each role', 'candidate count by role', "
                "'per-role applicant counts', or 'break down candidates by role'. Do NOT "
                "collapse this request into one total count."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["ALL", "open"],
                        "description": "ALL for every stored role, open for open roles only.",
                    }
                },
                "required": ["status"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rank_candidates",
            "description": (
                "Return top N candidates for one applied role using only the stored "
                "results.fitment_score for selection/order. Never use fitment components "
                "as evidence for strengths."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "role": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": ["role", "limit"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_candidate_details",
            "description": (
                "Summarize/details/profile/strengths/projects/experience for named or "
                "previously selected candidates. Candidate names/IDs go in selectors. "
                "For a follow-up about the active candidate, selectors may be empty. "
                "For 'first N from previous list', set use_previous_results=true."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "selectors": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "use_previous_results": {"type": "boolean"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                    "detail_level": {
                        "type": "string",
                        "enum": ["brief", "standard", "detailed"],
                    },
                },
                "required": [
                    "selectors",
                    "use_previous_results",
                    "limit",
                    "detail_level",
                ],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_candidate_stored_data",
            "description": (
                "Read a named candidate's directly stored non-resume facts from one tightly "
                "allowlisted topic. Use application for added-at/HR ID/application metadata; "
                "ats for stored ATS score/method/manual-override flag; fitment for current stored "
                "fitment score/method/scored-at/stale flag only; schedule for the current stored "
                "status/interview_details; interviews for completed interview records/ratings/comments; "
                "lifecycle for selected/rejected/joined/not-joined flags; offer_status only for whether "
                "an offer was generated. Do not use this for resume strengths/projects, global lists, "
                "contact data, fitment analysis internals, offer_details, or interview_aggregate prose. "
                "For a follow-up about the active candidate, selectors may be empty."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "selectors": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "topic": {
                        "type": "string",
                        "enum": [
                            "application",
                            "ats",
                            "fitment",
                            "schedule",
                            "interviews",
                            "lifecycle",
                            "offer_status",
                        ],
                    },
                    "round": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                        "description": "Completed interview round to return; use 0 when no specific round was requested.",
                    },
                },
                "required": ["selectors", "topic", "round"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_roles",
            "description": "List roles and report the stored role count. Use status='open' for currently open roles; otherwise all. Use this also for questions such as 'how many roles are there?'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "all"]}
                },
                "required": ["status"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_role_details",
            "description": (
                "Answer about a role's description, responsibilities or requirements. "
                "This reads the normal job_description created for the role, not the "
                "separate fitment scoring JD."
            ),
            "parameters": {
                "type": "object",
                "properties": {"role": {"type": "string"}},
                "required": ["role"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_top_candidates",
            "description": (
                "Compare top N candidates for one role. Fitment score selects/orders "
                "the candidates; actual comparison strengths come only from their resumes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "role": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 2, "maximum": 10},
                },
                "required": ["role", "limit"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_candidate_evidence",
            "description": (
                "Find candidates by resume evidence: explicit skills/technologies, "
                "experience, projects, responsibilities, domains, or meaning-based work. "
                "Put literal user-named technologies/skills in explicit_terms. For "
                "'A and B', match_mode='all'; for 'A or B', match_mode='any'; for "
                "meaning-based experience with no required literal terms, use 'semantic'. "
                "A role restriction may also be supplied. Short suitability wording around a named technology, such as 'who is suitable for FastAPI?', is an explicit-term search, not a semantic-only search."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "explicit_terms": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "match_mode": {
                        "type": "string",
                        "enum": ["all", "any", "semantic"],
                    },
                    "role": {
                        "type": "string",
                        "description": (
                            "Exact known role name when role-scoped. Use the literal "
                            "string ALL when no role restriction was requested. Never use null."
                        ),
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": [
                    "query",
                    "explicit_terms",
                    "match_mode",
                    "role",
                    "limit",
                ],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "match_candidates_to_requirements",
            "description": (
                "Use when the user supplies or pastes a job description, role requirements, "
                "mandatory skills, responsibilities, or a hiring brief and asks which existing "
                "database candidate is suitable/best/closest for it. This is an ad-hoc candidate "
                "match against the supplied criteria; the role does NOT need to exist in the roles "
                "collection. Never invent candidates. Put the full supplied criteria in criteria_text "
                "and the most important named technical requirements in search_terms."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "criteria_text": {"type": "string"},
                    "search_terms": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Up to 12 high-signal named requirements from the supplied criteria, "
                            "for example C++, Qt, QML, STL, multithreading, GDB, CMake. Use [] only "
                            "when the request contains no useful named requirements."
                        ),
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["criteria_text", "search_terms", "limit"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "unsupported_database_request",
            "description": (
                "Use when the user asks for facts from the hiring-system database but no "
                "available tool can fully retrieve those facts. Examples include HR records, "
                "scheduled interview/round data, interviewer assignments, offer records, or a "
                "compound database request that cannot be fully answered by one supported tool. "
                "Never guess these facts and never route them to general_response."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "general_response",
            "description": (
                "Answer a conversational/general HR question that requires no candidate "
                "or role retrieval."
            ),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
]


_ROUTER_SYSTEM_PROMPT = """You are the intent and operation router for an HR hiring chatbot.
For every normal user query, interpret the user's meaning and choose exactly one provided function. Do not answer the user directly.

Important behavior:
- EVERY normal user prompt is routed by you before deterministic fallback rules are considered.
- Use the known roles supplied by the application to understand paraphrases. If the known role is 'Python Developer', 'python role', 'python opening' and 'python applicants' normally mean that role. If the known role is 'AI Engineer', 'AI role' can mean that role.
- For list_candidates and count_candidates, role is ALWAYS a string. When scope='all', use role='ALL'. Never emit role=null.
- For search_candidate_evidence, role is ALWAYS a string. Use role='ALL' when the request is not restricted to a role. Never emit role=null.
- Never silently drop a role restriction. A role-specific list/count/search must remain role-specific.
- Examples:
  * 'List all candidates' -> list_candidates(scope='all', role='ALL')
  * 'Show all candidates applied for python role' -> list_candidates(scope='role', role='Python Developer') when that is the matching known role
  * 'How many candidates are there for devops role?' -> count_candidates(scope='role', role='DevOps Engineer') when that is the matching known role
  * 'How many roles are there?' / 'How many roles in total?' -> list_roles(status='all')
  * 'Who has Python and FastAPI skills?' -> search_candidate_evidence(query=<original request>, explicit_terms=['Python','FastAPI'], match_mode='all', role='ALL', limit=<reasonable limit>)
  * 'Who has AWS or Azure?' -> search_candidate_evidence(query=<original request>, explicit_terms=['AWS','Azure'], match_mode='any', role='ALL', limit=<reasonable limit>)
  * 'Python role candidates with PostgreSQL' -> search_candidate_evidence(... role='Python Developer', explicit_terms=['PostgreSQL'], match_mode='all')
- Candidate list/count/role/ranking operations are structured database operations after you choose the operation.
- 'How many candidates are there for each role?', 'count candidates by role', 'per-role counts', and equivalent breakdown requests MUST use count_candidates_by_role(status='ALL'); count_candidates(scope='all') is only one grand total.
- Global HR records, global scheduled-interview/round queries, global interviewer-assignment queries, offer_details, contact-data requests, and other hiring-system records with no provided retrieval tool MUST use unsupported_database_request. Candidate-specific current schedule, completed interview records, lifecycle flags and offer-generated status are supported only through get_candidate_stored_data. Never answer unsupported database facts from memory or general_response.
- If a database question asks for multiple distinct operations and no single provided tool fully answers it, use unsupported_database_request rather than returning a partial answer.
- Use stored fitment score only for role-based top-N/ranking or selecting candidates for a top-N comparison. Do not use fitment components to describe skills or strengths.
- Candidate details, strengths, experience and project explanations must be grounded in resume text retrieved later by the application.
- Candidate-specific directly stored facts use get_candidate_stored_data. Examples:
  * 'What is Ananya Das's ATS score?' -> topic='ats'
  * 'When was CND-123 added?' -> topic='application'
  * 'What is Ananya's current fitment score?' -> topic='fitment'
  * 'Who is Ananya scheduled to interview with?' / 'When is her interview?' -> topic='schedule'
  * 'Show Ananya's completed interview feedback' / 'What rating did she get in round 1?' -> topic='interviews' and round=0/1
  * 'Is Ananya selected/rejected/joined/not joined?' -> topic='lifecycle'
  * 'Was an offer generated for Ananya?' -> topic='offer_status'
- get_candidate_stored_data is strictly candidate-specific. Global queries such as 'Which interviews are scheduled today?' remain unsupported_database_request.
- Do not use get_candidate_stored_data for contact details, offer_details, fitment matched_skills/gaps/suggestions/requirement analysis, or interview_aggregate strengths/weaknesses.
- Questions asking why a candidate was selected/rejected, whether a particular interview round was passed/failed/cleared, or other facts not directly stored must use unsupported_database_request. Do not infer them from ratings or flags.
- Skill and technology filtering IS supported through search_candidate_evidence.
- If the user PASTES a job description / mandatory skills / responsibilities / hiring brief and asks to find, recommend, identify, choose, or suggest a suitable/best/closest EXISTING candidate, use match_candidates_to_requirements. The role does not have to exist in known_roles. Never route that request to general_response.
- Example: a pasted 'C++ / Qt Developer' JD followed by 'Find a candidate suitable for this role' -> match_candidates_to_requirements(criteria_text=<the supplied JD and request>, search_terms=['C++','Qt','Qt Widgets','QML','STL','Multithreading','Memory Management','GDB','Git','CMake'], limit=5).
- match_candidates_to_requirements must only select from database candidates later returned by the application. You are only choosing the operation and extracting criteria; never fabricate candidate names.
- For explicit terms like 'Python and FastAPI', include those requested concepts in explicit_terms and use match_mode='all'. For 'Python or FastAPI', use 'any'.
- Short suitability questions around a named technology are explicit skill searches. 'Who is suitable for FastAPI?' -> search_candidate_evidence(query=<original request>, explicit_terms=['FastAPI'], match_mode='all', role='ALL', limit=<reasonable limit>). Do not make this semantic-only.
- For meaning-based experience such as productionizing ML, deployment incidents, inference latency, monitoring/retraining, or similarity to a project description, use match_mode='semantic' and explicit_terms=[].
- Do not confuse a role label with a skill filter. 'Show candidates for the python role' is a role-filtered candidate list, not a Python skill search.
- Candidate identity requests must use get_candidate_details, not semantic search.
- A nonexistent name must remain nonexistent; never substitute a similar candidate.
- Role details use the normal stored job description. The separate fitment scoring JD is not a conversational role-description source.
- Use recent conversation and structured session state for corrections and follow-ups.
- recent_conversation contains prior USER requests only. Treat it as conversational intent context, never as database evidence.
- If pending_disambiguation_choices is non-empty, a short reply such as '1', '2', a candidate ID, or a role name should select that pending candidate via get_candidate_details.
- General questions needing no stored data use general_response.
- Never create MongoDB syntax.
- Never request or use contact fields, resume_file, offer_details, matched_skills, gap_analysis, suggestions, requirement_analysis, score_calculation, or other fitment-analysis internals. ATS, schedule, completed-interview and lifecycle fields are accessible only through the narrowly allowlisted get_candidate_stored_data operation.
"""


_GENERIC_ROLE_WORDS = {
    "role",
    "roles",
    "job",
    "jobs",
    "position",
    "positions",
    "opening",
    "openings",
    "candidate",
    "candidates",
    "applicant",
    "applicants",
    "developer",
    "engineer",
}


def _optional_role_parameter(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    key = normalise_label(text)
    if key in {"all", "all roles", "any role", "any roles", "all candidates"}:
        return None
    return text


def _role_in_query(query: str) -> str | None:
    """Best-effort resolver used only after LLM routing/repair fails."""
    normalised_query = normalise_label(query)
    padded_query = f" {normalised_query} "
    roles = list_roles()

    exact_matches = []
    for role in roles:
        role_name = normalise_label(role.get("role"))
        if role_name and f" {role_name} " in padded_query:
            exact_matches.append(str(role.get("role")))
    if len(exact_matches) == 1:
        return exact_matches[0]

    # Bare technology words must not silently become role filters. For example,
    # "Who has Python and FastAPI skills?" is an all-role skill search, not a
    # Python Developer role restriction. Full role names above are still safe;
    # shorthand role matching below requires role/application context.
    explicit_role_marker = bool(
        re.search(r"\b(role|job|position|opening|vacancy)\b", normalised_query, re.I)
    )
    if (
        re.search(r"\b(with|having|skills?|who\s+has)\b", normalised_query, re.I)
        and not explicit_role_marker
    ):
        return None

    role_context = bool(
        explicit_role_marker
        or re.search(
            r"\b(applicants?|applied|applying)\b",
            normalised_query,
            re.I,
        )
    )
    if not role_context:
        return None

    query_tokens = set(normalised_query.split())
    short_matches = []
    for role in roles:
        role_label = str(role.get("role") or "")
        role_tokens = set(normalise_label(role_label).split())
        distinctive = role_tokens - _GENERIC_ROLE_WORDS
        if distinctive and distinctive.issubset(query_tokens):
            short_matches.append(role_label)
    return short_matches[0] if len(short_matches) == 1 else None


def _extract_limit(query: str, default: int) -> int:
    for pattern in (
        r"\btop\s+(\d+)\b",
        r"\bfirst\s+(\d+)\b",
        r"\b(\d+)\s+candidates?\b",
    ):
        match = re.search(pattern, query, re.IGNORECASE)
        if match:
            return max(1, int(match.group(1)))
    number_words = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
    }
    lower = query.lower()
    for word, value in number_words.items():
        if re.search(rf"\btop\s+{word}\b|\bfirst\s+{word}\b", lower):
            return value
    return default


def _fallback_evidence_parameters(query: str, role: str | None) -> dict[str, Any] | None:
    """Conservative explicit-skill parser used only after LLM routing fails."""
    capture = None
    for pattern in (
        r"\b(?:with|having)\s+(.+?)(?:\s+skills?)?[?.!]*$",
        r"\bhas\s+(.+?)\s+skills?\b",
        r"\bskills?\s+(?:in|like|including)\s+(.+?)[?.!]*$",
    ):
        match = re.search(pattern, query.strip(), re.IGNORECASE)
        if match:
            capture = match.group(1).strip()
            break
    if not capture:
        return None

    match_mode = (
        "any"
        if re.search(r"\s+or\s+", capture, re.I)
        and not re.search(r"\s+and\s+", capture, re.I)
        else "all"
    )
    parts = re.split(r"\s*(?:,|\band\b|\bor\b|&)\s*", capture, flags=re.I)
    terms = []
    for part in parts:
        value = part.strip(" .?!")
        if value and normalise_label(value) not in {"skill", "skills"}:
            terms.append(value)
    terms = list(dict.fromkeys(terms))[:12]
    if not terms:
        return None
    return {
        "query": query,
        "explicit_terms": terms,
        "match_mode": match_mode,
        "role": role,
        "limit": CHAT_RAG_CANDIDATE_LIMIT,
    }


def _fallback_short_who_has_parameters(
    query: str, role: str | None
) -> dict[str, Any] | None:
    """Handle short explicit-skill questions such as 'Who has Kubernetes?'.

    Meaning-based experience requests stay on the semantic path instead of
    being converted into literal skill terms.
    """
    match = re.match(r"^\s*who\s+has\s+(.+?)\s*[?.!]*$", str(query or ""), re.IGNORECASE)
    if not match:
        return None
    capture = match.group(1).strip()
    if not capture or len(capture) > 100:
        return None
    if re.search(
        r"\b(experience|worked\s+on|built|handled|productioni[sz]|deployment|incident|"
        r"monitoring|retraining|similar\s+to|responsible\s+for)\b",
        capture,
        re.IGNORECASE,
    ):
        return None

    match_mode = (
        "any"
        if re.search(r"\s+or\s+", capture, re.I)
        and not re.search(r"\s+and\s+", capture, re.I)
        else "all"
    )
    parts = re.split(r"\s*(?:,|\band\b|\bor\b|&)\s*", capture, flags=re.I)
    terms: list[str] = []
    for part in parts:
        value = re.sub(r"\s+skills?$", "", part.strip(" .?!"), flags=re.I).strip()
        if value and normalise_label(value) not in {"skill", "skills"}:
            terms.append(value)
    terms = list(dict.fromkeys(terms))[:12]
    if not terms:
        return None
    return {
        "query": query,
        "explicit_terms": terms,
        "match_mode": match_mode,
        "role": role,
        "limit": CHAT_RAG_CANDIDATE_LIMIT,
    }



def _fallback_suitability_evidence_parameters(
    query: str,
    role: str | None,
) -> dict[str, Any] | None:
    """Recognize short suitability questions that name literal technologies."""
    text = str(query or "").strip()
    patterns = (
        r"^\s*who\s+(?:is|would\s+be)\s+(?:most\s+|best\s+)?"
        r"(?:suitable|good|qualified)\s+for\s+(.+?)\s*[?.!]*$",
        r"^\s*(?:find|show|give\s+me)\s+(?:me\s+)?(?:a\s+)?"
        r"(?:candidate|applicant|someone|person)\s+(?:who\s+is\s+)?"
        r"(?:suitable|good|qualified)\s+for\s+(.+?)\s*[?.!]*$",
    )

    capture = None
    for pattern in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            capture = match.group(1).strip()
            break

    if not capture or len(capture) > 100:
        return None

    normalized_capture = normalise_label(capture)
    if normalized_capture in {
        "this role",
        "this job",
        "this position",
        "the role",
        "the job",
        "the position",
    }:
        return None

    if re.search(
        r"\b(experience|responsibilities|mandatory|required|preferred|years?|"
        r"job description|requirements?)\b",
        capture,
        re.IGNORECASE,
    ):
        return None

    match_mode = (
        "any"
        if re.search(r"\s+or\s+", capture, re.I)
        and not re.search(r"\s+and\s+", capture, re.I)
        else "all"
    )
    parts = re.split(r"\s*(?:,|\band\b|\bor\b|&)\s*", capture, flags=re.I)

    terms: list[str] = []
    for part in parts:
        value = re.sub(
            r"\s+(?:skills?|technology|technologies)$",
            "",
            part.strip(" .?!"),
            flags=re.I,
        ).strip()
        if value and normalise_label(value) not in {"skill", "skills"}:
            terms.append(value)

    terms = list(dict.fromkeys(terms))[:12]
    if not terms:
        return None

    return {
        "query": query,
        "explicit_terms": terms,
        "match_mode": match_mode,
        "role": role,
        "limit": CHAT_RAG_CANDIDATE_LIMIT,
    }


def _looks_like_candidate_search_request(query: str) -> bool:
    lower = str(query or "").lower()
    patterns = (
        r"\b(?:find|recommend|identify|suggest|choose|select|give\s+me|show\s+me)\b[\s\S]{0,120}\b(?:candidate|candidates|applicant|applicants|someone|person)\b",
        r"\b(?:candidate|candidates|applicant|applicants)\b[\s\S]{0,120}\b(?:suitable|best\s+fit|best\s+match|closest\s+match|qualified|fit\s+for)\b",
        r"\bwho\b[\s\S]{0,100}\b(?:suitable|qualified|best\s+fit|best\s+match)\b",
    )
    return any(re.search(pattern, lower, re.IGNORECASE) for pattern in patterns)


def _looks_like_requirement_match_query(query: str) -> bool:
    text = str(query or "")
    lower = text.lower()
    if not _looks_like_candidate_search_request(text):
        return False
    structured_markers = (
        "mandatory skills",
        "key responsibilities",
        "good to have",
        "job description",
        "requirements:",
        "experience:",
        "responsibilities:",
        "skills:",
    )
    suitability_markers = re.search(
        r"\b(suitable|best\s+fit|best\s+match|closest\s+match|match\s+for\s+this|fit\s+for\s+this|for\s+this\s+role)\b",
        lower,
    )
    return bool(suitability_markers) and (
        any(marker in lower for marker in structured_markers) or len(text) >= 350
    )


def _fallback_requirement_terms(query: str) -> list[str]:
    """Conservative headings-based extraction used only after both LLM routes fail."""
    lines = [re.sub(r"\s+", " ", line).strip(" -•\t") for line in str(query or "").splitlines()]
    terms: list[str] = []
    capture = False
    for line in lines:
        if not line:
            continue
        key = normalise_label(line.rstrip(":"))
        if key in {"mandatory skills", "required skills", "requirements"}:
            capture = True
            continue
        if key in {"good to have", "preferred skills", "key responsibilities", "responsibilities"}:
            capture = False
            continue
        if capture and len(line) <= 110:
            value = line.rstrip(".")
            if value and value not in terms:
                terms.append(value)
        if len(terms) >= 12:
            break
    return terms[:12]



def _looks_like_grouped_role_count(query: str) -> bool:
    lower = str(query or "").lower()
    has_count = bool(re.search(r"\b(how many|count|counts|number of|breakdown|break down)\b", lower))
    has_people = bool(re.search(r"\b(candidates?|applicants?)\b", lower))
    has_role = bool(re.search(r"\b(roles?|positions?|openings?)\b", lower))
    grouped = bool(
        re.search(r"\b(each|every|per|by)\s+(?:the\s+)?(?:roles?|positions?|openings?)\b", lower)
        or re.search(r"\b(?:roles?|positions?|openings?)\s*(?:wise|breakdown|break down)\b", lower)
    )
    return has_count and has_people and has_role and grouped


def _candidate_stored_data_topic(query: str) -> str | None:
    """High-confidence topic classifier used only as a post-LLM safety fallback."""
    lower = str(query or "").lower()

    # These questions require facts the current schema does not store directly.
    # Do not downgrade them into a nearby boolean/status answer.
    if re.search(r"\b(why|reason|caused|cause of|passed|failed|cleared)\b", lower):
        return None

    if re.search(r"\bats\b|applicant tracking system", lower):
        return "ats"
    if re.search(r"\bfitment\b", lower):
        return "fitment"
    if re.search(
        r"\b(offer generated|generated (?:an |the )?offer|offer (?:has )?been generated|has (?:an |the )?offer)\b",
        lower,
    ):
        return "offer_status"
    if re.search(
        r"\b(selected|rejected|joined|not joined|didn['’]?t join|did not join)\b",
        lower,
    ):
        return "lifecycle"
    if re.search(
        r"\b(interview feedback|completed interview|completed interviews|interview ratings?|"
        r"communication rating|problem[- ]solving rating|domain[- ]knowledge rating|"
        r"interviewer comments?|comments? (?:for|from) round|rating (?:for|in) round|"
        r"feedback submitted|interviewer id conducted)\b",
        lower,
    ) or (
        re.search(r"\bround\s*(?:l)?\s*\d+\b", lower)
        and re.search(r"\b(rating|ratings|feedback|comments?|interviewer id|conducted)\b", lower)
    ):
        return "interviews"
    if re.search(
        r"\b(scheduled interview|scheduled to interview|scheduled for an? interview|"
        r"interview scheduled|scheduled round|scheduled interviewer|meeting link|meeting url|"
        r"scheduled date|scheduled time|who (?:is|will be) interviewing|who scheduled|next interviewer)\b",
        lower,
    ) or ("scheduled" in lower and re.search(r"\b(interview|interviewer|round)\b", lower)):
        return "schedule"
    if re.search(
        r"\b(when (?:was|did).{0,50}(?:added|applied)|added (?:on|at|date)|application date|"
        r"candidate added|stored hr id|hr id that added)\b",
        lower,
    ):
        return "application"
    return None


def _looks_like_candidate_stored_data_request(query: str) -> bool:
    topic = _candidate_stored_data_topic(query)
    if not topic:
        return False
    text = str(query or "")
    lower = text.lower()
    # Keep conceptual questions such as "What is an ATS score?" on the existing
    # general-response path. Candidate-specific wording, IDs, possessives or
    # candidate pronouns are required for this retrieval operation.
    return bool(
        re.search(r"\bCND[-\s]?\d+\b", text, re.I)
        or re.search(r"\b(candidate|applicant)\b", lower)
        or re.search(r"\b(he|she|his|her|their|this candidate|that candidate)\b", lower)
        or re.search(r"\b(?:for|of|about)\s+[A-Za-z0-9_+.-]+(?:\s+[A-Za-z0-9_+.-]+){0,3}", text, re.I)
        or re.search(r"\b[A-Za-z0-9_+.-]+(?:\s+[A-Za-z0-9_+.-]+){0,3}[’']s\s+", text)
        or re.search(r"(?i:\b(?:is|has|did|was|when was|when did|who is)\s+)[A-Z][A-Za-z0-9_-]+(?:\s+[A-Z][A-Za-z0-9_-]+){0,2}\b", text)
        or re.search(r"(?i:\b(?:interviewing|interviewed|selected|rejected|joined)\s+)[A-Z][A-Za-z0-9_-]+(?:\s+[A-Z][A-Za-z0-9_-]+){0,2}\b", text)
    )


def _fallback_stored_data_selectors(query: str, session: ChatSessionState) -> list[str]:
    """Resolve obvious candidate references without fuzzy guessing.

    Existing candidate identities are checked first, which is both safer and more
    accurate than trying to parse arbitrary English name spans. If no stored name
    appears, only a few conservative name patterns are attempted.
    """
    text = str(query or "").strip()
    ids = re.findall(r"\bCND[-\s]?\d+\b", text, re.IGNORECASE)
    if ids:
        return ids[:10]

    if session.active_candidate_ids and re.search(
        r"\b(he|she|his|her|their|they|this candidate|that candidate)\b",
        text,
        re.IGNORECASE,
    ):
        return []

    query_norm = normalise_label(text)
    padded = f" {query_norm} "
    matched_names: list[str] = []
    seen_names: set[str] = set()
    for candidate in list_candidate_identities():
        raw_name = str(candidate.get("name") or "").strip()
        name_norm = normalise_label(raw_name)
        if not raw_name or not name_norm:
            continue
        if f" {name_norm} " in padded and name_norm not in seen_names:
            matched_names.append(raw_name)
            seen_names.add(name_norm)
        if len(matched_names) >= 10:
            break
    if matched_names:
        return matched_names

    # Nonexistent-name safety: parse only tightly-shaped capitalized names so a
    # no-such-candidate response remains possible without swallowing query words.
    possessive = re.search(
        r"\b([A-Z][A-Za-z0-9_-]*(?:\s+[A-Z][A-Za-z0-9_-]+){0,2})[’']s\b",
        text,
    )
    if possessive:
        return [possessive.group(1).strip()]

    direct = re.search(
        r"(?i:\b(?:when\s+was|when\s+did|is|has|did|was|interviewing)\s+)"
        r"([A-Z][A-Za-z0-9_-]*(?:\s+[A-Z][A-Za-z0-9_-]+){0,2})\b",
        text,
    )
    if direct:
        return [direct.group(1).strip()]

    after_for = re.search(
        r"(?i:\b(?:for|of|about)\s+)"
        r"([A-Z][A-Za-z0-9_-]*(?:\s+[A-Z][A-Za-z0-9_-]+){0,2})\b",
        text,
    )
    if after_for:
        return [after_for.group(1).strip()]

    return []


def _looks_like_restricted_candidate_data_request(query: str) -> bool:
    """Database facts intentionally kept outside the new allowlisted operation."""
    text = str(query or "")
    lower = text.lower()
    restricted_fact = bool(
        re.search(
            r"\b(email|phone|linkedin|github|location|offer details?|salary|notice period|"
            r"matched skills?|gap analysis|missing technical requirements?|suggestions?|"
            r"requirement analysis|score calculation|why .*rejected|reason .*rejected|"
            r"pass(?:ed)? round|fail(?:ed)? round|clear(?:ed)? round|"
            r"round .*pass(?:ed)?|round .*fail(?:ed)?|round .*clear(?:ed)?)\b",
            lower,
        )
    )
    if not restricted_fact:
        return False
    return bool(
        re.search(r"\bCND[-\s]?\d+\b", text, re.I)
        or re.search(r"\b(candidate|applicant)\b", lower)
        or re.search(r"\b(he|she|his|her|their|this candidate|that candidate)\b", lower)
        or re.search(r"\b(?:for|of|about)\s+[A-Za-z0-9_+.-]+", text, re.I)
        or re.search(r"\b[A-Za-z0-9_+.-]+(?:\s+[A-Za-z0-9_+.-]+){0,3}[’']s\s+", text)
        or re.search(r"(?i:\b(?:why\s+was|why\s+is|did|has|is|was)\s+)[A-Z][A-Za-z0-9_-]+(?:\s+[A-Z][A-Za-z0-9_-]+){0,2}\b", text)
    )


def _requested_interview_round(query: str) -> int:
    match = re.search(r"\bround\s*(?:L)?\s*(\d+)\b", str(query or ""), re.IGNORECASE)
    return int(match.group(1)) if match else 0


def _routing_text(query: str) -> str:
    """Normalize only a few common entity typos for deterministic outage fallback.

    This does not alter the user query sent to the LLM, MongoDB, or Qdrant. It only
    keeps obvious count/list requests working if the chat provider is unavailable.
    """
    lower = str(query or "").lower()
    replacements = {
        "candidtes": "candidates",
        "candidte": "candidate",
        "candiates": "candidates",
        "candiate": "candidate",
        "canditates": "candidates",
    }
    for wrong, correct in replacements.items():
        lower = re.sub(rf"\b{wrong}\b", correct, lower)
    return lower


def _looks_like_database_grounded_request(query: str) -> bool:
    """Conservative safety gate: stored-data questions must never reach general_response."""
    text = str(query or "")
    lower = _routing_text(text)

    if _looks_like_candidate_search_request(text) or _looks_like_requirement_match_query(text):
        return True
    if _looks_like_candidate_stored_data_request(text):
        return True
    if _looks_like_restricted_candidate_data_request(text):
        return True
    if _looks_like_grouped_role_count(text):
        return True

    retrieval_intent = bool(
        re.search(
            r"\b(list|show|display|give me|find|lookup|look up|count|how many|who is|who are|which|"
            r"status of|scheduled|schedule|assigned|created by|added by|applied|selected|rejected|joined|offer)\b",
            lower,
        )
    )
    stored_entities = bool(
        re.search(
            r"\b(candidates?|applicants?|roles?|positions?|hrs?|human resources|interviewers?|"
            r"interviews?|rounds?|offers?|fitment|applications?)\b",
            lower,
        )
    )
    return retrieval_intent and stored_entities


def _semantic_route_guard(
    decision: ToolDecision,
    user_query: str,
    session: ChatSessionState,
) -> ToolDecision:
    """Correct high-confidence semantic losses after the LLM has routed first.

    The LLM remains the primary router. Deterministic logic is used here only as
    a post-route safety validator for cases where a schema-valid tool choice would
    otherwise drop an explicit database intent or a follow-up state reference.
    """
    fallback = deterministic_route(user_query, session)

    if _looks_like_grouped_role_count(user_query):
        return ToolDecision(
            "count_candidates_by_role",
            {"status": "ALL"},
            "semantic_safety_guard",
        )

    # A supported database query must not escape into free-form generation (or
    # be incorrectly rejected as unsupported) merely because the 8B router chose
    # the wrong broad tool.
    if decision.operation in {"general_response", "unsupported_database_request"}:
        if fallback and fallback.operation not in {
            "general_response",
            "unsupported_database_request",
        }:
            fallback.source = "semantic_safety_guard"
            return fallback

    # Preserve explicit named-technology intent even if the model chose the
    # same broad evidence-search tool but weakened it into semantic-only mode.
    if (
        fallback
        and fallback.operation == "search_candidate_evidence"
        and decision.operation == "search_candidate_evidence"
    ):
        fallback_terms = list(fallback.parameters.get("explicit_terms") or [])
        fallback_mode = str(fallback.parameters.get("match_mode") or "")
        decision_mode = str(decision.parameters.get("match_mode") or "")
        if fallback_terms and fallback_mode in {"all", "any"} and decision_mode == "semantic":
            fallback.source = "semantic_safety_guard"
            return fallback

    # Preserve explicit role scope if the LLM selected the correct list/count
    # tool but silently widened it to all roles.
    if fallback and fallback.operation == decision.operation and decision.operation in {
        "list_candidates",
        "count_candidates",
    }:
        if fallback.parameters.get("scope") == "role" and decision.parameters.get("scope") == "all":
            fallback.source = "semantic_safety_guard"
            return fallback

    # These patterns are intentionally high-confidence and deterministic. They
    # protect against a valid-but-wrong nearby tool selection. Explicit evidence
    # searches and pasted-JD matching are included because routing them to a list,
    # count, or free-form answer would either drop the user's constraints or risk
    # hallucinating database facts.
    if fallback and fallback.operation in {
        "count_candidates_by_role",
        "rank_candidates",
        "compare_top_candidates",
        "list_roles",
        "get_role_details",
        "get_candidate_stored_data",
        "search_candidate_evidence",
        "match_candidates_to_requirements",
    } and decision.operation != fallback.operation:
        fallback.source = "semantic_safety_guard"
        return fallback

    # Structured follow-up state is stronger than a fresh nearby tool guess. This
    # covers duplicate-name replies ("2" / candidate ID / role), pronouns such as
    # "her", and "the first 5 from the previous list" without relying on old
    # assistant prose in conversation history.
    if fallback and fallback.operation == "get_candidate_details":
        lower = str(user_query or "").lower()
        state_followup = bool(
            session.pending_disambiguation
            or (
                session.active_candidate_ids
                and re.search(
                    r"\b(he|she|his|her|their|they|this candidate|that candidate|strongest|strengths?|more about)\b",
                    lower,
                )
            )
            or (
                session.last_result_candidate_ids
                and re.search(
                    r"\b(first|previous|above|those)\b|\b(previous list)\b",
                    lower,
                )
            )
            or re.search(r"\bCND[-\s]?\d+\b", str(user_query or ""), re.I)
        )
        if state_followup and decision.operation != "get_candidate_details":
            fallback.source = "semantic_safety_guard"
            return fallback

    if decision.operation == "general_response" and _looks_like_database_grounded_request(user_query):
        raise ValueError(
            "Stored hiring-system data must be answered by a retrieval-backed tool, not general_response."
        )
    return decision


def deterministic_route(query: str, session: ChatSessionState) -> ToolDecision | None:
    """Emergency fallback only. The LLM router and JSON repair run first."""
    lower = _routing_text(query)
    role = _role_in_query(query)

    if session.pending_disambiguation:
        choices = list(session.pending_disambiguation.get("choices") or [])
        stripped = str(query or "").strip()
        normalised = normalise_label(stripped)
        selector_like = bool(stripped.isdigit() or re.search(r"\bCND[-\s]?\d+\b", stripped, re.I))
        if not selector_like and normalised:
            for choice in choices:
                if normalise_label(choice.get("applied_role")) == normalised or normalise_label(choice.get("name")) == normalised:
                    selector_like = True
                    break
        if selector_like:
            pending_operation = str(session.pending_disambiguation.get("operation") or "get_candidate_details")
            if pending_operation == "get_candidate_stored_data":
                return ToolDecision(
                    "get_candidate_stored_data",
                    {
                        "selectors": [stripped],
                        "topic": str(session.pending_disambiguation.get("topic") or "application"),
                        "round": int(session.pending_disambiguation.get("round") or 0),
                    },
                    "fallback_deterministic",
                )
            return ToolDecision(
                "get_candidate_details",
                {
                    "selectors": [stripped],
                    "use_previous_results": False,
                    "limit": 1,
                    "detail_level": str(session.pending_disambiguation.get("detail_level") or "standard"),
                },
                "fallback_deterministic",
            )

    if re.search(
        r"\b(open|currently open|available)\s+roles?\b|"
        r"\broles?\s+(are\s+|currently\s+)?open\b",
        lower,
    ):
        return ToolDecision("list_roles", {"status": "open"}, "fallback_deterministic")

    if re.search(
        r"\bhow many\s+(?:total\s+)?roles?\b|"
        r"\bhow many\s+roles?\s+in\s+total\b|"
        r"\b(?:total\s+)?(?:number|count)\s+of\s+roles?\b",
        lower,
    ):
        # list_roles already returns the exact stored count in its heading. Reuse
        # that existing deterministic operation rather than adding an LLM answer.
        return ToolDecision("list_roles", {"status": "all"}, "fallback_deterministic")

    if re.search(r"\bcompare\b", lower) and re.search(r"\btop\b", lower) and role:
        return ToolDecision(
            "compare_top_candidates",
            {"role": role, "limit": min(_extract_limit(query, 3), 10)},
            "fallback_deterministic",
        )

    if re.search(r"\btop\b", lower) and re.search(r"\bcandidates?|applicants?\b", lower) and role:
        return ToolDecision(
            "rank_candidates",
            {"role": role, "limit": _extract_limit(query, 5)},
            "fallback_deterministic",
        )

    if _looks_like_grouped_role_count(query):
        return ToolDecision(
            "count_candidates_by_role",
            {"status": "ALL"},
            "fallback_deterministic",
        )

    if re.search(r"\bhow many\b|\bcount\b|\btotal number\b", lower) and re.search(
        r"\bcandidates?|applicants?\b", lower
    ):
        return ToolDecision(
            "count_candidates",
            {"scope": "role" if role else "all", "role": role},
            "fallback_deterministic",
        )

    stored_topic = _candidate_stored_data_topic(query)
    if stored_topic and (
        _looks_like_candidate_stored_data_request(query)
        or (
            session.active_candidate_ids
            and re.search(
                r"\b(he|she|his|her|their|they|this candidate|that candidate)\b",
                lower,
            )
        )
    ):
        return ToolDecision(
            "get_candidate_stored_data",
            {
                "selectors": _fallback_stored_data_selectors(query, session),
                "topic": stored_topic,
                "round": _requested_interview_round(query),
            },
            "fallback_deterministic",
        )

    detail_words = re.search(
        r"\b(tell|details?|summari[sz]e|profile|strongest|strengths?|projects?|experience|education|about)\b",
        lower,
    )
    candidate_id_matches = re.findall(r"\bCND[-\s]?\d+\b", query, re.IGNORECASE)
    if candidate_id_matches and detail_words:
        return ToolDecision(
            "get_candidate_details",
            {
                "selectors": candidate_id_matches,
                "use_previous_results": False,
                "limit": len(candidate_id_matches),
                "detail_level": "standard",
            },
            "fallback_deterministic",
        )

    # Follow-ups from structured session state are higher-confidence than a
    # generic "summarize ..." selector parse.
    if session.active_candidate_ids and re.search(
        r"\b(he|she|his|her|their|they|this candidate|that candidate|strongest|strengths?|more about)\b",
        lower,
    ):
        return ToolDecision(
            "get_candidate_details",
            {
                "selectors": [],
                "use_previous_results": False,
                "limit": len(session.active_candidate_ids),
                "detail_level": "standard",
            },
            "fallback_deterministic",
        )

    if session.last_result_candidate_ids and (
        re.search(r"\b(first|previous|above|those)\b.*\b(candidates?|profiles?)\b", lower)
        or re.search(r"\b(candidates?|profiles?)\b.*\b(previous|above|those|previous list)\b", lower)
    ):
        return ToolDecision(
            "get_candidate_details",
            {
                "selectors": [],
                "use_previous_results": True,
                "limit": _extract_limit(query, len(session.last_result_candidate_ids)),
                "detail_level": "standard",
            },
            "fallback_deterministic",
        )

    about_match = re.search(
        r"\b(?:tell\s+me\s+about|details?\s+of|summari[sz]e)\s+([^?.!]+)",
        query,
        re.IGNORECASE,
    )
    if about_match and not role:
        raw_selector = about_match.group(1).strip()
        if raw_selector:
            selectors = [
                item.strip()
                for item in re.split(r"\s*,\s*|\s+and\s+", raw_selector, flags=re.I)
                if item.strip()
            ]
            if selectors:
                return ToolDecision(
                    "get_candidate_details",
                    {
                        "selectors": selectors,
                        "use_previous_results": False,
                        "limit": len(selectors),
                        "detail_level": "standard",
                    },
                    "fallback_deterministic",
                )

    if _looks_like_requirement_match_query(query):
        return ToolDecision(
            "match_candidates_to_requirements",
            {
                "criteria_text": query,
                "search_terms": _fallback_requirement_terms(query),
                "limit": 5,
            },
            "fallback_deterministic",
        )

    suitability_params = _fallback_suitability_evidence_parameters(query, role)
    if suitability_params:
        return ToolDecision(
            "search_candidate_evidence",
            suitability_params,
            "fallback_deterministic",
        )

    semantic_markers = re.search(
        r"\b(experience|experienced|worked on|built|handled|productioni[sz]|inference latency|"
        r"deployment failures?|production incidents?|monitoring|retraining|similar to|"
        r"document understanding|project description)\b",
        lower,
    )
    candidate_intent = re.search(
        r"\b(who|find|candidate|candidates|applicant|someone)\b", lower
    )
    if semantic_markers and candidate_intent:
        return ToolDecision(
            "search_candidate_evidence",
            {
                "query": query,
                "explicit_terms": [],
                "match_mode": "semantic",
                "role": role,
                "limit": CHAT_RAG_CANDIDATE_LIMIT,
            },
            "fallback_deterministic",
        )

    evidence_params = _fallback_evidence_parameters(query, role)
    if evidence_params and re.search(
        r"\b(who|find|list|show|give|display|candidates?|applicants?)\b", lower
    ):
        return ToolDecision(
            "search_candidate_evidence",
            evidence_params,
            "fallback_deterministic",
        )

    short_who_has = _fallback_short_who_has_parameters(query, role)
    if short_who_has:
        return ToolDecision(
            "search_candidate_evidence",
            short_who_has,
            "fallback_deterministic",
        )

    if re.search(r"\b(list|show|give|display)\b", lower) and re.search(
        r"\b(all\s+)?(candidates?|applicants?)\b", lower
    ):
        return ToolDecision(
            "list_candidates",
            {"scope": "role" if role else "all", "role": role},
            "fallback_deterministic",
        )

    if re.search(r"\b(requirements?|responsibilities|job description|jd)\b", lower) and role:
        return ToolDecision(
            "get_role_details", {"role": role}, "fallback_deterministic"
        )

    if _looks_like_candidate_search_request(query):
        return ToolDecision(
            "search_candidate_evidence",
            {
                "query": query,
                "explicit_terms": [],
                "match_mode": "semantic",
                "role": role,
                "limit": CHAT_RAG_CANDIDATE_LIMIT,
            },
            "fallback_deterministic",
        )

    return None


def _validate_decision(decision: ToolDecision, user_query: str) -> ToolDecision:
    operation = decision.operation
    params = dict(decision.parameters or {})

    if operation in {"list_candidates", "count_candidates"}:
        scope = str(params.get("scope") or "").lower().strip()
        if scope not in {"all", "role"}:
            raise ValueError(f"{operation} requires scope 'all' or 'role'.")
        role = _optional_role_parameter(params.get("role"))
        if scope == "role" and not role:
            raise ValueError(f"{operation} scope='role' requires a role reference.")
        if scope == "all":
            role = None
        params = {"scope": scope, "role": role}

    elif operation == "count_candidates_by_role":
        status = str(params.get("status") or "ALL").strip()
        if status.lower() == "open":
            status = "open"
        else:
            status = "ALL"
        params = {"status": status}

    elif operation == "rank_candidates":
        role = str(params.get("role") or "").strip()
        if not role:
            raise ValueError("rank_candidates requires a role.")
        limit = max(1, min(int(params.get("limit") or 5), CHAT_MAX_RANK_LIMIT))
        params = {"role": role, "limit": limit}

    elif operation == "get_candidate_details":
        raw_selectors = params.get("selectors") or []
        if isinstance(raw_selectors, str):
            raw_selectors = [raw_selectors]
        selectors = [str(x).strip() for x in raw_selectors if str(x).strip()]
        selectors = selectors[:CHAT_MAX_DETAIL_CANDIDATES]
        use_previous = bool(params.get("use_previous_results"))
        limit = max(
            1,
            min(
                int(params.get("limit") or CHAT_MAX_DETAIL_CANDIDATES),
                CHAT_MAX_DETAIL_CANDIDATES,
            ),
        )
        detail_level = str(params.get("detail_level") or "standard").lower()
        if detail_level not in {"brief", "standard", "detailed"}:
            detail_level = "standard"
        params = {
            "selectors": selectors,
            "use_previous_results": use_previous,
            "limit": limit,
            "detail_level": detail_level,
        }

    elif operation == "get_candidate_stored_data":
        raw_selectors = params.get("selectors") or []
        if isinstance(raw_selectors, str):
            raw_selectors = [raw_selectors]
        selectors = [str(x).strip() for x in raw_selectors if str(x).strip()][:20]
        topic = str(params.get("topic") or "").strip().lower()
        allowed_topics = {
            "application",
            "ats",
            "fitment",
            "schedule",
            "interviews",
            "lifecycle",
            "offer_status",
        }
        if topic not in allowed_topics:
            raise ValueError("get_candidate_stored_data requires a supported topic.")
        round_number = max(0, min(int(params.get("round") or 0), 100))
        if topic != "interviews":
            round_number = 0
        params = {
            "selectors": selectors,
            "topic": topic,
            "round": round_number,
        }

    elif operation == "list_roles":
        status = str(params.get("status") or "open").lower().strip()
        if status not in {"open", "all"}:
            status = "open"
        params = {"status": status}

    elif operation == "get_role_details":
        role = str(params.get("role") or "").strip()
        if not role:
            raise ValueError("get_role_details requires a role.")
        params = {"role": role}

    elif operation == "compare_top_candidates":
        role = str(params.get("role") or "").strip()
        if not role:
            raise ValueError("compare_top_candidates requires a role.")
        limit = max(2, min(int(params.get("limit") or 3), 10))
        params = {"role": role, "limit": limit}

    elif operation == "search_candidate_evidence":
        query = str(params.get("query") or user_query).strip()
        raw_terms = params.get("explicit_terms") or []
        if isinstance(raw_terms, str):
            raw_terms = [raw_terms]
        terms = []
        seen = set()
        for term in raw_terms:
            cleaned = str(term).strip()
            key = normalise_label(cleaned)
            if cleaned and key and key not in seen:
                terms.append(cleaned)
                seen.add(key)
        terms = terms[:12]
        mode = str(params.get("match_mode") or "semantic").lower().strip()
        if mode not in {"all", "any", "semantic"}:
            mode = "semantic"
        if mode in {"all", "any"} and not terms:
            mode = "semantic"
        role = _optional_role_parameter(params.get("role"))
        limit = max(1, min(int(params.get("limit") or CHAT_RAG_CANDIDATE_LIMIT), 20))
        params = {
            "query": query,
            "explicit_terms": terms,
            "match_mode": mode,
            "role": role,
            "limit": limit,
        }

    elif operation == "match_candidates_to_requirements":
        criteria_text = str(params.get("criteria_text") or user_query).strip()
        if not criteria_text:
            raise ValueError("match_candidates_to_requirements requires criteria_text.")
        raw_terms = params.get("search_terms") or []
        if isinstance(raw_terms, str):
            raw_terms = [raw_terms]
        search_terms: list[str] = []
        seen_terms = set()
        for term in raw_terms:
            cleaned = str(term).strip()
            key = normalise_label(cleaned)
            if cleaned and key and key not in seen_terms:
                seen_terms.add(key)
                search_terms.append(cleaned)
        # Structured Mandatory/Required headings are more trustworthy than an 8B
        # router's extracted term list. When present, use them as the core anchors;
        # otherwise use the LLM-extracted high-signal terms.
        deterministic_terms = _fallback_requirement_terms(criteria_text)
        if deterministic_terms:
            search_terms = deterministic_terms[:12]
        else:
            search_terms = search_terms[:12]
        limit = max(1, min(int(params.get("limit") or 5), 10))
        params = {
            "criteria_text": criteria_text,
            "search_terms": search_terms,
            "limit": limit,
        }

    elif operation == "unsupported_database_request":
        params = {"query": str(params.get("query") or user_query).strip()}

    elif operation == "general_response":
        if _looks_like_database_grounded_request(user_query):
            raise ValueError(
                "Stored hiring-system data must use a retrieval-backed operation, not general_response."
            )
        params = {"query": str(params.get("query") or user_query).strip()}

    else:
        raise ValueError(f"Unknown operation selected by router: {operation}")

    decision.parameters = params
    return decision


def _fallback_after_router_failure(
    user_query: str,
    session: ChatSessionState,
) -> ToolDecision:
    fallback = deterministic_route(user_query, session)
    if fallback:
        return _validate_decision(fallback, user_query)
    if _looks_like_database_grounded_request(user_query):
        return ToolDecision(
            "unsupported_database_request",
            {"query": user_query},
            "fallback_database_guard",
        )
    return ToolDecision(
        "general_response",
        {"query": user_query},
        "fallback_general",
    )


def route_query(
    user_query: str,
    session: ChatSessionState,
    *,
    recent_conversation: str,
    progress_callback: Callable[[str], None] | None = None,
) -> ToolDecision:
    known_roles = [
        {
            "role_id": str(role.get("role_id")),
            "role": role.get("role"),
            "status": role.get("status"),
        }
        for role in list_roles()
    ]
    payload = {
        "user_query": user_query,
        "recent_conversation": recent_conversation,
        "session_state": session.router_context(),
        "known_roles": known_roles,
    }
    router_prompt = json.dumps(payload, ensure_ascii=False)

    # LLM-first routing. Validation is inside this try so malformed argument
    # values also receive one immediate JSON-mode repair attempt.
    try:
        selected = choose_tool_call(
            system_prompt=_ROUTER_SYSTEM_PROMPT,
            user_prompt=router_prompt,
            tools=TOOL_DEFINITIONS,
            progress_callback=progress_callback,
        )
        if selected:
            name, arguments = selected
            validated = _validate_decision(
                ToolDecision(name, arguments, "chat_llm_tool_call"),
                user_query,
            )
            return _validate_decision(_semantic_route_guard(validated, user_query, session), user_query)
    except (ChatToolValidationError, ChatLLMError, ValueError, TypeError):
        pass

    # One immediate LLM repair attempt. JSON mode lets Python receive and
    # normalize arguments instead of Groq rejecting a bad native-tool schema
    # value before our validator can run.
    try:
        repaired = choose_tool_call_json_repair(
            system_prompt=_ROUTER_SYSTEM_PROMPT,
            user_prompt=router_prompt,
            tools=TOOL_DEFINITIONS,
            progress_callback=progress_callback,
        )
        if repaired:
            name, arguments = repaired
            validated = _validate_decision(
                ToolDecision(name, arguments, "chat_llm_json_repair"),
                user_query,
            )
            return _validate_decision(_semantic_route_guard(validated, user_query, session), user_query)
    except (ChatLLMError, ValueError, TypeError):
        pass

    return _fallback_after_router_failure(user_query, session)
