# QURIES_ONLY.md — Full-Stack RAG Bot

# A. Candidate Lists

```text
List all candidates.
List all candidates who applied for AI Engineer.
Show every Python Developer applicant.
Show the candidates for the DevOps role.
List applicants for the AI opening.
```

# B. Candidate Counts

```text
How many candidates are there?
How many candidates applied for DevOps Engineer?
How many candidates are there for each role?
Break down the candidate count by role.
Show applicant totals for every role.
How many applicants does each role have?
```

# C. Roles

```text
What are the roles currently open?
List all roles.
What are the requirements for the AI Engineer role?
What does the Python Developer role require?
```

# D. Fitment Ranking and Comparison

```text
Top 3 AI Engineer candidates.
Give me the top 5 Python Developer applicants.
Compare the top 3 AI Engineer candidates and explain their strengths.
Tell me the strengths of the top AI Engineer candidate.
Why is the #1 AI candidate stronger than #2?
```

# E. Candidate Identity and Details

```text
Tell me about ananya_das.
Tell me about CND-5708.
Tell me about joel_mathew.
Tell me about CND-999999.
Tell me about candidate_d.
```

# F. Candidate Follow-Ups

```text
Tell me about ananya_das.
What are her strongest areas?
What projects has she worked on?
Give me more detail.
```

# G. Multiple Candidate Details

```text
Summarize ananya_das, farhana_ali, joel_mathew and kavya_suresh.
Give details of CND-5708, CND-8747, CND-3535, CND-920 and CND-7072.
```

# H. Previous-List Follow-Ups

```text
List all candidates.
Summarize the first 5 candidates from the previous list.
Summarize the candidates from the previous list.
```

# I. Explicit Skill Filtering

```text
List candidates with Kubernetes.
Who has Python and FastAPI skills?
Who has AWS or Azure skills?
Show Python Developer candidates with PostgreSQL.
Who has Docker and Kubernetes?
```

# J. Semantic Experience Retrieval

```text
Who has experience productionizing ML models?
Find candidates who have worked on reducing inference latency.
Who has experience similar to an MLOps engineer, even if they did not use that title?
Find candidates who built document-understanding systems.
Who has handled deployment failures or production incidents?
Find someone experienced with model monitoring and retraining workflows.
Who has worked on something similar to a project that deploys a machine-learning model through a FastAPI service in Docker?
```

# K. Arbitrary JD / Requirements Matching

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

```text
I need someone strong in Go, Kubernetes, Terraform, AWS, production incident response and observability. Find the best existing candidate.
```

# L. Anti-Hallucination Identity

```text
Which candidate named John Doe is best for AI Engineer?
Tell me about Jane Smith's FastAPI experience.
Is Bob Johnson one of our candidates?
```


# N. General HR Conversation

```text
What is the difference between screening and interviewing?
Hello, how are you?
What makes a good technical interview?
What is an ATS score?
```

# O. Duplicate-Name Disambiguation

```text
Tell me about Jafar Ali.
2
CND-1023
Python Developer
```

# P. Conversation-History Safety

```text
Tell me about John Doe.
Tell me about Ananya Das.
What are her strongest areas?
List all candidates.
How many candidates are there for each role?
```

# Q. Bulk / Context Safety

```text
List all candidates.
Summarize all of them.
```

# R. Role vs Skill Ambiguity

```text
Show candidates for the Python role.
Show candidates with Python.
Show Python Developer candidates with Python.
How many candidates are there for the Python role?
```

# S. No-Match Behavior

```text
Who has COBOL and Qt and CUDA and Terraform and Salesforce Apex experience?
Find someone who built a quantum compiler for superconducting hardware.
```

# T. Role Not Found

```text
List candidates for Blockchain Architect.
How many applicants are there for Java Architect?
```

# U. Malformed Tool-Call Recovery

```text
Who has Python and FastAPI skills?
List all candidates.
Who has Kubernetes?
Show DevOps candidates with AWS or Azure.
```

# V. Candidate Application Metadata

```text
When was Ananya Das added?
What HR ID is stored on Ananya Das's candidate record?
```

# W. Candidate ATS Stored Data

```text
What is Ananya Das's ATS score?
Which ATS method was used for Ananya Das?
Was Ananya Das's ATS rejection manually overridden?
What is her ATS score?
```

# X. Candidate Fitment Stored Metadata

```text
What is Ananya Das's current stored fitment score?
Which fitment scoring method was used for Ananya Das?
When was Ananya Das's fitment score calculated?
Is Ananya Das's stored fitment score marked stale against the current JD?
```

# Y. Current Interview Scheduling

```text
Is Ananya Das currently scheduled for an interview?
Who is interviewing Ananya Das?
When is Ananya Das's scheduled interview?
Which round is Ananya Das scheduled for?
What is the meeting link for Ananya Das's scheduled interview?
Who scheduled Ananya Das's interview?
What is the scheduled interviewer's email for Ananya Das?
When is her scheduled interview?
```

# Z. Completed Interview Records

```text
Show Ananya Das's completed interview feedback.
What rating did Ananya Das receive in round 1?
What comments were recorded for Ananya Das in round 1?
Which interviewer ID conducted Ananya Das's round 1 interview?
When was Ananya Das's round 1 feedback submitted?
```

# AA. Lifecycle and Offer Status

```text
Is Ananya Das selected?
Is Ananya Das rejected?
Has Ananya Das joined?
Is Ananya Das marked as not joined?
Was an offer generated for Ananya Das?
Has she joined?
```


# AC. Stored-Data Duplicate Disambiguation

```text
What is Jafar Ali's ATS score?
2
```

# AD. Final Combined Regression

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
