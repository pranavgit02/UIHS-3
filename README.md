# Unified Intelligence Hiring System

AI-assisted hiring platform built with FastAPI, React, MongoDB, Qdrant, and cloud/local LLM services.

The project has two main apps:

- `backend/`: FastAPI API for roles, candidates, interview scheduling, fitment scoring, RAG, MongoDB storage, and Qdrant vector storage.
- `frontend_app/unified-hiring-tool-ui/`: React UI for HR and interviewer workflows.

## Prerequisites

Install these before running the project:

- Python 3.10+ / 3.12 recommended
- Node.js and npm
- MongoDB access
- Docker, if running Qdrant locally
- Ollama, if using the local Mistral workflow

## API Keys And Environment Files

Secrets are already separated into environment files. Do not paste real keys into this README or commit new keys into git.

### Backend keys

Backend keys are in:

```bash
backend/.env
```

Current variables:

```bash
GROQ_API_KEY=...
HUGGINGFACE_TOKEN=...
GEMINI_API_KEY=...
QDRANT_API_KEY=...
QDRANT_URL=...
```

Purpose of each key:

- `GROQ_API_KEY`: Used by `backend/services/ollama_utils.py` and `backend/services/rag_service.py` for Groq LLM calls. The active provider is currently set to Groq in `LLM_PROVIDER = "groq"`.
- `GEMINI_API_KEY`: Used by the same LLM utility code when `LLM_PROVIDER` is changed to Gemini.
- `HUGGINGFACE_TOKEN`: Used by `backend/services/qdrant_service.py` to call the Hugging Face feature extraction API for embeddings.
- `QDRANT_API_KEY`: Used by `backend/services/qdrant_service.py` and `backend/test_qdrant.py` to authenticate with Qdrant Cloud.
- `QDRANT_URL`: Qdrant Cloud endpoint. Note: `backend/services/qdrant_service.py` currently hardcodes the URL while reading the API key from `.env`; keep this value in sync if the Qdrant instance changes.

### Frontend environment

Frontend environment config is in:

```bash
frontend_app/unified-hiring-tool-ui/.env
```

Current variable:

```bash
REACT_APP_API_URL=http://localhost:8000
```

Purpose:

- `REACT_APP_API_URL`: Base URL used by the React app to call the FastAPI backend. If you run the backend on another port, update this value and restart `npm start`.

### MongoDB credentials

MongoDB is currently configured directly in:

```bash
backend/services/mongo_service.py
```

The database name is `test-positions`. This connection string is sensitive and should ideally be moved to `backend/.env` in a future cleanup.

## First-Time Setup

### 1. Backend dependencies

```bash
cd backend
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

On Windows CMD:

```bat
cd backend
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Frontend dependencies

```bash
cd frontend_app/unified-hiring-tool-ui
npm install
```

### 3. Qdrant setup

If using Qdrant Cloud, make sure `QDRANT_URL` and `QDRANT_API_KEY` are configured in `backend/.env`.

If running Qdrant locally with Docker:

```bash
docker volume create qdrant_data
docker run -d --name qdrant_server -p 7000:6333 -v qdrant_data:/qdrant/storage qdrant/qdrant
```

Daily start/stop:

```bash
docker start qdrant_server
docker stop qdrant_server
```

### 4. MongoDB

If using the configured MongoDB Atlas connection, no local MongoDB process is required.

If you switch to local MongoDB, update `backend/services/mongo_service.py`, then start MongoDB:

```bash
mongod
```

### 5. Optional local LLM

The older local workflow uses Ollama with Mistral:

```bash
ollama run mistral
```

The current LLM helper defaults to Groq, so Ollama is only needed if you switch code paths back to the local model workflow.

## Running The Project

Run each service in a separate terminal.

### 1. Start backend

```bash
cd backend
source venv/bin/activate
uvicorn main:app --reload
```

The backend runs at:

```text
http://localhost:8000
```

Alternative port:

```bash
uvicorn main:app --reload --port 8080
```

If you use port `8080`, update `REACT_APP_API_URL` in `frontend_app/unified-hiring-tool-ui/.env`.

### 2. Start frontend

```bash
cd frontend_app/unified-hiring-tool-ui
npm start
```

The frontend runs at:

```text
http://localhost:3000
```

## Useful Routes

- `/`: Login page
- `/hr/dashboard`: HR dashboard
- `/hr/roles`: Manage roles
- `/hr/candidates`: View candidates
- `/hr/candidates/add`: Add candidate
- `/hr/schedule`: Schedule interviews
- `/hr/chat`: HR RAG assistant
- `/hr/feedback`: Feedback view
- `/hr/talent-pool`: Talent pool
- `/hr/fitment`: HR fitment scorer
- `/hr/compare`: HR candidate comparison
- `/interviewer/:userId/dashboard`: Interviewer dashboard
- `/interviewer/:userId/interviews`: Interviewer interviews
- `/interviewer/:userId/assistant`: Interviewer assistant

## Database Checks

### MongoDB shell

```bash
mongosh
show dbs
use test-positions
show collections
```

Main collections:

- `roles`
- `candidates`
- `interviewers`
- `users`
- `closed_roles`

### Qdrant checks

From the Qdrant helper folder:

```bash
cd backend/qdrant_data
python view_qdrant.py
```

To test Qdrant connection:

```bash
cd backend
python test_qdrant.py
```

Qdrant collections used by the app:

- `job_descriptions`
- `resumes`

## User Setup

Seed users are defined in:

```bash
backend/create_user.py
```

Run this only when you need to insert those users into MongoDB:

```bash
cd backend
source venv/bin/activate
python create_user.py
```

There is also a sync helper:

```bash
python sync_interviewers_to_users.py
```

Review the passwords in these scripts before using them outside local development.

## Common Issues

- Frontend cannot reach backend: check that FastAPI is running and `REACT_APP_API_URL` matches the backend port.
- Qdrant errors: verify `QDRANT_API_KEY`, `QDRANT_URL`, and whether you are using Qdrant Cloud or local Docker.
- Embedding errors: verify `HUGGINGFACE_TOKEN`.
- Fitment/RAG LLM errors: verify `GROQ_API_KEY` for the default provider, or `GEMINI_API_KEY` if you switch provider.
- MongoDB errors: verify the MongoDB connection string in `backend/services/mongo_service.py` and network access to the database.
- React env changes not applying: stop and restart `npm start`; Create React App reads `.env` at startup.
