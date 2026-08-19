"""Deterministic, auditable matching before LLM verification."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from services.fitment_jd_parser import Requirement
from services.skill_normalizer import EvidenceHit, clean_extracted_text, find_evidence, normalize_term
from services.skill_relationships import (
    CONTEXT_HINTS,
    CONTEXT_SENSITIVE_ALIASES,
    RELATED_SKILLS,
    TECHNOLOGY_TO_CATEGORY,
    TRUE_ALIASES,
)


@dataclass
class MatchDecision:
    requirement_id: str
    skill: str
    priority: str
    kind: str
    status: str  # matched | unresolved | not_matched
    match_method: str
    matched_terms: list[str] = field(default_factory=list)
    resume_evidence: list[str] = field(default_factory=list)
    related_evidence: list[dict] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    minimum_matches: int = 1
    reason: str = ""
    checks_performed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class RelationshipIndex:
    """Validated, normalized relationship lookup tables."""

    def __init__(self) -> None:
        self.alias_forms: dict[str, list[str]] = {}
        self.form_to_canonical: dict[str, str] = {}

        for canonical, aliases in TRUE_ALIASES.items():
            canonical_norm = normalize_term(canonical)
            forms = [canonical, *aliases]
            normalized_forms: list[str] = []
            for form in forms:
                form_norm = normalize_term(form)
                if not form_norm:
                    continue
                previous = self.form_to_canonical.get(form_norm)
                if previous is not None and previous != canonical_norm:
                    raise ValueError(
                        f"True-alias collision: '{form}' maps to both "
                        f"'{previous}' and '{canonical_norm}'."
                    )
                self.form_to_canonical[form_norm] = canonical_norm
                normalized_forms.append(form)
            self.alias_forms[canonical_norm] = list(dict.fromkeys(normalized_forms))

        self.context_aliases: dict[str, list[str]] = {
            self.canonicalize(canonical): list(aliases)
            for canonical, aliases in CONTEXT_SENSITIVE_ALIASES.items()
        }
        self.context_hints: dict[str, list[str]] = {
            self.canonicalize(canonical): list(hints)
            for canonical, hints in CONTEXT_HINTS.items()
        }

        self.technology_to_category: dict[str, set[str]] = {}
        for technology, categories in TECHNOLOGY_TO_CATEGORY.items():
            technology_canonical = self.canonicalize(technology)
            self.technology_to_category.setdefault(technology_canonical, set()).update(
                self.canonicalize(category) for category in categories
            )

        self.related: dict[str, dict[str, str]] = {}
        for target, evidence_map in RELATED_SKILLS.items():
            target_canonical = self.canonicalize(target)
            self.related[target_canonical] = {
                self.canonicalize(evidence): relation
                for evidence, relation in evidence_map.items()
            }

    def canonicalize(self, value: str) -> str:
        normalized = normalize_term(value)
        return self.form_to_canonical.get(normalized, normalized)

    def forms_for(self, value: str) -> list[str]:
        canonical = self.canonicalize(value)
        forms = self.alias_forms.get(canonical, [value])
        # Include the requested spelling first for better evidence reporting.
        return list(dict.fromkeys([value, canonical, *forms]))


INDEX = RelationshipIndex()


class DeterministicSkillMatcher:
    def __init__(self, resume_text: str) -> None:
        self.resume_text = clean_extracted_text(resume_text)
        if not self.resume_text:
            raise ValueError("Resume text is empty after normalization.")

    def _exact_or_alias(self, skill: str) -> tuple[str, EvidenceHit] | None:
        target_norm = normalize_term(skill)
        canonical = INDEX.canonicalize(skill)
        forms = INDEX.forms_for(skill)
        hit = find_evidence(self.resume_text, forms)
        if hit is None:
            return None
        matched_norm = normalize_term(hit.matched_form)
        method = "exact" if matched_norm == target_norm else "true_alias"
        if matched_norm == canonical and canonical == target_norm:
            method = "exact"
        return method, hit

    def _directional_category(self, skill: str) -> tuple[str, EvidenceHit] | None:
        target = INDEX.canonicalize(skill)
        candidates: list[tuple[str, EvidenceHit]] = []
        for technology, categories in INDEX.technology_to_category.items():
            if target not in categories:
                continue
            hit = find_evidence(self.resume_text, INDEX.forms_for(technology))
            if hit is not None:
                candidates.append((technology, hit))

        if not candidates:
            return None
        # Prefer the most specific/longest technology label.
        candidates.sort(key=lambda item: len(item[0]), reverse=True)
        return candidates[0]

    def _context_alias(self, skill: str) -> tuple[str, EvidenceHit] | None:
        target = INDEX.canonicalize(skill)
        aliases = INDEX.context_aliases.get(target, [])
        if not aliases:
            return None

        hints = INDEX.context_hints.get(target, [])
        lines = self.resume_text.splitlines()
        for line_index, line in enumerate(lines):
            alias_hit = find_evidence(line, aliases)
            if alias_hit is None:
                continue
            window = " ".join(lines[max(0, line_index - 1): min(len(lines), line_index + 2)])
            if find_evidence(window, hints) is not None:
                return alias_hit.matched_form, EvidenceHit(
                    matched_form=alias_hit.matched_form,
                    evidence=line.strip(),
                    line_number=line_index + 1,
                )
        return None

    def _related_evidence(self, skill: str) -> list[dict]:
        target = INDEX.canonicalize(skill)
        evidence_map = INDEX.related.get(target, {})
        found: list[dict] = []
        for related_term, relation in evidence_map.items():
            hit = find_evidence(self.resume_text, INDEX.forms_for(related_term))
            if hit is None:
                continue
            found.append(
                {
                    "term": related_term,
                    "relation": relation,
                    "evidence": hit.evidence,
                    "line_number": hit.line_number,
                }
            )
        return found

    def match_atomic_skill(self, requirement: Requirement) -> MatchDecision:
        checks = [
            "exact normalized phrase",
            "true aliases",
            "punctuation and hyphen variants",
            "directional technology-to-category mappings",
            "context-sensitive aliases",
            "related-but-not-equivalent evidence",
        ]

        exact = self._exact_or_alias(requirement.name)
        if exact is not None:
            method, hit = exact
            return MatchDecision(
                requirement_id=requirement.requirement_id,
                skill=requirement.name,
                priority=requirement.priority,
                kind=requirement.kind,
                status="matched",
                match_method=method,
                matched_terms=[hit.matched_form],
                resume_evidence=[hit.evidence],
                reason="The JD skill or a true alias appears in the resume.",
                checks_performed=checks,
            )

        category = self._directional_category(requirement.name)
        if category is not None:
            technology, hit = category
            return MatchDecision(
                requirement_id=requirement.requirement_id,
                skill=requirement.name,
                priority=requirement.priority,
                kind=requirement.kind,
                status="matched",
                match_method="technology_to_category",
                matched_terms=[technology],
                resume_evidence=[hit.evidence],
                reason=(
                    f"The resume names '{technology}', which directionally proves the "
                    f"broader JD category '{requirement.name}'."
                ),
                checks_performed=checks,
            )

        contextual = self._context_alias(requirement.name)
        if contextual is not None:
            matched_term, hit = contextual
            return MatchDecision(
                requirement_id=requirement.requirement_id,
                skill=requirement.name,
                priority=requirement.priority,
                kind=requirement.kind,
                status="matched",
                match_method="context_sensitive_alias",
                matched_terms=[matched_term],
                resume_evidence=[hit.evidence],
                reason="A context-sensitive abbreviation appears with supporting technical context.",
                checks_performed=checks,
            )

        related = self._related_evidence(requirement.name)
        return MatchDecision(
            requirement_id=requirement.requirement_id,
            skill=requirement.name,
            priority=requirement.priority,
            kind=requirement.kind,
            status="unresolved",
            match_method="pending_llm_verification",
            related_evidence=related,
            reason=(
                "No safe deterministic match was found. The LLM must verify both the "
                "possible match and the possible non-match."
            ),
            checks_performed=checks,
        )

    def match_group(self, requirement: Requirement) -> MatchDecision:
        checks = [
            "each accepted alternative",
            "exact normalized phrase per alternative",
            "true aliases per alternative",
            "punctuation and hyphen variants per alternative",
            "directional technology-to-category mappings per alternative",
            "context-sensitive aliases per alternative",
            "minimum-match count",
        ]
        matched_terms: list[str] = []
        evidence: list[str] = []
        methods: list[str] = []
        related: list[dict] = []

        for index, alternative in enumerate(requirement.alternatives):
            temp = Requirement(
                requirement_id=f"{requirement.requirement_id}_alternative_{index}",
                name=alternative,
                priority=requirement.priority,
                kind="skill",
            )
            decision = self.match_atomic_skill(temp)
            if decision.status == "matched":
                matched_terms.extend(decision.matched_terms or [alternative])
                evidence.extend(decision.resume_evidence)
                methods.append(decision.match_method)
            else:
                for item in decision.related_evidence:
                    related.append({"alternative": alternative, **item})

        unique_matches = list(dict.fromkeys(matched_terms))
        unique_evidence = list(dict.fromkeys(evidence))
        if len(unique_matches) >= requirement.minimum_matches:
            return MatchDecision(
                requirement_id=requirement.requirement_id,
                skill=requirement.name,
                priority=requirement.priority,
                kind=requirement.kind,
                status="matched",
                match_method="alternative_group",
                matched_terms=unique_matches,
                resume_evidence=unique_evidence,
                alternatives=list(requirement.alternatives),
                minimum_matches=requirement.minimum_matches,
                reason=(
                    f"Matched {len(unique_matches)} accepted alternative(s); "
                    f"minimum required is {requirement.minimum_matches}. "
                    f"Underlying methods: {sorted(set(methods))}."
                ),
                checks_performed=checks,
            )

        return MatchDecision(
            requirement_id=requirement.requirement_id,
            skill=requirement.name,
            priority=requirement.priority,
            kind=requirement.kind,
            status="unresolved",
            match_method="pending_llm_verification",
            matched_terms=unique_matches,
            resume_evidence=unique_evidence,
            related_evidence=related,
            alternatives=list(requirement.alternatives),
            minimum_matches=requirement.minimum_matches,
            reason=(
                f"Only {len(unique_matches)} accepted alternative(s) matched; "
                f"minimum required is {requirement.minimum_matches}."
            ),
            checks_performed=checks,
        )

    def match_all(self, requirements: tuple[Requirement, ...]) -> list[MatchDecision]:
        decisions: list[MatchDecision] = []
        for requirement in requirements:
            if requirement.kind == "group":
                decisions.append(self.match_group(requirement))
            else:
                decisions.append(self.match_atomic_skill(requirement))
        return decisions
