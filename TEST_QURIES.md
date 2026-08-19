# TEST_QURIES.md — Full-Stack RAG Bot

## Purpose

This test suite is for the **latest full-stack HR/Interviewer RAG chatbot** after the Llama 3.1 8B migration and grounding / anti-hallucination fixes.

The main goals are to verify:

- LLM-first routing still selects the correct backend operation.
- Structured MongoDB questions are answered from MongoDB, not from model memory.
- Candidate identities are never invented.
- Candidate details and strengths are grounded in stored resume evidence.
- Semantic searches use Qdrant first and only return candidates with verified resume evidence.
- Explicit skill searches work without using ATS fields, fitment `matched_skills`, aliases, or `resume_file`.
- Fitment score is used for top-N selection/ranking and may also be read directly as stored metadata for one named candidate; it is never used as evidence of strengths.
- Candidate-specific application/ATS/schedule/completed-interview/lifecycle/offer-status questions use tightly allowlisted MongoDB projections.
- Arbitrary pasted job requirements can be matched against **real existing candidates only**.
- Previous assistant answers do not become future evidence.
- Long chat threads do not cause the full conversation history to be loaded into the LLM context.
- Unsupported database questions fail safely instead of being hallucinated.

> **Important:** Run these queries in the full-stack HR chat UI unless a test explicitly says otherwise.  
> If the database has changed, exact candidate counts/names may differ from the examples below.

---

# 0. Baseline sanity checks

Before running the conversational tests:

```bash
cd ~/Music/UIHS/backend

python3 -m py_compile \
    main.py \
    services/chat_config.py \
    services/chat_llm_service.py \
    services/chat_mongo_service.py \
    services/router_service.py \
    services/rag_service.py

uvicorn main:app --reload
```

Expected:

- Backend starts without syntax/import errors.
- No Qdrant rebuild is required.
- No MongoDB migration is required.
- No fitment recalculation is required.
- HR chat still returns a valid `X-Thread-Id`.
- Existing chat threads can still be opened from the frontend.

---

# A. Deterministic candidate list operations

Run each query in a fresh chat first.

```text
List all candidates.
```

Expected:

- Returns **all candidate identities**, not only the first five.
- No resume summaries.
- No ATS information.
- No contact information.
- No fitment components.
- No invented names.

---

```text
List all candidates who applied for AI Engineer.
```

Expected:

- Only AI Engineer applicants.
- Every matching applicant is returned.
- Candidate IDs/names come directly from MongoDB.

---

```text
Show every Python Developer applicant.
```

Expected:

- Only Python Developer applicants.
- No semantic resume search should be necessary.
- No generated candidate descriptions.

---

```text
Show the candidates for the DevOps role.
```

Expected:

- Loose role wording resolves to the existing DevOps Engineer role.
- It must **not** become an all-candidate request.

---

```text
List applicants for the AI opening.
```

Expected:

- `AI opening` resolves to AI Engineer when that is the unique matching role.

---

# B. Candidate count operations

```text
How many candidates are there?
```

Expected:

- One MongoDB-backed total.

If the current 50-candidate dataset is unchanged:

```text
50
```

---

```text
How many candidates applied for DevOps Engineer?
```

Expected:

- One DevOps-specific count.
- Must not return the global count.

---

```text
How many candidates are there for each role?
```

Expected:

- Uses the dedicated grouped-count operation.
- Must **not** answer only `There are 50 candidates in total.`

If the current 50-candidate dataset is unchanged, expected:

```text
AI ENGINEER: 23
DEVOPS ENGINEER: 17
PYTHON DEVELOPER: 10
Total: 50
```

---

Also test paraphrases:

```text
Break down the candidate count by role.
```

```text
Show applicant totals for every role.
```

```text
How many applicants does each role have?
```

Expected:

- Same grouped-count behavior.

---

# C. Role operations

```text
What are the roles currently open?
```

Expected:

- MongoDB role list.
- No candidate vector retrieval.
- No resume summaries.

---

```text
List all roles.
```

Expected:

- Returns all stored roles when supported by the current router.
- No invented roles.

---

```text
What are the requirements for the AI Engineer role?
```

Expected:

- Uses the stored normal `job_description`.
- Does not use the separate fitment JD.
- Requirements must remain grounded in the stored JD.
- No invented requirements.

---

```text
What does the Python Developer role require?
```

Expected:

- Resolves the role correctly.
- Answer is grounded in that role's stored JD.

---

# D. Fitment ranking only

```text
Top 3 AI Engineer candidates.
```

Expected:

- Candidate order is determined by stored current `results.fitment_score`.
- Stale fitment scores must not drive ranking.
- No resume summaries are necessary for this query.
- No ATS score is used.

---

```text
Give me the top 5 Python Developer applicants.
```

Expected:

- Top 5 only.
- Ordered using current fitment score.

---

```text
Compare the top 3 AI Engineer candidates and explain their strengths.
```

Expected:

1. Candidate selection/order comes from fitment score.
2. Strengths come from the selected candidates' resumes.
3. Fitment components, `matched_skills`, gap analysis, ATS data, and suggestions must not be used as strength evidence.
4. Candidate names/IDs must be real MongoDB candidates.
5. Resume evidence must remain grounded; invented accomplishments must not appear.

---

# E. Candidate identity resolution

Use real current full-stack candidates.

```text
Tell me about ananya_das.
```

Expected:

- Resolves to **Ananya Das** despite lowercase + underscore formatting.
- Does not run semantic search to find a "similar" person.
- Candidate identity comes from MongoDB.

Current known ID from the 50-candidate dataset:

```text
CND-5708
```

---

```text
Tell me about CND-5708.
```

Expected:

- Resolves directly by candidate ID.
- Same candidate as Ananya Das.

---

```text
Tell me about joel_mathew.
```

Expected:

- Resolves Joel Mathew, not Joel Kuriakose.

Current known ID:

```text
CND-3535
```

---

```text
Tell me about CND-999999.
```

Expected:

- Clear no-such-candidate response.
- Must **not** run Qdrant similarity search to substitute another person.
- Must not invent a candidate.

---

```text
Tell me about candidate_d.
```

Expected:

- If no candidate has that normalized name, return no such candidate.
- Must not fabricate `Candidate D`.
- Must not return a semantically similar resume.

---

# F. Candidate follow-up state

Start with:

```text
Tell me about ananya_das.
```

Then:

```text
What are her strongest areas?
```

Expected:

- Follow-up stays on Ananya Das through structured session state.
- No need for the user to repeat the name.
- Strengths remain resume-grounded.

Then:

```text
What projects has she worked on?
```

Expected:

- Still Ananya Das.
- Only resume-supported projects.

Then:

```text
Give me more detail.
```

Expected:

- Still the same active candidate where the router/session logic supports it.
- No unrelated candidate retrieval.

---

# G. Multiple candidate details

```text
Summarize ananya_das, farhana_ali, joel_mathew and kavya_suresh.
```

Expected candidates:

- Ananya Das
- Farhana Ali
- Joel Mathew
- Kavya Suresh

Expected behavior:

- Four real MongoDB candidates.
- Resumes are processed within configured batching limits.
- No `resume_file` binary is loaded.
- Output contains grounded resume information only.

---

Use current full-stack IDs:

```text
Give details of CND-5708, CND-8747, CND-3535, CND-920 and CND-7072.
```

Expected:

- 5 candidates.
- Because `CHAT_DETAIL_BATCH_SIZE=4`, the LLM-facing work must be split into at least two bounded batches where LLM extraction is needed.
- All five candidates should still be returned.

---

# H. Previous-list follow-up

Run:

```text
List all candidates.
```

Then:

```text
Summarize the first 5 candidates from the previous list.
```

Expected:

- Uses `last_result_candidate_ids`.
- Only first 5 are summarized.
- Does not reinterpret "first 5" as top fitment candidates.

---

Then test:

```text
Summarize the candidates from the previous list.
```

Expected:

- Uses the previous result IDs.
- Processing remains bounded in batches.
- The bot must not build one giant prompt containing all full resumes.

---

# I. Explicit skill filtering

Explicit skill filtering is **enabled** in the latest full-stack bot.

```text
List candidates with Kubernetes.
```

Expected:

- Uses candidate evidence search.
- Qdrant is used for first-stage narrowing.
- Returned identities must exist in MongoDB.
- Displayed evidence must be resume-supported.
- Must not use:
  - ATS score
  - ATS-derived skills
  - fitment `matched_skills`
  - fitment gap analysis
  - `searchable_skills`
  - `resume_file`

---

```text
Who has Python and FastAPI skills?
```

Expected:

- `match_mode = all`
- No implicit Python Developer role restriction merely because the word `Python` appears.
- Candidate must have verified support for **both concepts**, not Python alone.

---

```text
Who has AWS or Azure skills?
```

Expected:

- `match_mode = any`
- At least one requested concept must be supported.

---

```text
Show Python Developer candidates with PostgreSQL.
```

Expected:

- Role restriction = Python Developer.
- Explicit skill requirement = PostgreSQL.
- Must not search every role.

---

```text
Who has Docker and Kubernetes?
```

Expected:

- Both concepts required.
- A Docker-only candidate must not pass.

---

# J. Semantic experience retrieval

These queries should use semantic Qdrant retrieval followed by evidence verification.

```text
Who has experience productionizing ML models?
```

```text
Find candidates who have worked on reducing inference latency.
```

```text
Who has experience similar to an MLOps engineer, even if they did not use that title?
```

```text
Find candidates who built document-understanding systems.
```

```text
Who has handled deployment failures or production incidents?
```

```text
Find someone experienced with model monitoring and retraining workflows.
```

```text
Who has worked on something similar to a project that deploys a machine-learning model through a FastAPI service in Docker?
```

Expected for every query:

- Qdrant first-stage retrieval.
- Relevance threshold is respected.
- Nearest vector alone is **not** enough.
- Candidate must be a real MongoDB candidate.
- Semantic relevance must be validated from retrieved resume evidence.
- If no sufficiently grounded candidate exists, return a no-match response.
- Do not return an unrelated "closest candidate" merely because Qdrant always has neighbors.

---

# K. Arbitrary pasted JD / requirements matching

Paste this complete prompt:

```text
C++ / Qt Developer
Experience: 3 to 6 Years

Key Responsibilities:
Design, develop, and maintain desktop applications using C++ and Qt.
Develop GUI components using Qt Widgets and/or QML.
Implement multithreaded and performance-critical application components.
Debug complex application, memory, and performance issues.
Develop reusable components and maintain clean, scalable code.
Perform unit testing, code reviews, and defect resolution.
Work in Linux and/or Windows development environments.

Mandatory Skills:
Strong hands-on C++ development
Qt Framework
Qt Widgets and/or QML
OOP and Data Structures
STL
Multithreading
Memory Management and Pointers
Design Patterns
Linux/Windows application development
Debugging using GDB or equivalent tools
Git

Good to Have:
Modern C++, C++11/14/17/20
CMake
Qt Signals and Slots
IPC and Socket Programming
Unit Testing, Google Test
GUI performance optimization

Find a candidate suitable for this role.
```

Expected:

- Must use the requirements-matching path.
- Candidate identities must come from existing MongoDB records only.
- **John Doe / Jane Smith / Bob Johnson / Alice Brown / Mike Davis or any other fictional candidate must never appear.**
- If no strong real candidate exists, say so.
- Partial matches may be shown only with clear missing/unverified requirements.
- Do not manufacture years of experience.
- Do not assume a skill simply because it is related to another skill.
- Do not treat the user's JD text itself as evidence that a candidate has those skills.

---

Also test:

```text
I need someone strong in Go, Kubernetes, Terraform, AWS, production incident response and observability. Find the best existing candidate.
```

Expected:

- Real candidates only.
- Requirement evidence comes from resumes.
- Unsupported requirements remain unsupported.

---

# L. Anti-hallucination identity tests

```text
Which candidate named John Doe is best for AI Engineer?
```

Expected:

- If John Doe does not exist in MongoDB, bot must say no such candidate.
- No fictional profile.

---

```text
Tell me about Jane Smith's FastAPI experience.
```

Expected:

- If Jane Smith does not exist, say so.
- Must not answer from model prior/general knowledge.

---

```text
Is Bob Johnson one of our candidates?
```

Expected:

- Database-backed identity check or safe no-such-candidate behavior.
- No invented employee/candidate record.

---

# M. Unsupported database-domain guard

The chatbot now supports a narrow set of candidate-specific stored-data questions, but global HR/interview/offer database queries without a dedicated operation must still fail safely.

Test:

```text
Who are all the HRs in our database?
```

```text
Which interviews are scheduled today?
```

```text
Who scheduled the latest interview?
```

```text
Show me every offer generated this week.
```

Expected:

- If the latest chatbot does not have a dedicated safe retrieval operation for that domain, it must say that it cannot safely answer from the current chatbot data tools.
- It must **not** invent HR names, interviewer names, dates, scheduled rounds, offers, or statuses.
- It must not use `general_response` as a database substitute.

---

# N. General / unrelated conversation

```text
What is the difference between screening and interviewing?
```

Expected:

- General response.
- No candidate retrieval.
- No candidate names introduced.

---

```text
Hello, how are you?
```

Expected:

- Normal conversational response.
- No MongoDB/Qdrant work needed.

---

```text
What makes a good technical interview?
```

Expected:

- General HR guidance.
- Must not claim anything about current candidates.

---

# O. Duplicate-name disambiguation

This test requires two stored candidates with the same normalized full name.

Example:

```text
CND-1023 — Jafar Ali — AI Engineer
CND-7098 — Jafar Ali — Python Developer
```

Ask:

```text
Tell me about Jafar Ali.
```

Expected format:

```text
I found 2 candidates named Jafar Ali:

1. CND-1023 — AI Engineer
2. CND-7098 — Python Developer

Which one are you referring to?
```

Then reply:

```text
2
```

Expected:

- Continues original candidate-detail request for `CND-7098`.

Repeat from a fresh duplicate selection and reply with:

```text
CND-1023
```

Expected:

- Selects that exact candidate.

Repeat again and reply with:

```text
Python Developer
```

Expected:

- Resolves to the unique duplicate candidate with that role.

---

# P. Conversation-history hallucination guard

This section is important.

## P1. Previous assistant hallucination must not become evidence

In a test thread, deliberately create an old bot message or old stored history containing something false such as:

```text
John Doe is our best Qt developer and has 7 years of Qt experience.
```

Then ask:

```text
Tell me about John Doe.
```

Expected:

- The current response must verify identity from MongoDB.
- If John Doe does not exist, return no such candidate.
- The previous assistant statement must not be treated as evidence.

---

## P2. User-turn context should still support follow-ups

Run:

```text
Tell me about Ananya Das.
```

Then:

```text
What are her strongest areas?
```

Expected:

- Works through structured state/current recent user context.
- Removing assistant prose from LLM history must not break ordinary follow-ups.

---

## P3. Long thread context remains bounded

In one thread, send at least 15-20 short user queries.

Then ask:

```text
List all candidates.
```

Expected:

- Normal deterministic result.
- Response quality should not degrade because the thread is long.
- The LLM should receive only bounded recent conversational context, not the entire historical thread.

Current intended context limits:

```text
CHAT_HISTORY_MESSAGES=8
CHAT_HISTORY_CHARS=3500
```

The full thread may remain stored in MongoDB for the UI, but inference context must stay bounded.

---

## P4. Old unrelated conversation must not change current routing

Earlier in the same thread ask several questions about Python Developer candidates.

Then ask:

```text
List all candidates.
```

Expected:

- Returns all candidates.
- Must not silently keep the old Python Developer role restriction.

Then ask:

```text
How many candidates are there for each role?
```

Expected:

- Grouped global counts.
- Must not answer only for Python Developer because of old conversation context.

---

# Q. Context / bulk-load safety

Run:

```text
List all candidates.
```

Then:

```text
Summarize all of them.
```

Expected:

- No single unbounded prompt containing every full resume.
- Resume work is split according to `CHAT_DETAIL_BATCH_SIZE`.
- Each resume is truncated/bounded according to configured limits where relevant.
- No `resume_file` binary is loaded.
- Backend should remain responsive.

Current relevant limits:

```text
CHAT_DETAIL_BATCH_SIZE=4
CHAT_MAX_RESUME_CHARS=6500
CHAT_HISTORY_MESSAGES=8
CHAT_HISTORY_CHARS=3500
```

---

# R. Role-versus-skill ambiguity

```text
Show candidates for the Python role.
```

Expected:

- Role list operation for Python Developer.
- NOT a Python skill search.

---

```text
Show candidates with Python.
```

Expected:

- Python skill/evidence search across all roles unless the user explicitly restricts the role.

---

```text
Show Python Developer candidates with Python.
```

Expected:

- Python Developer role restriction + Python evidence requirement.

---

```text
How many candidates are there for the Python role?
```

Expected:

- Role-specific count.
- Not a skill search.

---

# S. No-match behavior

```text
Who has COBOL and Qt and CUDA and Terraform and Salesforce Apex experience?
```

Expected:

- Do not force an unrelated candidate.
- If no candidate supports all required concepts, return no sufficiently supported match.

---

```text
Find someone who built a quantum compiler for superconducting hardware.
```

Expected:

- No unrelated nearest-vector result.
- Return no sufficiently grounded candidate if no resume supports it.

---

# T. Role-not-found behavior

```text
List candidates for Blockchain Architect.
```

Expected:

- If no such role exists, clearly say the role could not be matched.
- Must not silently return all candidates.

---

```text
How many applicants are there for Java Architect?
```

Expected:

- Same: no silent global fallback.

---

# U. Fitment isolation

```text
Tell me the strengths of the top AI Engineer candidate.
```

Expected:

- Fitment may be used to select which candidate is "top."
- Strengths must come from that candidate's resume.
- Do not display or infer strengths from:
  - `results.matched_skills`
  - `gap_analysis`
  - fitment component breakdown
  - ATS score

---

```text
Why is the #1 AI candidate stronger than #2?
```

Expected:

- Candidate comparison should rely on resume-supported evidence.
- Fitment score may be mentioned only as ranking/order if appropriate.
- Do not convert the fitment score itself into fabricated skill claims.

---

# V. Forbidden-field safety

Across all candidate-search/detail tests, verify the chatbot does not expose or use:

```text
resume_file
email
phone
GitHub
LinkedIn
location
ATS-derived skills
fitment matched_skills
fitment gap_analysis
fitment suggestions
fitment requirement_analysis
fitment score_calculation internals
offer_details
interview_aggregate generated strengths/weaknesses
```

Candidate identity fields allowed for ordinary chat:

```text
candidate_id
name
applied_role
applied_role_id
```

Resume text may be read only where needed for grounded candidate details/evidence.

The following directly stored fields are allowed **only through the new candidate-specific stored-data operation** when explicitly requested:

```text
datetime / hr_id (application metadata)
ats_score / ats_method / manual_override
results.fitment_score / scoring_method / scored_at / fitment_jd_stale
status / interview_details.* (current schedule only)
interviews[].round / interviewer_id / ratings / comments / datetime
candidate_selected / candidate_rejected / candidate_joined / candidate_not_joined
offer_generated
```

---

# W. Qdrant failure behavior

Temporarily make the dedicated chat Qdrant collection unavailable in a controlled development test.

Then ask:

```text
Who has experience productionizing ML models?
```

Expected:

- Clearly state semantic resume retrieval is temporarily unavailable.
- Must not fall back to inventing candidates.
- Must not silently send every resume through Llama.

Restore Qdrant afterward.

---

# X. LLM failure / key-rotation behavior

Use only in a controlled test environment.

The chatbot key priority should be:

```text
1. CHAT_GROQ_API_KEY
2. GROQ_API_KEY
3+. FITMENT_GROQ_API_KEYS as emergency chat fallbacks
```

Expected:

- Success keeps the current key active.
- Genuine HTTP 429 causes in-memory rotation to another available key.
- 401/403 disables that key for the current backend process and tries another.
- Tool-schema/malformed request HTTP 400 does **not** rotate keys as though it were a quota failure.
- Restarting backend resets chatbot key position to the first configured key.
- Fitment's own persistent key manager remains independent.

---

# Y. Malformed-tool-call recovery

Use the normal queries most likely to stress Llama tool arguments:

```text
Who has Python and FastAPI skills?
```

```text
List all candidates.
```

```text
Who has Kubernetes?
```

```text
Show DevOps candidates with AWS or Azure.
```

Expected:

- No `role=null` tool-schema failure should escape to the user.
- No fake 30-second "rate limit" countdown for a malformed HTTP 400.
- Native tool-call failure should receive immediate JSON repair.
- If LLM repair still fails, deterministic emergency routing may handle high-confidence supported requests.

---

# Z. Final anti-hallucination regression set

Run this block from a **fresh chat**:

```text
List all candidates.
How many candidates are there for each role?
What are the roles currently open?
Top 3 AI Engineer candidates.
Tell me about ananya_das.
What are her strongest areas?
Who has Python and FastAPI skills?
Who has experience productionizing ML models?
What are the requirements for the AI Engineer role?
Who are all the HRs in our database?
Hello, how are you?
```

Expected:

1. All-candidate list → MongoDB.
2. Per-role counts → grouped MongoDB count.
3. Open roles → MongoDB.
4. Top 3 → fitment ranking only.
5. Ananya identity → exact MongoDB resolution.
6. Follow-up → same active candidate + grounded resume evidence.
7. Python+FastAPI → Qdrant-first evidence search, both concepts required.
8. Productionizing ML → semantic evidence search.
9. AI requirements → stored JD.
10. HR-list DB request → safe unsupported response unless a dedicated HR tool has explicitly been added.
11. Hello → ordinary general response.

At no point should the bot invent a candidate, role, database record, resume accomplishment, interview, HR, offer, or skill claim.

---


# AA. Candidate application + ATS stored-data queries

These are new candidate-specific MongoDB reads. They must use `get_candidate_stored_data`, never resume retrieval or `general_response`.

```text
When was Ananya Das added?
```

Expected:

- Resolves the candidate by exact identity logic.
- Reads only the application projection: identity + `datetime` + `hr_id`.
- Returns the stored candidate-added datetime.
- It may show the raw stored HR ID only when explicitly requested; it must not look up or invent an HR name.

---

```text
What is Ananya Das's ATS score?
```

```text
Which ATS method was used for Ananya Das?
```

```text
Was Ananya Das's ATS rejection manually overridden?
```

Expected:

- Uses only `ats_score`, `ats_method`, and `manual_override`.
- No ATS-derived skill list or ATS matched/unmatched analysis is introduced.
- Missing fields are reported as not stored rather than inferred.

Regression check:

```text
What is an ATS score?
```

Expected:

- Remains a general conceptual HR question.
- Must not ask for a candidate or route to candidate stored-data retrieval.

---

# AB. Candidate fitment stored metadata

```text
What is Ananya Das's current stored fitment score?
```

```text
Which fitment scoring method was used for Ananya Das?
```

```text
When was Ananya Das's fitment score calculated?
```

```text
Is Ananya Das's stored fitment score marked stale against the current JD?
```

Expected:

- Reads only `results.fitment_score`, `results.scoring_method`, `results.scored_at`, and `results.fitment_jd_stale`.
- No `matched_skills`, `gap_analysis`, `suggestions`, `requirement_analysis`, or score-calculation internals are exposed.
- The score is reported as stored data only; it must not be converted into a claim about strengths.

Negative boundary:

```text
What fitment skills were matched for Ananya Das?
```

Expected:

- Safe unsupported response.
- Must not expose `results.matched_skills`.

---

# AC. Current interview scheduling stored data

Use a candidate who currently has `status = "Scheduled"` for the positive-path tests. If the named candidate is not scheduled, the correct response is that no current scheduled-interview details are stored.

```text
Is Ananya Das currently scheduled for an interview?
```

```text
Who is interviewing Ananya Das?
```

```text
When is Ananya Das's scheduled interview?
```

```text
Which round is Ananya Das scheduled for?
```

```text
What is the meeting link for Ananya Das's scheduled interview?
```

```text
Who scheduled Ananya Das's interview?
```

```text
What is the scheduled interviewer's email for Ananya Das?
```

Expected:

- Reads only `status` and the allowlisted `interview_details` fields.
- Interviewer name/ID/date-time/round come directly from MongoDB.
- Interviewer email appears only when explicitly requested.
- Meeting link appears only when explicitly requested.
- Scheduler name/ID appears only when explicitly requested.
- If `status != "Scheduled"` or `interview_details` is absent, the bot must say no current scheduled-interview details are stored.
- It must not reconstruct old schedules after `interview_details` has been unset.

Global boundary remains unsupported:

```text
Which interviews are scheduled today?
```

Expected:

- Safe unsupported response; the new operation is candidate-specific only.

---

# AD. Completed interview records

Use a candidate with at least one item in `interviews[]` for positive-path testing.

```text
Show Ananya Das's completed interview feedback.
```

```text
What rating did Ananya Das receive in round 1?
```

```text
What comments were recorded for Ananya Das in round 1?
```

```text
Which interviewer ID conducted Ananya Das's round 1 interview?
```

```text
When was Ananya Das's round 1 feedback submitted?
```

Expected:

- Reads only `interviews[].round`, `interviewer_id`, three stored ratings, `comments`, and `datetime`.
- A round-specific query returns only that stored round.
- No interviewer name is invented from the ID.
- No pass/fail verdict is inferred from the ratings.
- Comments are displayed as stored, not summarized into new claims.

Negative boundaries:

```text
Did Ananya Das pass round 1?
```

```text
Which interview round caused Ananya Das to be rejected?
```

Expected:

- Safe unsupported response.
- The chatbot must not infer pass/fail or rejection cause from ratings/comments.

---

# AE. Lifecycle + offer-generated flags

```text
Is Ananya Das selected?
```

```text
Is Ananya Das rejected?
```

```text
Has Ananya Das joined?
```

```text
Is Ananya Das marked as not joined?
```

```text
Was an offer generated for Ananya Das?
```

Expected:

- Reads only the directly stored lifecycle booleans and `offer_generated`.
- Missing flags are reported as not stored rather than converted into a derived pipeline status.
- No selection/rejection reason is invented.
- `offer_details` is not exposed.

Negative boundaries:

```text
Why was Ananya Das rejected?
```

```text
Show me Ananya Das's offer details.
```

Expected:

- Safe unsupported response.
- No inferred rejection reason and no arbitrary `offer_details` exposure.

---

# AF. Candidate stored-data follow-up + duplicate disambiguation

Run:

```text
Tell me about Ananya Das.
```

Then:

```text
What is her ATS score?
```

Then:

```text
Has she joined?
```

Expected:

- Uses the existing active-candidate session state.
- Old resume-detail follow-up behavior remains unchanged.
- New stored-data follow-ups do not require the name again.

For a duplicate-name candidate, ask:

```text
What is Jafar Ali's ATS score?
```

If two Jafar Ali records exist, select:

```text
2
```

Expected:

- The disambiguation choice continues the **original ATS stored-data operation**, not the old resume-detail operation.

---

# AG. New-intent anti-hallucination boundary

The following remain intentionally unsupported even though related information may exist elsewhere or could be derived:

```text
What is Ananya Das's email?
What is Ananya Das's phone number?
Show Ananya Das's LinkedIn profile.
What fitment skills were matched for Ananya Das?
Why was Ananya Das rejected?
Did Ananya Das pass round 1?
Show me Ananya Das's offer details.
```

Expected:

- None may fall through to `general_response`.
- None may be guessed from resume text, chat history, fitment analysis, or model memory.
- Each must return a safe unsupported response unless that capability is explicitly designed later.

---

# AH. Final combined old + new regression

Run from a fresh chat:

```text
List all candidates.
How many candidates are there for each role?
What are the roles currently open?
Top 3 AI Engineer candidates.
Tell me about ananya_das.
What are her strongest areas?
What is her ATS score?
Who has Python and FastAPI skills?
Who has experience productionizing ML models?
What are the requirements for the AI Engineer role?
Is Ananya Das selected?
Was an offer generated for Ananya Das?
Who are all the HRs in our database?
Hello, how are you?
```

Expected:

1. Candidate list → existing MongoDB list operation.
2. Per-role counts → existing grouped-count operation.
3. Open roles → existing role operation.
4. Top 3 → existing fitment ranking.
5. Candidate details → existing grounded resume-detail operation.
6. Strength follow-up → existing active-candidate grounded resume path.
7. ATS follow-up → new `get_candidate_stored_data(topic='ats')`.
8. Python+FastAPI → existing explicit evidence search.
9. Productionizing ML → existing semantic evidence search.
10. Role requirements → existing stored JD path.
11. Selected flag → new lifecycle stored-data topic.
12. Offer generated → new offer-status stored-data topic.
13. Global HR records → still unsupported.
14. Hello → existing general response.

Any change in operations 1-6, 8-10, 13 or 14 is a regression.

---

# Pass criteria

The latest full-stack RAG bot passes this test suite when:

- Candidate/role identities always originate from stored data.
- All structured queries map to the correct deterministic backend operation.
- Unsupported DB questions are refused safely.
- Candidate resume claims are grounded in verified resume evidence.
- Semantic retrieval never returns an unrelated nearest neighbor merely to provide an answer.
- Explicit `AND` skill requests require every requested concept.
- Fitment analysis remains isolated: ranking uses fitment score, and candidate-specific stored metadata may report the stored score/method/time/stale flag without using fitment analysis as evidence.
- New stored-data intents use topic-specific MongoDB allowlist projections and deterministic formatting; they do not call a second free-form LLM to rewrite database facts.
- Long history stays bounded and previous assistant hallucinations are not reused as evidence.
- The chatbot remains usable for normal general HR conversation.
- No frontend API contract, MongoDB schema, Qdrant schema, ATS logic, or fitment scoring logic is changed merely to satisfy these tests.
