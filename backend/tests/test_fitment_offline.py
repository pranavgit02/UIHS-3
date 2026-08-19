"""Offline regression checks for the integrated requirement-first scorer."""

from __future__ import annotations

import json
import unittest

from services.ats_service import calculate_ats_details
from services.fitment_logic import LLMVerificationError, score_fitment
from services.fitment_jd_parser import parse_standardized_jd
from services.skill_matcher import DeterministicSkillMatcher
from services.skill_normalizer import clean_extracted_text, normalize_term


JD = """
AI TEST ROLE

REQUIRED SKILLS
1. Retrieval-Augmented Generation
2. Large Language Models
3. Azure Machine Learning

REQUIRED SKILL GROUPS
GROUP: Deep-Learning Framework
Minimum Matches: 1
Accepted Technologies:
- PyTorch
- TensorFlow

PREFERRED SKILLS
1. Model CI/CD
"""

RESUME = """
TECHNICAL SKILLS
Python, RAG, torch, OpenAI GPT-4, Microsoft Azure, CI/CD, React
WORK EXPERIENCE
Deployed backend applications to Microsoft Azure and supported CI/CD pipelines.
"""


def _payload_after(prompt: str, marker: str) -> dict:
    return json.loads(prompt.rsplit(marker, 1)[1].strip())


def _q_ids_from_prompt(prompt: str) -> list[str]:
    if "PASS=POSITIVE_VALIDATION" in prompt:
        payload = _payload_after(prompt, "CANDIDATES")
        return [item["q"][0] for item in payload["c"]]
    if "PASS=FIRST_CLASSIFICATION" in prompt:
        payload = _payload_after(prompt, "REQUIREMENTS TO CLASSIFY")
        return [item[0] for item in payload["q"]]
    if "PASS=NEGATIVE_AUDIT" in prompt:
        payload = _payload_after(prompt, "REQUIREMENTS TO AUDIT")
        return [item[0] for item in payload["q"]]
    if "PASS=FINAL_CONFLICT_RESOLUTION" in prompt:
        payload = _payload_after(prompt, "DATA")
        return [payload["q"][0][0]]
    raise AssertionError("Unknown pass prompt")


def _all_n(prompt: str, max_tokens: int = 5000) -> str:
    del max_tokens
    return json.dumps({"r": [[q_id, "N", []] for q_id in _q_ids_from_prompt(prompt)]})


class IntegratedFitmentTests(unittest.TestCase):
    def test_requirement_first_score(self) -> None:
        result = score_fitment(
            resume_text=RESUME,
            jd_text=JD,
            candidate_id="candidate",
            applied_role_id="role",
            llm_caller=_all_n,
        )
        self.assertEqual(result["fitment_score"], 60.0)
        self.assertEqual(
            result["matched_skills"],
            [
                "Retrieval-Augmented Generation",
                "Large Language Models",
                "Deep-Learning Framework",
            ],
        )
        self.assertEqual(result["gap_analysis"]["major"], ["Azure Machine Learning"])
        self.assertEqual(result["gap_analysis"]["minor"], ["Model CI/CD"])
        self.assertEqual(result["debug"]["unresolved_count_sent_to_llm"], 2)

    def test_ats_is_deterministic_and_api_free(self) -> None:
        result = calculate_ats_details(RESUME, JD)
        self.assertEqual(result["ats_score"], 60.0)
        self.assertEqual(result["ats_method"], "deterministic_jd_requirement_coverage_v2")
        self.assertIn("Azure Machine Learning", result["unresolved_requirements"])
        self.assertNotIn("React", result["matched_skills"])

    def test_context_sensitive_cv_requires_context(self) -> None:
        parsed = parse_standardized_jd(
            """
ROLE
REQUIRED SKILLS
1. Computer Vision
"""
        )
        without_context = DeterministicSkillMatcher("Uploaded my CV for review.").match_all(
            parsed.requirements
        )[0]
        with_context = DeterministicSkillMatcher(
            "Built CV models for image classification."
        ).match_all(parsed.requirements)[0]
        self.assertEqual(without_context.status, "unresolved")
        self.assertEqual(with_context.status, "matched")

    def test_directional_mappings_do_not_run_backward(self) -> None:
        parsed = parse_standardized_jd(
            """
ROLE
REQUIRED SKILLS
1. GPT-4
2. Kubernetes
"""
        )
        decisions = DeterministicSkillMatcher(
            "Large Language Models, Docker, and containerized deployment."
        ).match_all(parsed.requirements)
        self.assertEqual([item.status for item in decisions], ["unresolved", "unresolved"])

    def test_pdf_artifact_normalization(self) -> None:
        damaged = "A I E n g i n e e r\nSelf-\nsupervised learning and scikit-\nlearn"
        cleaned = clean_extracted_text(damaged)
        self.assertIn("AIEngineer", cleaned)
        self.assertEqual(normalize_term("scikit-\nlearn"), "scikit learn")
        self.assertIn("self supervised", normalize_term(cleaned))

    def test_duplicate_requirement_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_standardized_jd(
                """
ROLE
REQUIRED SKILLS
1. Python
2. python
"""
            )

    def test_unknown_evidence_block_fails_loudly(self) -> None:
        def bad_stub(prompt: str, max_tokens: int = 5000) -> str:
            del max_tokens
            q_ids = _q_ids_from_prompt(prompt)
            rows = [[q_ids[0], "M", ["B999"]]]
            rows.extend([q_id, "N", []] for q_id in q_ids[1:])
            return json.dumps({"r": rows})

        with self.assertRaises(LLMVerificationError):
            score_fitment(
                resume_text=RESUME,
                jd_text=JD,
                candidate_id="candidate",
                applied_role_id="role",
                llm_caller=bad_stub,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
