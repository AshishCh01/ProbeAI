# ProbeAI

ProbeAI is a full-stack, AI-assisted interview preparation platform for candidates, students, and working software engineers. It combines adaptive interview practice, resume analysis and optimization, coding preparation, behavioral story management, personalized study roadmaps, job matching, and live interview delivery analysis in a single workspace.

The platform is designed to turn fragmented preparation activities into a connected workflow: a candidate uploads a resume, receives job-specific feedback, practices in coding or interview rooms, tracks weak areas over time, and builds a multi-round hiring packet.

---

## Key Features

### Agentic AI Interviews

- Adaptive LangGraph interview sessions with `easy`, `medium`, and `hard` difficulty progression
- Specialized evaluation for behavioral, HR, DSA, technical, system-design, and resume-grill rounds
- Resume-aware and job-description-aware question planning
- Candidate memory that carries weak topics across sessions
- REST, streaming WebSocket, and Gemini Live voice transports
- Hint, topic-switch, pause, retry, and answer-rewrite actions
- Timed and fixed-question interview modes
- Per-turn scoring, feedback, strengths, improvements, and difficulty/action history

### Full Onsite Loop Simulator

- Two built-in preset loops:
  - SWE: DSA -> System Design -> Behavioral
  - Campus/Intern: Technical -> Behavioral -> HR
- Ordered `LoopSession` round orchestration
- Per-round scores and completion status
- Deterministic hiring verdicts: Strong Hire, Hire, Lean Hire, and Lean No Hire
- Competency breakdown across problem solving, architecture, behavioral communication, and role/company fit
- Optional Gemini-generated committee summary with deterministic fallback
- Markdown and PDF Hiring Committee Packet exports

### Resume Preparation

- PDF and DOCX upload and text extraction
- Structured resume section parsing
- ATS, technical, project, communication, readability, experience, and confidence scoring
- Missing sections, weak areas, keyword analysis, and improvement roadmap
- Resume-grounded interview questions
- Target-company and target-role resume optimization
- FAANG, classic ATS, minimal, and executive optimization templates
- Optimized HTML previews and PDF downloads

### Coding Workspace

- Curated, company-tagged DSA problem catalog
- Problem hints, approaches, constraints, and complexity information
- Browser execution for Python, JavaScript, and TypeScript
- Monaco editor with per-language drafts and personal notes
- Draft and solved-state persistence
- Coding submissions with passed cases, runtime, language, and status
- AI code review with deterministic fallback
- SM-2-style review scheduling and due-review queue
- C++ and Java remain scratchpad-only in the browser; external judge links are provided

### Roadmaps and Job Matching

- Personalized preparation roadmaps generated from coding, resume, and interview data
- Persisted roadmap phases, milestones, tasks, resources, and completion state
- Company-specific focus profiles
- Readiness, profile coverage, and weakness analysis
- Ranked company compatibility based on resume, interview, and coding data
- Hiring probability, skill gaps, salary estimates, saved companies, and company comparisons

### Behavioral and Delivery Practice

- Persistent STAR behavioral story vault
- Competency tags and full-text story search
- Browser camera facial-presence analysis through `face-api.js`
- Browser speech recognition with live WPM, filler words, pauses, and delivery scores
- Delivery metrics attached to interview answers
- Content-versus-delivery summary in completed interview reports

### Gemini Live Voice

- Authenticated FastAPI WebSocket relay
- Server-side Gemini API key handling
- 16 kHz PCM16 microphone streaming
- 24 kHz PCM24 interviewer playback
- Live input/output transcription
- Barge-in interruption handling
- Mute and fallback controls
- Automatic fallback to standard interview WebSocket, REST, typed text, or browser speech

---

## Technology Stack

| Area | Technology | Responsibility |
|---|---|---|
| Frontend framework | React 19 | Component-based user interface |
| Language | TypeScript and JSX | Typed and standard React modules |
| Routing | React Router 7 | Protected application routes and navigation |
| Build tool | Vite 8 | Development server and production bundling |
| Styling | Tailwind CSS 4 | Application layout and theme styling |
| UI primitives | Radix UI, shadcn/ui patterns | Accessible dialogs, tabs, menus, inputs, and controls |
| Charts | Recharts | Interview, roadmap, and analytics visualization |
| Editor | Monaco Editor | Coding workspace and DSA scratchpad |
| Icons and motion | Lucide React, Framer Motion | Interface iconography and interaction animation |
| Backend framework | FastAPI | REST and WebSocket API |
| Server | Uvicorn | ASGI application hosting |
| Data validation | Pydantic and Pydantic Settings | Request validation and environment-backed settings |
| Database | MongoDB | Application document persistence |
| ODM | Beanie | Document models and MongoDB queries |
| Database driver | PyMongo AsyncMongoClient | MongoDB connections and async operations |
| Agent framework | LangGraph | Adaptive interview state graph and checkpointing |
| AI provider | Google Gemini through `google-genai` | Question generation, answer critique, resume analysis, and Live voice |
| Authentication | python-jose JWT | Access and refresh token creation and validation |
| Password hashing | bcrypt | Secure email/password credential storage |
| OAuth | Google OAuth 2.0 | Google account login |
| Resume parsing | pypdf, python-docx | PDF and DOCX text extraction |
| Document generation | Jinja2, xhtml2pdf, ReportLab | Resume, coaching, and hiring packet output |
| Browser code execution | Web Workers, Pyodide | Python, JavaScript, and TypeScript sandbox execution |
| Browser AI-assisted delivery | face-api.js | Webcam facial-expression detection |
| Browser speech | Web Speech API | Standard speech recognition and text-to-speech |
| Live audio playback | Web Audio API | Queued playback of Gemini Live PCM24 audio |
| Testing | pytest, unittest | Backend unit, integration, and architecture validation |

---

## System Architecture

```mermaid
flowchart LR
    User[Candidate] --> Browser[React SPA]

    Browser -->|REST JSON| API[FastAPI Application]
    Browser -->|Standard WebSocket| WS[/ai-interview WebSocket/]
    Browser -->|Live Audio WebSocket| LiveWS[/Live Voice WebSocket/]
    Browser -->|Browser Speech| Speech[Web Speech API]
    Browser -->|Browser Camera| Camera[face-api.js]
    Browser -->|Monaco and Workers| Sandbox[JS / TS / Pyodide Sandbox]

    API --> Auth[JWT and Google OAuth]
    API --> Routers[Domain Routers]
    API --> Services[Resume / Roadmap / Job / Export Services]
    Routers --> LangGraph[LangGraph Interview Agent]

    LangGraph --> Critics[Round-Specific Critics]
    LangGraph --> Checkpointer[MongoDB Checkpoint Saver]
    LangGraph --> Memory[Candidate Memory]

    Services --> Mongo[(MongoDB and Beanie)]
    Routers --> Mongo
    Auth --> Mongo
    Checkpointer --> Mongo

    API --> Gemini[Google Gemini]
    LiveWS --> GeminiLive[Gemini Live API]
    Gemini --> GeminiFallback[Deterministic Fallback Logic]

    API --> Files[User Resume and Generated PDF Storage]
```

### Frontend

The frontend is a React 19 single-page application. Route components are lazy-loaded and protected by `ProtectedRoute` and `AuthContext`.

Important areas include:

- Interview lobby and round selection
- Company-specific interview setup
- Adaptive interview room
- DSA and system-design workspace integrations
- Resume upload and analysis
- Coding workspace
- Roadmaps and job matching
- STAR story vault
- Interview history and reports
- Emotion and speech delivery tools

Most authenticated API calls use `authFetch`, which attaches the access token and attempts one refresh-token request after a 401 response. Access and refresh tokens are stored in browser local storage.

### Backend

FastAPI owns the application HTTP and WebSocket surface. Domain routers are grouped by authentication, users, practice interviews, agentic interviews, coding, resumes, roadmaps, job matching, and stories.

The backend contains:

- Beanie document models
- Pydantic request schemas
- JWT and Google OAuth helpers
- LangGraph state and checkpoint services
- Specialized interview critics
- Gemini question, scoring, and Live voice integrations
- Resume extraction and PDF generation
- Coding review and SM-2 scheduling
- Roadmap and job-matching engines
- Markdown and PDF export utilities

### Database and Storage

MongoDB is the primary structured data store. Beanie maps Python document classes to named collections. MongoDB ObjectIds are stored as document IDs, while ownership is represented by `user_id` string fields in user-owned collections.

Uploaded and generated files are stored on the server filesystem. The database stores their metadata and, for resumes, the file path.

### Authentication Flow

1. A user registers or logs in with email/password or Google OAuth.
2. The backend creates access and refresh JWTs.
3. The frontend stores the token pair and includes the access token in protected requests.
4. On a 401 response, the frontend attempts refresh-token renewal once.
5. Logout revokes the refresh token and removes browser token state.
6. REST and WebSocket routes verify ownership against the authenticated user.

### External Communication

- REST calls communicate over JSON HTTP.
- Standard interview and Live interview sessions use separate WebSocket endpoints.
- Gemini is invoked for AI text and structured JSON operations.
- Gemini Live receives server-proxied PCM audio and returns transcripts and PCM24 audio.
- Browser-only features use the camera and microphone permissions of the user's browser.

---

## Project Structure

```text
ai_interview_platform/
├── backend/
│   ├── ai/
│   │   ├── graph.py                 # Compiled LangGraph interview state graph
│   │   ├── state.py                 # Serializable interview state
│   │   ├── nodes.py                 # Question, critic, decision, and command nodes
│   │   ├── critics.py               # Round-specialized evaluator implementations
│   │   ├── checkpointer.py          # MongoDB-backed LangGraph checkpoint saver
│   │   ├── service.py               # Shared start/respond/finalize interview entry points
│   │   ├── live_voice.py            # Gemini Live SDK bridge
│   │   ├── resume_context.py        # Resume and candidate-memory context
│   │   └── tests/                   # Backend AI and transport test suites
│   ├── auth/
│   │   ├── jwt_handler.py           # JWT generation and revocation
│   │   ├── dependencies.py          # FastAPI authenticated-user dependency
│   │   └── oauth_google.py          # Google OAuth exchange helpers
│   ├── core/
│   │   ├── config.py                # Settings and environment loading
│   │   ├── database.py              # MongoDB and Beanie initialization
│   │   └── gemini_service.py        # Gemini text, JSON, and streaming client
│   ├── data/
│   │   ├── coding_problems.py       # Coding problem catalog
│   │   └── question_bank.py         # Practice interview question bank
│   ├── models/
│   │   ├── documents.py             # Beanie MongoDB documents
│   │   └── schemas.py               # Pydantic API models
│   ├── routers/                     # REST and WebSocket domain routes
│   ├── services/                    # Resume, roadmap, job, and export engines
│   ├── templates/resume/            # Resume HTML templates
│   ├── app.py                       # FastAPI application entry point
│   └── requirements.txt             # Pinned backend dependencies
├── frontend/
│   ├── public/                      # Brand assets and social preview
│   └── src/
│       ├── components/              # Layout, interview, shared, and UI components
│       ├── context/                 # Authentication and theme providers
│       ├── hooks/                   # Speech, camera, and Gemini Live hooks
│       ├── lib/
│       │   └── sandbox/             # Browser code-execution workers
│       ├── pages/                   # Route-level application screens
│       ├── services/api.js          # API, auth, refresh, and WebSocket utilities
│       └── App.jsx                  # Route registration
├── scripts/                         # Asset generation and E2E utilities
├── tests/                           # Repository architecture tests
├── docs/                            # Technical roadmap and generated metrics
└── README.md
```

---

## Primary Application Workflows

### 1. Adaptive Interview

```mermaid
flowchart TD
    A[Candidate selects round, company, role, level, resume, and JD] --> B[POST /ai-interview/start]
    B --> C[Create AIInterviewSession]
    C --> D[Create LangGraph state and topic plan]
    D --> E[Generate opening question]
    E --> F[Persist AIInterviewMessage]
    F --> G[Send question through REST or WebSocket]
    G --> H[Candidate submits answer or Live transcript]
    H --> I[Round-specific critic evaluates answer]
    I --> J[LangGraph decide node adjusts difficulty or topic]
    J --> K{Budget or timed limit reached?}
    K -->|No| L[Generate next question]
    L --> G
    K -->|Yes| M[Finalize session and aggregate report]
    M --> N[Update CandidateMemory]
```

The graph supports interrupt/resume behavior for hints, pauses, topic skips, and answer turns. MongoDB stores LangGraph checkpoints and separately stores user-visible session and message documents.

### 2. Resume Analysis and Optimization

```mermaid
sequenceDiagram
    participant U as User
    participant F as React Frontend
    participant B as FastAPI
    participant FS as Local File Storage
    participant M as MongoDB
    participant G as Gemini

    U->>F: Upload PDF or DOCX
    F->>B: POST /resume/upload with multipart data
    B->>FS: Store user-specific resume file
    B->>M: Persist Resume metadata
    U->>F: Analyze resume
    F->>B: POST /resume/{id}/analyze
    B->>FS: Read resume text
    B->>G: Structured analysis request
    G-->>B: Extracted sections and scores
    B->>M: Persist ResumeAnalysis
    B-->>F: Analysis response
```

Optimization requests use the parsed resume and target role/company to generate revised content. Optimized HTML and PDF files are generated through Jinja2 and PDF libraries.

### 3. Onsite Loop

```mermaid
flowchart LR
    L[POST /loops/start] --> R0[Start Round 0]
    R0 --> C0[Complete Round 0]
    C0 --> N1[POST /loops/{id}/next-round]
    N1 --> R1[Start Round 1]
    R1 --> C1[Complete final or intermediate round]
    C1 --> N2[Advance or complete loop]
    N2 --> P[Compute competency scores and verdict]
    P --> H[Persist hiring_packet]
    H --> E[Markdown or PDF export]
```

Each onsite-loop round remains a normal `AIInterviewSession`. The `LoopSession` document records round order, status, linked session IDs, and the final hiring packet.

### 4. Coding Workspace

```mermaid
flowchart TD
    A[Open DSA problem] --> B[Load problem and test metadata]
    B --> C[Edit Monaco draft]
    C --> D{Language}
    D -->|Python| E[Pyodide Web Worker]
    D -->|JavaScript| F[JS Web Worker]
    D -->|TypeScript| G[TS Web Worker]
    E --> H[Compare test outputs]
    F --> H
    G --> H
    H --> I[Save submission result]
    I --> J[Update solved or review state]
    J --> K[Optional Gemini code review]
```

C++ and Java can be edited as scratchpad languages, but browser execution and verified submission are limited to Python, JavaScript, and TypeScript.

---

## Backend Architecture and API Reference

### Module Responsibilities

| Module | Responsibility |
|---|---|
| `backend/app.py` | Application lifespan, CORS, router registration, health endpoints |
| `backend/routers/auth_router.py` | Registration, login, refresh, logout, Google OAuth |
| `backend/routers/user_router.py` | Authenticated current-user lookup |
| `backend/routers/interview_router.py` | Practice question bank, sessions, answers, and analytics |
| `backend/routers/ai_interview_router.py` | Agentic sessions, loops, Live voice, exports, history, memory |
| `backend/routers/coding_router.py` | Problems, submissions, drafts, bookmarks, review schedule |
| `backend/routers/resume_router.py` | Resume files, parsing, analysis, optimization, and exports |
| `backend/routers/roadmap_router.py` | Roadmap generation and task completion |
| `backend/routers/job_matching_router.py` | Job matching reports and saved companies |
| `backend/routers/stories_router.py` | STAR story CRUD |
| `backend/services/` | Domain-specific scoring, parsing, generation, and export logic |
| `backend/ai/` | Agent graph, state, critics, memory, metrics, checkpoints, and Live voice |

### Representative API Reference

Authentication is required for most resource endpoints unless explicitly marked public.

| Method | Endpoint | Purpose | Authentication |
|---|---|---|---|
| GET | `/health` | Health status | Public |
| POST | `/auth/register` | Create an account | Public |
| POST | `/auth/login` | Issue access and refresh tokens | Public |
| POST | `/auth/refresh` | Issue a new access token | Refresh token body |
| POST | `/auth/logout` | Revoke a refresh token | Refresh token body |
| GET | `/auth/google/status` | Report OAuth configuration availability | Public |
| GET | `/auth/google` | Start Google OAuth redirect | Public |
| GET | `/auth/google/callback` | Complete Google OAuth | Public callback |
| GET | `/users/me` | Get current user | Bearer |
| POST | `/ai-interview/start` | Start an agentic interview | Bearer |
| POST | `/ai-interview/respond` | Submit answer or command | Bearer |
| POST | `/ai-interview/command` | Hint, skip topic, or pause | Bearer |
| GET | `/ai-interview/history` | List completed AI interviews | Bearer |
| GET | `/ai-interview/loops` | List onsite loops | Bearer |
| POST | `/ai-interview/loops/start` | Start a preset or custom loop | Bearer |
| POST | `/ai-interview/loops/{loop_id}/next-round` | Advance or complete a loop | Bearer |
| GET | `/ai-interview/loops/{loop_id}/export` | Download hiring packet | Bearer |
| GET | `/ai-interview/capabilities` | Report Gemini Live availability | Bearer |
| WS | `/ws/ai-interview/{session_id}` | Standard streaming interview | First-message JWT |
| WS | `/ws/ai-interview/{session_id}/live` | Gemini Live bidirectional voice relay | First-message JWT |
| POST | `/resume/upload` | Upload a resume | Bearer |
| POST | `/resume/{id}/analyze` | Analyze uploaded resume | Bearer |
| POST | `/resume/{id}/optimize` | Generate optimized resume content | Bearer |
| GET | `/resume/{id}/optimization/{opt_id}/pdf` | Download optimized PDF | Bearer |
| GET | `/coding/problems` | List coding problems | Bearer |
| POST | `/coding/problems/{id}/submit` | Persist coding submission | Bearer |
| PUT | `/coding/problems/{id}/draft` | Save draft and notes | Bearer |
| POST | `/coding/problems/{id}/review` | Request AI code review | Bearer |
| GET | `/roadmap/latest` | Load latest roadmap | Bearer |
| GET | `/roadmap/generate` | Generate and persist roadmap | Bearer |
| PATCH | `/roadmap/{id}/tasks` | Toggle roadmap task | Bearer |
| POST | `/job-match/generate` | Generate job-match report | Bearer |
| GET | `/stories` | List behavioral stories | Bearer |
| POST | `/stories` | Create behavioral story | Bearer |

FastAPI provides automatic OpenAPI and interactive API documentation for the running application.

### Validation and Error Handling

- Pydantic validates request bodies and constrained values.
- FastAPI returns structured 400, 401, 403, 404, 409, 422, and 503 errors where applicable.
- Session and loop endpoints verify that resources belong to the authenticated user.
- Gemini operations use try/fallback paths where implemented.
- WebSocket routes send JSON error events for authentication, ownership, quota, and Live-connection failures.
- Standard mode remains available when Gemini is unavailable or Live voice fails.

---

## Database Design

MongoDB is the persistence database. Beanie's `Document` classes provide typed collection models.

```mermaid
erDiagram
    USER ||--o{ INTERVIEW_SESSION : creates
    USER ||--o{ AI_INTERVIEW_SESSION : starts
    AI_INTERVIEW_SESSION ||--o{ AI_INTERVIEW_MESSAGE : contains
    AI_INTERVIEW_SESSION ||--o| LOOP_SESSION : belongs-to
    USER ||--o{ LOOP_SESSION : owns
    USER ||--o{ RESUME : uploads
    RESUME ||--o{ RESUME_ANALYSIS : analyzed-by
    RESUME ||--o{ RESUME_INTERVIEW_QUESTION : produces
    RESUME ||--o{ RESUME_OPTIMIZATION : generates
    USER ||--o{ CODING_SUBMISSION : submits
    USER ||--o{ CODING_DRAFT : maintains
    USER ||--o{ CODING_REVIEW_SCHEDULE : schedules
    USER ||--o{ ROADMAP_PLAN : owns
    USER ||--o{ JOB_MATCH_REPORT : generates
    USER ||--o{ SAVED_COMPANY : saves
    USER ||--o{ BEHAVIORAL_STORY : writes
    USER ||--o{ CANDIDATE_MEMORY : develops
```

### Main Collections

| Collection | Important Data |
|---|---|
| `users` | Email, name, avatar, hashed password, Google ID, active state |
| `questions` | Practice question text, category, difficulty, keywords, hints |
| `interview_sessions` | Category, difficulty, status, score, question count |
| `session_answers` | Practice session answer, score, feedback, timing |
| `ai_interview_sessions` | Round type, topic, difficulty, agent state, timing, resume/JD context |
| `ai_interview_messages` | Transcript role, content, score, feedback, delivery metrics |
| `loop_sessions` | Round order/status, linked sessions, hiring packet |
| `resumes` | Original filename, server path, size, version |
| `resume_analyses` | Parsed sections and ATS/technical/readability scores |
| `resume_interview_questions` | Resume-grounded questions and source details |
| `resume_optimizations` | Optimized content, modifications, keywords, PDF path |
| `coding_submissions` | Problem, language, code, status, passed cases, runtime |
| `coding_drafts` | Per-problem and per-language code, notes |
| `coding_review_schedules` | SM-2 ease, repetitions, interval, next review |
| `candidate_memories` | Topic mastery, recurring weaknesses, strong areas |
| `roadmap_plans` | Complete plan JSON and completed task IDs |
| `job_match_reports` | Match report JSON and aggregate scores |
| `saved_companies` | Saved company, role, fit score |
| `behavioral_stories` | Situation, task, action, result, impact, competency |
| `revoked_tokens` | Revoked refresh tokens and expiry metadata |
| `ai_graph_checkpoints` | LangGraph checkpoint state |
| `ai_graph_writes` | LangGraph pending checkpoint writes |

Indexes include unique email and Google IDs, user-owned lookups, session ownership, coding review uniqueness, candidate-memory uniqueness, and TTL token expiry.

Relationship fields are mostly explicit string IDs rather than MongoDB foreign-key constraints. Ownership checks are enforced in application routes.

---

## AI and Agent Architecture

### LangGraph Interview State

The interview graph is a cyclic `StateGraph` with:

- Opening question generation
- Interrupt-based waiting
- Round-specific critic routing
- Deterministic decision policy
- Difficulty increases and decreases
- Topic switching
- Hint, pause, skip, and finish actions

The graph uses a MongoDB-native checkpoint saver when MongoDB is initialized and an in-memory saver as a fallback. Session state also persists in `AIInterviewSession.agent_state`.

### Critic Routing

| Round Type | Critic |
|---|---|
| Behavioral / HR | STAR structure, ownership, and missing STAR dimensions |
| System Design | Architecture pillars, scale, API, data, caching, and failure modes |
| DSA / Technical / Resume Grill | Complexity, edge cases, trade-offs, and technical depth |

Gemini JSON responses are validated and parsed where available. Each critic has deterministic fallback logic.

### Gemini Integration

Gemini is used for:

- Interview questions
- Answer evaluation
- Resume section extraction and scoring
- Resume optimization
- Resume interview questions
- Code review
- Job matching enrichment
- Roadmap personalization
- Hiring committee summary enrichment
- Bidirectional Live voice

Where a deterministic fallback exists, the application continues functioning without a Gemini response. AI-generated output is not treated as an unconditional authorization or hiring decision: hiring verdict thresholds are computed deterministically from round scores.

### Gemini Live Voice

The frontend proxies audio through FastAPI rather than exposing the Gemini API key to the browser.

- Input is PCM16 mono at 16 kHz.
- Gemini returns base64 PCM24 mono audio.
- Input and output transcriptions are enabled.
- Server events relay interviewer/candidate transcripts, audio, interruptions, status, and errors.
- Finalized Live transcripts are passed through `_process_answer_turn()`, which runs the existing LangGraph critic and persists the candidate answer.

---

## Security and Reliability

Implemented safeguards include:

- bcrypt password hashing
- JWT access and refresh token types
- MongoDB-backed refresh-token revocation
- Bearer authentication for protected REST routes
- First-message JWT authentication for interview WebSockets
- Session, resume, roadmap, story, and loop ownership checks
- Pydantic request validation and field constraints
- Unique MongoDB user and Google identifiers
- TTL expiry for revoked refresh tokens
- Gemini credentials kept server-side
- Graceful Gemini and Live voice fallback behavior
- Distributed MongoDB session locking support with in-memory lock fallback
- Browser workers for isolated JavaScript and TypeScript execution

The repository does not establish additional security guarantees beyond what is implemented. Refresh-token and access-token values are held in browser local storage, and the Google OAuth callback carries tokens in redirect query parameters. These are relevant security considerations for production hardening.

The application startup seeds a demo user for convenience. The demo account behavior should be disabled or controlled explicitly in production environments.

---

## Deployment Architecture

The repository includes container definitions (`backend/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, `docker-compose.yml`), a Vercel SPA rewrite configuration (`frontend/vercel.json`), and a GitHub Actions CI workflow (`.github/workflows/ci.yml`), detailed below. No Netlify or Fly configuration is present in the repository.

The source does contain environment-aware backend and frontend defaults:

- The frontend uses `VITE_API_URL` when configured.
- Development mode falls back to a local backend origin.
- Production frontend code has a hosted API-origin fallback.
- The backend uses `FRONTEND_URL` for CORS and Google OAuth redirect construction.
- MongoDB is configured through the backend environment.
- Gemini and Google OAuth are optional external integrations.

These values indicate intended deployment to separately hosted frontend and backend services, but the repository does not include a complete deployment manifest or prove that a specific public deployment is active.

Production considerations include:

- A durable MongoDB deployment
- HTTPS origins for frontend and backend
- CORS configuration limited to approved origins
- Persistent resume and generated-PDF storage
- Secret management
- Gemini API quota and model availability
- Multiple-worker-safe session locking
- Persistent logging and metrics storage

---

## Docker and CI/CD

### Container and Workflow Files

- `backend/Dockerfile` and `backend/.dockerignore`: Backend container image build and build-context exclusions.
- `frontend/Dockerfile`, `frontend/.dockerignore`, and `frontend/nginx.conf`: Multi-stage frontend image build and Nginx static/SPA serving configuration.
- `docker-compose.yml`: Multi-service container definition for `backend`, `frontend`, and an optional `mongo` service.
- `.github/workflows/ci.yml`: GitHub Actions continuous integration workflow (`CI`).
- `frontend/vercel.json`: Configures SPA route `rewrites` from `/(.*)` to `/index.html`.

### Backend and Frontend Images

- **Backend (`backend/Dockerfile`):**
  - Base image: `python:3.13-slim` with `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, `PYTHONPATH=/app`, and `PIP_NO_CACHE_DIR=1`.
  - Sets `WORKDIR /app`, copies `requirements.txt` to `/app/backend/requirements.txt`, installs dependencies via `pip install --upgrade pip && pip install -r /app/backend/requirements.txt`, and copies the backend source into `/app/backend`.
  - Creates `/app/uploads/resumes`, `/app/uploads/optimized_resumes`, and `/app/docs/metrics` owned by non-root user `appuser`.
  - Exposes port `8000`, defines a `HEALTHCHECK` against `http://127.0.0.1:8000/health`, and starts with `uvicorn backend.app:app --host 0.0.0.0 --port 8000`.
- **Frontend (`frontend/Dockerfile` and `frontend/nginx.conf`):**
  - Builder stage uses `node:22-alpine`, copies `package.json` and `package-lock.json`, runs `npm ci`, copies the frontend source, accepts `ARG VITE_API_URL=http://localhost:8000`, and builds with `npm run build`.
  - Runtime stage uses `nginx:1.27-alpine`, copies `nginx.conf` to `/etc/nginx/conf.d/default.conf` and `/app/dist` to `/usr/share/nginx/html`, exposes port `80`, and runs `nginx -g "daemon off;"`.
  - `frontend/nginx.conf` listens on port `80`, serves immutable 1-year cached assets under `/assets/`, and falls back all other paths with `try_files $uri $uri/ /index.html;` for client-side routing.

### Compose Services (`docker-compose.yml`)

- **`backend` (`probeai-backend`):** Builds `./backend/Dockerfile`, maps port `8000:8000`, loads `./backend/.env`, sets `FRONTEND_URL` (`http://localhost:5173` default), and mounts named volume `uploads_data:/app/uploads`.
- **`frontend` (`probeai-frontend`):** Builds `./frontend/Dockerfile` with build arg `VITE_API_URL` (`http://localhost:8000` default), maps port `5173:80`, and depends on `backend`.
- **`mongo` (`probeai-mongo`, profile `local-db`):** Optional `mongo:8` container mapping port `27017:27017` and mounting named volume `mongo_data:/data/db`.
- **Volumes and Environment Variable Names:** Declares `uploads_data` and `mongo_data`, and reads `./backend/.env` plus `FRONTEND_URL` and `VITE_API_URL`.

### Commands Defined in the Configuration Files

- Backend dependencies & start (`backend/Dockerfile`):
  - `pip install --upgrade pip && pip install -r /app/backend/requirements.txt`
  - `uvicorn backend.app:app --host 0.0.0.0 --port 8000`
- Frontend dependencies & build (`frontend/Dockerfile`):
  - `npm ci`
  - `npm run build`
- Note: `docker-compose.yml` does not embed Compose CLI commands in comments; no container run commands were executed.

### GitHub Actions CI (`.github/workflows/ci.yml`)

- **Triggers:** `push` and `pull_request` events targeting branch `main`.
- **Job `backend-tests` (`Backend Tests (pytest)` on `ubuntu-latest`):**
  1. `Checkout repository` (`actions/checkout@v4`)
  2. `Set up Python 3.13` (`actions/setup-python@v5`, `python-version: "3.13"`, `pip` cache on `backend/requirements.txt`)
  3. `Install backend dependencies`: `python -m pip install --upgrade pip` and `pip install -r backend/requirements.txt`
  4. `Run backend test suite` (`PYTHONPATH: .`): `pytest -q backend/ai/tests tests`
- **Job `frontend-build` (`Frontend Typecheck & Build` on `ubuntu-latest`, `working-directory: frontend`):**
  1. `Checkout repository` (`actions/checkout@v4`)
  2. `Set up Node.js 22` (`actions/setup-node@v4`, `node-version: "22"`, `npm` cache on `frontend/package-lock.json`)
  3. `Install frontend dependencies`: `npm ci`
  4. `TypeScript typecheck`: `npx tsc --noEmit`
  5. `Build production bundle`: `npm run build`

The benchmark results in `eval/` were measured on a local setup (`uvicorn` and `vite`), not in Docker or in CI.

---

## Current Limitations and Future Improvements

Implemented features should not be confused with the remaining roadmap items.

Meaningful unimplemented or optional improvements include:

- External multi-language judging for C++ and Java
- Ephemeral Gemini Live client credentials rather than a persistent backend-owned Live session
- Vector database or embedding retrieval for candidate memory
- Community or shareable anonymized interview replay
- Hosted CI/CD and deployment manifests
- Redis deployment for distributed locks in environments that do not have suitable MongoDB locking
- Production-grade metrics and tracing backend beyond file logs and OpenTelemetry spans

The project does not currently implement server-side Judge0/Piston infrastructure, embedding/vector search, or a public sharing/community system.

---

## Screenshots and Brand Assets

The repository contains the ProbeAI logo and social preview assets:

![ProbeAI social preview](frontend/public/og-image.png)

No application screenshots or verified public demo URL are included in the repository.

---

## License

No license file is present in the repository. The project should not be considered under a verified open-source license until repository ownership adds one.


Made by Ashish