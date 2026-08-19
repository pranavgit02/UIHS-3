import os

from dotenv import load_dotenv
from groq import Groq

# Load GROQ_API_KEY from the .env file.
load_dotenv()

GROQ_MODEL = "llama-3.1-8b-instant"

groq_client = None
if os.getenv("GROQ_API_KEY"):
    groq_client = Groq(api_key=os.getenv("GROQ_API_KEY"))


def call_fitment_llm(prompt: str, max_tokens: int = 2000) -> str:
    """Send the fitment prompt to Groq and return its JSON response."""
    try:
        if not groq_client:
            raise ValueError(
                "Groq client not initialized. Missing GROQ_API_KEY."
            )

        chat_completion = groq_client.chat.completions.create(
            messages=[
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            model=GROQ_MODEL,
            temperature=0.0,
            max_completion_tokens=max_tokens,
            response_format={"type": "json_object"},
        )

        content = chat_completion.choices[0].message.content
        return content.strip() if content else ""

    except Exception as error:
        print("❌ Groq LLM call failed:", error)
        return ""


def build_prompt(jd_text: str, resume_text: str) -> str:
    """Build the strict skill-audit prompt sent to Groq."""
    return f"""You are a strict technical recruiter performing a factual skill audit.
You will work in two passes. Follow each step exactly.

════════════════════════════════════════
PASS 1 — EXTRACT CANDIDATE SKILLS FROM RESUME
════════════════════════════════════════
Read the RESUME TEXT below word by word.
List every technical skill, tool, framework, programming language, platform,
methodology, or domain knowledge that is EXPLICITLY written in the resume.

════════════════════════════════════════
PASS 2 — COMPARE AGAINST JD REQUIREMENTS
════════════════════════════════════════
Now read the JD TEXT. Extract all required and preferred technical skills.

OUTPUT — Return ONLY this exact JSON
{{
  "candidate_skills_found": ["exact skills extracted from resume in Pass 1"],
  "matched_skills": ["JD skills confirmed present in resume"],
  "gap_analysis": {{
    "major": ["Core JD requirements completely absent from resume"],
    "minor": ["Preferred JD skills absent from resume"]
  }},
  "suggestions": {{
    "resume_improvements": "Advice details.",
    "skills_to_add": ["Only skills from gap_analysis"],
    "learning_resources": [
      {{
        "skill": "Skill name",
        "resource": "Resource URL"
      }}
    ]
  }}
}}

RESUME TEXT:
{resume_text}

JD TEXT:
{jd_text}
"""


def build_aggregator_prompt(average_scores, combined_comments):
    return f"""Analyze scores and comments..."""